import AVFoundation
import Observation

/// Records the microphone to an AAC `.m4a` file.
@MainActor
@Observable
final class MeetingRecorder {
    enum State: Equatable { case idle, recording, paused, denied, failed }

    private(set) var state: State = .idle
    private(set) var elapsed: TimeInterval = 0
    private(set) var fileURL: URL?

    @ObservationIgnored private var recorder: AVAudioRecorder?
    @ObservationIgnored private var timer: Timer?
    @ObservationIgnored private var interruptionObserver: NSObjectProtocol?
    /// True from the first tap on Record until recording runs, so a second tap can't start another recorder.
    @ObservationIgnored private var isStarting = false

    /// True while a recording is running or paused by a call, so leaving the screen must stop it.
    var isRecording: Bool { state == .recording || state == .paused }

    private static func tempURL(_ meetingID: String) -> URL {
        FileManager.default.temporaryDirectory.appendingPathComponent("meeting-\(meetingID).m4a")
    }

    /// Picks up a recording of this meeting that was never sent (the app was closed, or the upload failed).
    func adoptPending(meetingID: String) {
        guard !isRecording, !isStarting, fileURL == nil else { return }
        let url = Self.tempURL(meetingID)
        if FileManager.default.fileExists(atPath: url.path) { fileURL = url }
    }

    /// Forgets the saved file (after a successful upload, or when the person drops it).
    func discard() {
        if let url = fileURL { try? FileManager.default.removeItem(at: url) }
        fileURL = nil
        elapsed = 0
    }

    func start(meetingID: String) async {
        guard !isRecording, !isStarting else { return }
        isStarting = true
        defer { isStarting = false }
        let granted = await AVAudioApplication.requestRecordPermission()
        guard granted else { state = .denied; return }
        do {
            let session = AVAudioSession.sharedInstance()
            try session.setCategory(.playAndRecord, mode: .default, options: [.defaultToSpeaker])
            try session.setActive(true)
            // A new recording replaces any unsent one (the screen offers to send or drop that first).
            let url = Self.tempURL(meetingID)
            try? FileManager.default.removeItem(at: url)
            let settings: [String: Any] = [
                AVFormatIDKey: Int(kAudioFormatMPEG4AAC),
                AVSampleRateKey: 44_100,
                AVNumberOfChannelsKey: 1,
                AVEncoderBitRateKey: 64_000,
            ]
            let r = try AVAudioRecorder(url: url, settings: settings)
            guard r.record() else { state = .failed; return }
            recorder = r
            fileURL = url
            elapsed = 0
            state = .recording
            observeInterruptions()
            timer?.invalidate()
            timer = Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { [weak self] _ in
                Task { @MainActor in
                    guard let self, let r = self.recorder else { return }
                    self.elapsed = r.currentTime
                }
            }
        } catch {
            state = .failed
        }
    }

    private func observeInterruptions() {
        if let interruptionObserver { NotificationCenter.default.removeObserver(interruptionObserver) }
        interruptionObserver = NotificationCenter.default.addObserver(
            forName: AVAudioSession.interruptionNotification, object: nil, queue: .main
        ) { [weak self] note in
            let raw = note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt
            let options = note.userInfo?[AVAudioSessionInterruptionOptionKey] as? UInt ?? 0
            MainActor.assumeIsolated { self?.interruption(typeRaw: raw, optionsRaw: options) }
        }
    }

    /// A call or alarm takes the microphone: pause, and carry on when the system says we may.
    /// If it doesn't, stop cleanly so the file so far can be sent.
    private func interruption(typeRaw: UInt?, optionsRaw: UInt) {
        guard let typeRaw, let type = AVAudioSession.InterruptionType(rawValue: typeRaw) else { return }
        switch type {
        case .began:
            if state == .recording { recorder?.pause(); state = .paused }
        case .ended:
            guard state == .paused else { return }
            if AVAudioSession.InterruptionOptions(rawValue: optionsRaw).contains(.shouldResume),
               (try? AVAudioSession.sharedInstance().setActive(true)) != nil, recorder?.record() == true {
                state = .recording
            } else {
                _ = stop()
            }
        @unknown default:
            break
        }
    }

    /// Stops and returns the file, or nil when nothing was recorded.
    func stop() -> URL? {
        guard isRecording else { return nil }
        if let interruptionObserver { NotificationCenter.default.removeObserver(interruptionObserver) }
        interruptionObserver = nil
        timer?.invalidate(); timer = nil
        elapsed = recorder?.currentTime ?? elapsed
        recorder?.stop(); recorder = nil
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
        state = .idle
        return fileURL
    }

    static func clock(_ t: TimeInterval) -> String {
        let s = Int(t)
        return String(format: "%d:%02d", s / 60, s % 60)
    }
}
