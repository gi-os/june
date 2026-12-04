import Foundation
import Observation

/// Runs one live call: the socket, on-device listening and speaking, and the state the Call screen shows.
/// Speech stays on the phone. Only text goes over the socket (contract 0.4).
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
    /// A problem that doesn't end the call, such as the server having no model.
    private(set) var notice: String?
    /// How long each step of the latest turns took on this phone, newest last (for the debug readout and tests).
    private(set) var timings: [TurnTiming] = []

    @ObservationIgnored private let audio = CallAudio()
    @ObservationIgnored private let listener = CallListener()
    @ObservationIgnored private var connection: CallConnection?
    @ObservationIgnored private var reader: Task<Void, Never>?
    @ObservationIgnored private var turnWatcher: Task<Void, Never>?
    @ObservationIgnored private var ticker: Task<Void, Never>?
    @ObservationIgnored private var started = false

    @ObservationIgnored private var turns = TurnTaker()
    @ObservationIgnored private var splitter = SentenceSplitter()
    @ObservationIgnored private var sayCount = 0
    /// The turn June is answering, and one we cut off (late `words` for it are dropped).
    @ObservationIgnored private var currentTurn: String?
    @ObservationIgnored private var droppedTurn: String?
    /// After a `say`, the next thing you say starts a fresh caption.
    @ObservationIgnored private var captionDone = false

    /// Debug builds only: `-JuneFakeMic YES` skips the microphone and recognition, and plays nothing.
    private static var usesFakeMic: Bool {
        #if DEBUG
        UserDefaults.standard.bool(forKey: "JuneFakeMic")
        #else
        false
        #endif
    }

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

        if !Self.usesFakeMic {
            do {
                let listener = self.listener
                try await listener.start { [weak self] event in
                    Task { @MainActor in self?.handle(event) }
                }
                audio.onBuffer = { listener.feed($0) }
                try audio.start()
            } catch {
                audio.onBuffer = nil
                listener.stop()
                self.connection = nil
                connection.close()
                phase = .failed(error.userMessage)
                return
            }
            // The screen may have closed while the speech model was getting ready.
            guard phase == .connecting else { teardown(); return }
        }

        turnWatcher = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: .milliseconds(100))
                self?.checkTurn()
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
        markLive()
    }

    /// Pauses listening on this phone. Nothing is sent to the server.
    func toggleMute() {
        guard isActive else { return }
        muted.toggle()
        audio.muted = muted
        if muted { turns.reset() }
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

    // MARK: Listening

    private func handle(_ event: CallListener.Event) {
        guard isActive, !muted else { return }
        switch event {
        case .failed(let why):
            notice = why
        case .text(let text, let final):
            guard !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
            // A late finish of words already sent isn't new speech: no new caption, no interrupt.
            let isNew = turns.heard(text, final: final, at: Self.now())
            guard isNew else { return }
            if captionDone { captionDone = false; youCaption = ""; juneCaption = "" }
            // You started talking over June: stop her now and tell the server.
            if callState == .speaking || audio.isSpeaking { interrupt() }
            youCaption = turns.caption
        }
    }

    private func checkTurn() {
        guard isActive, let text = turns.tick(at: Self.now()) else { return }
        sayCount += 1
        let id = "t\(sayCount)"
        currentTurn = id
        captionDone = true
        youCaption = text
        callState = .thinking
        notice = nil
        timings.append(TurnTiming(turn: id, heard: turns.lastHeard, sent: Self.now()))
        if timings.count > 20 { timings.removeFirst() }
        guard let connection else { return }
        Task { try? await connection.send(.say(id: id, text: text)) }
    }

    private func interrupt() {
        droppedTurn = currentTurn
        callState = .listening
        splitter.reset()
        audio.stopSpeaking()
        guard let connection else { return }
        Task { try? await connection.send(.interrupt) }
    }

    private static func now() -> TimeInterval { ProcessInfo.processInfo.systemUptime }

    // MARK: Messages

    private func apply(_ message: CallDown) {
        markLive()
        switch message {
        case .state(let state):
            callState = state
            if state != .listening { notice = nil }
        case .words(let turn, let text):
            guard turn != droppedTurn else { return }
            if turn != currentTurn {
                currentTurn = turn
                splitter.reset()
                juneCaption = ""
            }
            juneCaption += text
            mark(turn, \.firstWords)
            speak(splitter.add(text), for: turn)
        case .said(let turn, let text, let interrupted):
            if interrupted {
                splitter.reset()
                audio.stopSpeaking()
                droppedTurn = turn
            } else if turn != droppedTurn {
                // Speak whatever is still buffered; the sentences already spoken are not repeated.
                speak(splitter.flush(), for: turn)
            }
            juneCaption = text
        case .card(let card):
            self.card = card
        case .error(_, let message):
            notice = message.isEmpty ? "Could not answer that. Try again." : message
        }
    }

    private func speak(_ sentences: [String], for turn: String) {
        guard !sentences.isEmpty else { return }
        let first = timings.last(where: { $0.turn == turn }).map { $0.firstSpoken == nil } ?? false
        mark(turn, \.firstSpoken)
        guard !Self.usesFakeMic else { return }
        for (n, sentence) in sentences.enumerated() {
            var onStart: (@Sendable (TimeInterval) -> Void)?
            if first && n == 0 {
                onStart = { [weak self] at in
                    Task { @MainActor in self?.mark(turn, \.firstAudio, at: at) }
                }
            }
            audio.speak(sentence, onStart: onStart)
        }
    }

    /// Notes when a step of a turn first happened. Later times for the same step are ignored.
    private func mark(_ turn: String, _ step: WritableKeyPath<TurnTiming, TimeInterval?>, at time: TimeInterval? = nil) {
        guard let i = timings.lastIndex(where: { $0.turn == turn }), timings[i][keyPath: step] == nil else { return }
        timings[i][keyPath: step] = time ?? Self.now()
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
                phase = .failed(error.userMessage)
            } else {
                phase = .ended
            }
        }
        teardown()
    }

    private func teardown() {
        audio.onBuffer = nil
        audio.stop()
        listener.stop()
        connection?.close()
        connection = nil
        reader?.cancel(); reader = nil
        turnWatcher?.cancel(); turnWatcher = nil
        ticker?.cancel(); ticker = nil
    }

    deinit { audio.onBuffer = nil; audio.stop(); listener.stop() }
}
