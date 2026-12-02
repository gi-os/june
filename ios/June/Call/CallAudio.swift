@preconcurrency import AVFoundation

/// The call's audio engine. The microphone feeds speech recognition, and June's voice is rendered
/// into the same engine (`AVSpeechSynthesizer.write` into a player node). Voice processing is on,
/// so echo cancellation sees exactly what the speaker plays and June doesn't hear herself.
final class CallAudio: @unchecked Sendable {
    enum AudioError: Error, LocalizedError {
        case formatUnavailable
        var errorDescription: String? { "Could not start the audio." }
    }

    /// Called with each microphone buffer (the input node's format). Not called while muted.
    var onBuffer: (@Sendable (AVAudioPCMBuffer) -> Void)? {
        get { lock.withLock { bufferHandler } }
        set { lock.withLock { bufferHandler = newValue } }
    }

    /// Pauses listening on this phone only. Speaking is not affected.
    var muted: Bool {
        get { lock.withLock { isMuted } }
        set { lock.withLock { isMuted = newValue } }
    }

    /// True while June has speech queued or playing.
    var isSpeaking: Bool { lock.withLock { synthesizing > 0 || scheduled > 0 } }

    private let lock = NSLock()
    private let control = DispatchQueue(label: "june.call.audio")
    private var bufferHandler: (@Sendable (AVAudioPCMBuffer) -> Void)?
    private var isMuted = false
    private var running = false
    private var paused = false
    private var observers: [NSObjectProtocol] = []

    // Speech. `generation` changes on every stop, so late buffers from a dropped sentence are ignored.
    private var generation = 0
    private var synthesizing = 0     // sentences handed to the synthesizer and not finished
    private var scheduled = 0        // buffers on the player that haven't played yet
    private let synthesizer = AVSpeechSynthesizer()
    private let voice = CallAudio.bestVoice()

    /// The best voice installed for this phone's language: premium or enhanced when there is one (Settings >
    /// Accessibility > Read & Speak > Voices downloads them), else the system default.
    static func bestVoice() -> AVSpeechSynthesisVoice? {
        let fallback = AVSpeechSynthesisVoice(language: Locale.current.identifier.replacingOccurrences(of: "_", with: "-"))
            ?? AVSpeechSynthesisVoice(language: "en-US")
        let voices = AVSpeechSynthesisVoice.speechVoices().map {
            VoicePick.Voice(id: $0.identifier, name: $0.name, language: $0.language, quality: $0.quality.rawValue, novelty: !$0.voiceTraits.isEmpty)
        }
        guard let pick = VoicePick.best(of: voices, language: fallback?.language ?? "en-US", defaultName: fallback?.name) else { return fallback }
        return AVSpeechSynthesisVoice(identifier: pick.id) ?? fallback
    }

