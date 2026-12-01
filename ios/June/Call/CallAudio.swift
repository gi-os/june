@preconcurrency import AVFoundation

/// Microphone capture and speaker playback for a call. Capture is 16 kHz mono PCM16 (little-endian),
/// playback takes the same format. Voice processing is on, so June's own voice is cancelled from the
/// microphone and the user can talk over her.
final class CallAudio: @unchecked Sendable {
    enum AudioError: Error, LocalizedError {
        case formatUnavailable
        var errorDescription: String? { "Could not start the audio." }
    }

    /// Called with ~30 ms of 16 kHz mono PCM16 little-endian bytes. Not called while muted.
    var onChunk: (@Sendable (Data) -> Void)? {
        get { lock.withLock { chunkHandler } }
        set { lock.withLock { chunkHandler = newValue } }
    }

    var muted: Bool {
        get { lock.withLock { isMuted } }
        set { lock.withLock { isMuted = newValue } }
    }

    static let sampleRate: Double = 16_000
    private static let chunkSamples = 480   // 30 ms

    private let lock = NSLock()
    private let control = DispatchQueue(label: "june.call.audio")
    private var chunkHandler: (@Sendable (Data) -> Void)?
    private var isMuted = false
    private var running = false
    private var paused = false
    private var pending = Data()           // converted samples not yet sent
    private var oddByte: UInt8?            // half a sample left over from playback data
    private var observers: [NSObjectProtocol] = []

