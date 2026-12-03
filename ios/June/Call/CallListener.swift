@preconcurrency import AVFoundation
import Speech

/// On-device speech recognition for a call (iOS 26 `SpeechAnalyzer` with `SpeechTranscriber`).
/// Nothing is sent to Apple or to the server: only the text the server gets as `say`.
final class CallListener: @unchecked Sendable {
    enum Event: Sendable, Equatable {
        /// `final` is false for text that may still change.
        case text(String, final: Bool)
        case failed(String)
    }

    enum ListenError: Error, LocalizedError {
        case unsupportedLanguage
        case modelMissing
        case formatUnavailable
        var errorDescription: String? {
            switch self {
            case .unsupportedLanguage: "Speech recognition does not support this language on this phone."
            case .modelMissing: "Could not get the speech model. Connect to the internet once, then try again."
            case .formatUnavailable: "Could not start speech recognition."
            }
        }
    }

    private let lock = NSLock()
    private var input: AsyncStream<AnalyzerInput>.Continuation?
    private var analyzer: SpeechAnalyzer?
    private var resultsTask: Task<Void, Never>?
    private var converter: AVAudioConverter?
    private var sourceFormat: AVAudioFormat?
    private var targetFormat: AVAudioFormat?

    /// Prepares the model and starts recognizing. Feed microphone buffers with `feed`.
    /// Throws if the language isn't supported or the model can't be installed.
    func start(locale: Locale = .current, events: @escaping @Sendable (Event) -> Void) async throws {
        guard SpeechTranscriber.isAvailable,
              let supported = await SpeechTranscriber.supportedLocale(equivalentTo: locale) else {
            throw ListenError.unsupportedLanguage
        }
        let transcriber = SpeechTranscriber(locale: supported, preset: .progressiveTranscription)
        try await Self.ensureModel(for: transcriber)
        guard let format = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [transcriber]) else {
            throw ListenError.formatUnavailable
        }
        let (stream, continuation) = AsyncStream<AnalyzerInput>.makeStream()
        let analyzer = SpeechAnalyzer(modules: [transcriber])
        lock.withLock {
            self.input = continuation
            self.analyzer = analyzer
            self.targetFormat = format
        }
        resultsTask = Task {
            do {
                for try await result in transcriber.results {
                    events(.text(String(result.text.characters), final: result.isFinal))
                }
            } catch {
                if !Task.isCancelled { events(.failed(error.userMessage)) }
            }
        }
        try await analyzer.start(inputSequence: stream)
    }

    /// Hands one microphone buffer to the recognizer. Call from one thread at a time.
    func feed(_ buffer: AVAudioPCMBuffer) {
        let (continuation, target) = lock.withLock { (input, targetFormat) }
        guard let continuation, let target else { return }
        if buffer.format == target {
            continuation.yield(AnalyzerInput(buffer: buffer))
            return
        }
        if sourceFormat != buffer.format {
            sourceFormat = buffer.format
            converter = AVAudioConverter(from: buffer.format, to: target)
        }
        guard let converter else { return }
        let ratio = target.sampleRate / buffer.format.sampleRate
        let capacity = AVAudioFrameCount(Double(buffer.frameLength) * ratio) + 64
        guard let out = AVAudioPCMBuffer(pcmFormat: target, frameCapacity: capacity) else { return }
        var supplied = false
        var error: NSError?
        let status = converter.convert(to: out, error: &error) { _, inputStatus in
            if supplied { inputStatus.pointee = .noDataNow; return nil }
            supplied = true
            inputStatus.pointee = .haveData
            return buffer
        }
        guard status != .error, error == nil, out.frameLength > 0 else { return }
        continuation.yield(AnalyzerInput(buffer: out))
    }

    func stop() {
        let (continuation, analyzer) = lock.withLock { () -> (AsyncStream<AnalyzerInput>.Continuation?, SpeechAnalyzer?) in
            let c = (input, self.analyzer)
            input = nil
            self.analyzer = nil
            return c
        }
        continuation?.finish()
        resultsTask?.cancel()
        resultsTask = nil
        if let analyzer { Task { await analyzer.cancelAndFinishNow() } }
    }

    /// Makes sure the on-device model for this language is installed, downloading it if needed.
    private static func ensureModel(for transcriber: SpeechTranscriber) async throws {
        let status = await AssetInventory.status(forModules: [transcriber])
        switch status {
        case .installed:
            return
        case .unsupported:
            throw ListenError.unsupportedLanguage
        case .supported, .downloading:
            do {
                if let request = try await AssetInventory.assetInstallationRequest(supporting: [transcriber]) {
                    try await request.downloadAndInstall()
                }
            } catch {
                throw ListenError.modelMissing
            }
            guard await AssetInventory.status(forModules: [transcriber]) == .installed else { throw ListenError.modelMissing }
        @unknown default:
            throw ListenError.modelMissing
        }
    }
}
