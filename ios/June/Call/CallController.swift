import Foundation
import Observation

/// Runs one live call: the socket, the microphone and the speaker, and the state the Call screen shows.
@MainActor @Observable
final class CallController {
    enum Phase: Equatable {
        case connecting, live, ended
        case failed(String)
    }

    private(set) var phase: Phase = .connecting
    private(set) var callState: CallState = .listening
    private(set) var youCaption = ""
    private(set) var juneCaption = ""
    private(set) var card: Card?
    private(set) var muted = false
    private(set) var elapsed = 0

    @ObservationIgnored private let audio = CallAudio()
    @ObservationIgnored private var connection: CallConnection?
    @ObservationIgnored private var reader: Task<Void, Never>?
    @ObservationIgnored private var sender: Task<Void, Never>?
    @ObservationIgnored private var ticker: Task<Void, Never>?
    @ObservationIgnored private var outgoing: AsyncStream<Data>.Continuation?
    @ObservationIgnored private var started = false
    /// Debug builds only: `-JuneFakeMic YES` sends silence instead of recording, and plays nothing.
    @ObservationIgnored private var fakeMic: Task<Void, Never>?
    private static var usesFakeMic: Bool {
        #if DEBUG
        UserDefaults.standard.bool(forKey: "JuneFakeMic")
        #else
        false
        #endif
    }
    @ObservationIgnored private var youFinal = false

    var isActive: Bool { phase == .connecting || phase == .live }

    func start(with api: HTTPJuneAPI) async {
        guard !started else { return }
        started = true
        var micAllowed = Self.usesFakeMic
        if !micAllowed { micAllowed = await CallAudio.requestPermission() }
        guard micAllowed else {
            phase = .failed("Turn on the microphone for June in Settings.")
            return
        }
        // The screen may have closed while the permission prompt was up.
        guard phase == .connecting else { return }
        guard let connection = api.makeCall() else {
            phase = .failed("Pair this phone with June in Settings.")
            return
        }
        self.connection = connection

        let (stream, continuation) = AsyncStream<Data>.makeStream(bufferingPolicy: .bufferingNewest(50))
        outgoing = continuation
        if Self.usesFakeMic {
            fakeMic = Task {
                let silence = Data(count: 960)   // 30 ms of 16 kHz mono PCM16
                while !Task.isCancelled {
                    continuation.yield(silence)
                    try? await Task.sleep(for: .milliseconds(30))
                }
            }
        } else {
            audio.onChunk = { continuation.yield($0) }
        }
        do {
            if !Self.usesFakeMic { try audio.start() }
        } catch {
            audio.onChunk = nil
            continuation.finish()
            outgoing = nil
            connection.close()
            self.connection = nil
            phase = .failed(error.localizedDescription)
            return
        }

        sender = Task { [weak self] in
            for await chunk in stream {
                if Task.isCancelled { break }
                do {
                    try await connection.send(.audio(chunk))
                    await MainActor.run { self?.markLive() }
                } catch {
                    break
                }
            }
        }
        reader = Task { [weak self] in
            do {
                for try await message in connection.messages() {
                    guard let self else { return }
                    self.apply(message)
                }
                self?.finish(nil)
            } catch {
                self?.finish(error)
            }
        }
    }

    func toggleMute() {
        guard isActive else { return }
        muted.toggle()
        audio.muted = muted
        guard let connection else { return }
        let on = muted
        Task { try? await connection.send(.mute(on)) }
    }

    func sendImage(id: String) {
        guard isActive, let connection else { return }
        Task { try? await connection.send(.image(id: id)) }
    }

    /// Ends the call. Safe to call more than once.
    func hangUp() {
        if isActive { phase = .ended }
        teardown()
    }

    // MARK: Messages

    private func apply(_ message: CallDown) {
        markLive()
        switch message {
        case .state(let state):
            callState = state
        case .caption(let who, let text, let final):
            switch who {
            case .you:
                // A new turn starts after a final line.
                if youFinal { youCaption = ""; juneCaption = "" }
                youCaption = text; youFinal = final
            case .june:
                juneCaption = text
            }
        case .card(let card):
            self.card = card
        case .audio(let data):
            if !Self.usesFakeMic { audio.play(data) }
        }
    }

    private func markLive() {
        guard phase == .connecting else { return }
        phase = .live
        ticker = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                guard !Task.isCancelled, let self, self.phase == .live else { return }
                self.elapsed += 1
            }
        }
    }

    private func finish(_ error: Error?) {
        if isActive {
            if let error, !(error is CancellationError) {
                phase = .failed(error.localizedDescription)
            } else {
                phase = .ended
            }
        }
        teardown()
    }

    private func teardown() {
        audio.onChunk = nil
        audio.stop()
        outgoing?.finish()
        outgoing = nil
        connection?.close()
        connection = nil
        reader?.cancel(); reader = nil
        sender?.cancel(); sender = nil
        ticker?.cancel(); ticker = nil
        fakeMic?.cancel(); fakeMic = nil
    }

    deinit { audio.onChunk = nil; audio.stop() }
}