    private var engine = AVAudioEngine()
    private let player = AVAudioPlayerNode()
    private let playFormat = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 22_050, channels: 1, interleaved: false)!

    // MARK: Permission

    static func requestPermission() async -> Bool {
        await AVAudioApplication.requestRecordPermission()
    }

    // MARK: Start and stop

    /// The microphone's format, available once started. Recognition converts from it.
    var inputFormat: AVAudioFormat? { lock.withLock { micFormat } }
    private var micFormat: AVAudioFormat?

    func start() throws {
        try control.sync {
            guard !lock.withLock({ running }) else { return }
            let session = AVAudioSession.sharedInstance()
            try session.setCategory(.playAndRecord, mode: .voiceChat, options: [.defaultToSpeaker, .allowBluetoothA2DP])
            try session.setActive(true)
            do {
                try buildAndStart()
            } catch {
                teardown()
                try? session.setActive(false, options: .notifyOthersOnDeactivation)
                throw error
            }
            lock.withLock { running = true; paused = false }
            observe()
        }
        warmVoice()
    }

    /// Has the synthesizer load the voice now, while you talk, so June's first sentence doesn't wait for it.
    private func warmVoice() {
        let utterance = AVSpeechUtterance(string: "Hi.")
        utterance.voice = voice
        synthesizer.write(utterance) { _ in }   // rendered and dropped: nothing is played
    }

    func stop() {
        stopSpeaking()
        control.sync {
            let wasRunning = lock.withLock { () -> Bool in
                let was = running
                running = false
                paused = false
                return was
            }
            let seen = lock.withLock { () -> [NSObjectProtocol] in
                let o = observers
                observers = []
                return o
            }
            seen.forEach { NotificationCenter.default.removeObserver($0) }
            teardown()
            if wasRunning {
                try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
            }
        }
    }

    deinit { stop() }

    // MARK: Speaking

    /// Queues one sentence. It is rendered by the synthesizer into the engine, behind what is already queued.
    /// `onStart` gets the time (`systemUptime`) its first audio is handed to the speaker.
    func speak(_ sentence: String, onStart: (@Sendable (TimeInterval) -> Void)? = nil) {
        let text = sentence.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        let gen = lock.withLock { () -> Int in synthesizing += 1; return generation }
        let utterance = AVSpeechUtterance(string: text)
        utterance.voice = voice
        // The synthesizer reports an empty buffer when the sentence is done.
        var converter: AVAudioConverter?
        var sourceFormat: AVAudioFormat?
        var onStart = onStart
        synthesizer.write(utterance) { [weak self] buffer in
            guard let self, let pcm = buffer as? AVAudioPCMBuffer else { return }
            if pcm.frameLength == 0 {
                self.lock.withLock { if self.generation == gen { self.synthesizing = max(0, self.synthesizing - 1) } }
                return
            }
            if sourceFormat != pcm.format {
                sourceFormat = pcm.format
                converter = AVAudioConverter(from: pcm.format, to: self.playFormat)
            }
            guard let converter, let out = Self.convert(pcm, with: converter, to: self.playFormat) else { return }
            self.schedule(out, generation: gen, onStart: onStart)
            onStart = nil
        }
    }

    /// Stops speaking now and drops everything queued.
    func stopSpeaking() {
        lock.withLock { generation += 1; synthesizing = 0; scheduled = 0 }
        synthesizer.stopSpeaking(at: .immediate)
        control.async { [self] in
            guard lock.withLock({ running && !paused }) else { return }
            player.stop()
        }
    }

    private func schedule(_ buffer: AVAudioPCMBuffer, generation gen: Int, onStart: (@Sendable (TimeInterval) -> Void)? = nil) {
        let ok = lock.withLock { () -> Bool in
            guard generation == gen else { return false }
            scheduled += 1
            return true
        }
        guard ok else { return }
        control.async { [self] in
            guard lock.withLock({ running && !paused && generation == gen }) else { return }
            player.scheduleBuffer(buffer, completionCallbackType: .dataPlayedBack) { [weak self] _ in
                guard let self else { return }
                self.lock.withLock { if self.generation == gen { self.scheduled = max(0, self.scheduled - 1) } }
            }
            if !player.isPlaying { player.play() }
            onStart?(ProcessInfo.processInfo.systemUptime)
        }
    }

    private static func convert(_ input: AVAudioPCMBuffer, with converter: AVAudioConverter, to format: AVAudioFormat) -> AVAudioPCMBuffer? {
        let ratio = format.sampleRate / input.format.sampleRate
        let capacity = AVAudioFrameCount(Double(input.frameLength) * ratio) + 64
        guard let out = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: capacity) else { return nil }
        var supplied = false
        var error: NSError?
        let status = converter.convert(to: out, error: &error) { _, inputStatus in
            if supplied {
                inputStatus.pointee = .noDataNow
                return nil
            }
            supplied = true
            inputStatus.pointee = .haveData
            return input
        }
        guard status != .error, error == nil, out.frameLength > 0 else { return nil }
        return out
    }

    // MARK: Engine

    private func buildAndStart() throws {
        let engine = AVAudioEngine()
        self.engine = engine
        let input = engine.inputNode
        // Voice processing (echo cancellation) has to be on before the input format is read.
        try input.setVoiceProcessingEnabled(true)
        let inputFormat = input.outputFormat(forBus: 0)
        guard inputFormat.sampleRate > 0, inputFormat.channelCount > 0 else { throw AudioError.formatUnavailable }
        lock.withLock { micFormat = inputFormat }
        input.installTap(onBus: 0, bufferSize: 1024, format: inputFormat) { [weak self] buffer, _ in
            guard let self else { return }
            let handler: (@Sendable (AVAudioPCMBuffer) -> Void)? = self.lock.withLock { self.isMuted ? nil : self.bufferHandler }
            handler?(buffer)
        }
        engine.attach(player)
        engine.connect(player, to: engine.mainMixerNode, format: playFormat)
        engine.prepare()
        try engine.start()
    }

    private func teardown() {
        if player.isPlaying { player.stop() }
        engine.inputNode.removeTap(onBus: 0)
        if engine.isRunning { engine.stop() }
        if player.engine != nil { engine.detach(player) }
    }

    // MARK: Interruptions and routes

    private func observe() {
        let center = NotificationCenter.default
        let session = AVAudioSession.sharedInstance()
        let interruption = center.addObserver(forName: AVAudioSession.interruptionNotification, object: session, queue: nil) { [weak self] note in
            let type = (note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt).flatMap(AVAudioSession.InterruptionType.init)
            guard let self else { return }
            self.control.async { self.handleInterruption(type) }
        }
        let config = center.addObserver(forName: .AVAudioEngineConfigurationChange, object: nil, queue: nil) { [weak self] _ in
            guard let self else { return }
            self.control.async { self.restart() }
        }
        let route = center.addObserver(forName: AVAudioSession.routeChangeNotification, object: session, queue: nil) { [weak self] note in
            let reason = (note.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt).flatMap(AVAudioSession.RouteChangeReason.init)
            // The engine reports most changes itself; a lost device only needs a restart if it stopped.
            if reason == .oldDeviceUnavailable, let self { self.control.async { self.restartIfStopped() } }
        }
        lock.withLock { observers = [interruption, config, route] }
    }

    private func handleInterruption(_ type: AVAudioSession.InterruptionType?) {
        guard lock.withLock({ running }) else { return }
        switch type {
        case .began:
            lock.withLock { paused = true; generation += 1; synthesizing = 0; scheduled = 0 }
            synthesizer.stopSpeaking(at: .immediate)
            if player.isPlaying { player.stop() }
            engine.pause()
        case .ended:
            guard lock.withLock({ paused }) else { return }
            try? AVAudioSession.sharedInstance().setActive(true)
            lock.withLock { paused = false }
            restart()
        default:
            break
        }
    }

    private func restart() {
        guard lock.withLock({ running && !paused }) else { return }
        teardown()
        try? buildAndStart()
    }

    private func restartIfStopped() {
        if lock.withLock({ running && !paused }), !engine.isRunning { restart() }
    }
}