    private var engine = AVAudioEngine()
    private let player = AVAudioPlayerNode()
    private let wireFormat = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: CallAudio.sampleRate, channels: 1, interleaved: true)!
    private let playFormat = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: CallAudio.sampleRate, channels: 1, interleaved: false)!

    // MARK: Permission

    static func requestPermission() async -> Bool {
        await AVAudioApplication.requestRecordPermission()
    }

    // MARK: Start and stop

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
    }

    func stop() {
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
            lock.withLock { pending = Data(); oddByte = nil }
            if wasRunning {
                try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
            }
        }
    }

    deinit { stop() }

    // MARK: Playback

    /// Queues 16 kHz mono PCM16 little-endian audio from June.
    func play(_ data: Data) {
        guard !data.isEmpty else { return }
        var bytes = data
        if let odd = lock.withLock({ () -> UInt8? in let o = oddByte; oddByte = nil; return o }) {
            bytes.insert(odd, at: 0)
        }
        if bytes.count % 2 == 1 {
            let last = bytes.removeLast()
            lock.withLock { oddByte = last }
        }
        let frames = bytes.count / 2
        guard frames > 0,
              let buffer = AVAudioPCMBuffer(pcmFormat: playFormat, frameCapacity: AVAudioFrameCount(frames)),
              let out = buffer.floatChannelData?[0] else { return }
        buffer.frameLength = AVAudioFrameCount(frames)
        bytes.withUnsafeBytes { raw in
            for i in 0..<frames {
                let lo = UInt16(raw[2 * i]), hi = UInt16(raw[2 * i + 1])
                out[i] = Float(Int16(bitPattern: lo | (hi << 8))) / 32768
            }
        }
        control.async { [self] in
            guard lock.withLock({ running && !paused }) else { return }
            player.scheduleBuffer(buffer, completionHandler: nil)
            if !player.isPlaying { player.play() }
        }
    }

    /// Drops audio that is queued but not played yet.
    func flush() {
        lock.withLock { oddByte = nil }
        control.async { [self] in
            guard lock.withLock({ running && !paused }) else { return }
            player.stop()
            player.play()
        }
    }

    // MARK: Engine

    private func buildAndStart() throws {
        let engine = AVAudioEngine()
        self.engine = engine
        let input = engine.inputNode
        // Voice processing (echo cancellation) has to be on before the input format is read.
        try input.setVoiceProcessingEnabled(true)
        let inputFormat = input.outputFormat(forBus: 0)
        guard inputFormat.sampleRate > 0, inputFormat.channelCount > 0,
              let converter = AVAudioConverter(from: inputFormat, to: wireFormat) else {
            throw AudioError.formatUnavailable
        }
        let box = ConverterBox(converter)
        input.installTap(onBus: 0, bufferSize: 1024, format: inputFormat) { [weak self] buffer, _ in
            self?.capture(buffer, box: box)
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

    private func capture(_ buffer: AVAudioPCMBuffer, box: ConverterBox) {
        guard !muted else {
            lock.withLock { pending = Data() }
            return
        }
        let ratio = CallAudio.sampleRate / buffer.format.sampleRate
        let capacity = AVAudioFrameCount(Double(buffer.frameLength) * ratio) + 32
        guard let out = AVAudioPCMBuffer(pcmFormat: wireFormat, frameCapacity: capacity) else { return }
        box.reset(buffer)
        var error: NSError?
        let status = box.converter.convert(to: out, error: &error) { _, inputStatus in
            if let next = box.take() {
                inputStatus.pointee = .haveData
                return next
            }
            inputStatus.pointee = .noDataNow
            return nil
        }
        guard status != .error, error == nil, out.frameLength > 0, let samples = out.int16ChannelData?[0] else { return }
        let count = Int(out.frameLength)
        var data = Data(count: count * 2)
        data.withUnsafeMutableBytes { raw in
            for i in 0..<count {
                let v = UInt16(bitPattern: samples[i])
                raw[2 * i] = UInt8(v & 0xFF)
                raw[2 * i + 1] = UInt8(v >> 8)
            }
        }
        let size = CallAudio.chunkSamples * 2
        var chunks: [Data] = []
        let handler: (@Sendable (Data) -> Void)? = lock.withLock {
            pending.append(data)
            while pending.count >= size {
                chunks.append(Data(pending.prefix(size)))
                pending.removeFirst(size)
            }
            return chunkHandler
        }
        for chunk in chunks { handler?(chunk) }
    }

    // MARK: Interruptions and routes

    private func observe() {
        let center = NotificationCenter.default
        let session = AVAudioSession.sharedInstance()
        let interruption = center.addObserver(forName: AVAudioSession.interruptionNotification, object: session, queue: nil) { [weak self] note in
            let type = (note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt).flatMap(AVAudioSession.InterruptionType.init)
            let options = AVAudioSession.InterruptionOptions(rawValue: (note.userInfo?[AVAudioSessionInterruptionOptionKey] as? UInt) ?? 0)
            guard let self else { return }
            self.control.async { self.handleInterruption(type, options) }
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

    private func handleInterruption(_ type: AVAudioSession.InterruptionType?, _ options: AVAudioSession.InterruptionOptions) {
        guard lock.withLock({ running }) else { return }
        switch type {
        case .began:
            lock.withLock { paused = true; pending = Data() }
            if player.isPlaying { player.stop() }
            engine.pause()
        case .ended:
            guard lock.withLock({ paused }) else { return }
            try? AVAudioSession.sharedInstance().setActive(true)
            restart()
            lock.withLock { paused = false }
        default:
            break
        }
    }

    private func restart() {
        guard lock.withLock({ running && !paused }) else { return }
        teardown()
        lock.withLock { pending = Data() }
        try? buildAndStart()
    }

    private func restartIfStopped() {
        if lock.withLock({ running && !paused }), !engine.isRunning { restart() }
    }
}

/// Feeds one tap buffer at a time to an `AVAudioConverter`.
private final class ConverterBox: @unchecked Sendable {
    let converter: AVAudioConverter
    private let lock = NSLock()
    private var buffer: AVAudioPCMBuffer?
    init(_ converter: AVAudioConverter) { self.converter = converter }
    func reset(_ next: AVAudioPCMBuffer) { lock.withLock { buffer = next } }
    func take() -> AVAudioPCMBuffer? { lock.withLock { let b = buffer; buffer = nil; return b } }
}
