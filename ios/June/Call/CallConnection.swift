import Foundation

// The call socket from docs/api.md ("Call"). Foundation only, so it can be
// tested from a Mac command-line harness without audio.

enum CallState: String, LenientEnum, Sendable {
    case listening, thinking, speaking
    static var fallback: CallState { .listening }
}

/// Messages from the server.
enum CallDown: Sendable, Equatable {
    case state(CallState)
    case caption(who: Who, text: String, final: Bool)
    case card(Card)
    case audio(Data)

    enum Who: String, LenientEnum, Sendable {
        case you, june
        static var fallback: Who { .june }
    }
}

/// Messages to the server.
enum CallUp: Sendable, Equatable {
    /// 16 kHz mono PCM16, little-endian.
    case audio(Data)
    case mute(Bool)
    /// An image already uploaded with `POST /uploads`.
    case image(id: String)
}

enum CallCodec {
    /// Decodes a text frame. Unknown types return nil, so newer servers don't break the call.
    static func decode(_ text: String) -> CallDown? {
        guard let data = text.data(using: .utf8) else { return nil }
        let decoder = JuneCoding.makeDecoder()
        guard let head = try? decoder.decode(Head.self, from: data) else { return nil }
        switch head.type {
        case "state":
            return (try? decoder.decode(StateMessage.self, from: data)).map { .state($0.state) }
        case "caption":
            return (try? decoder.decode(CaptionMessage.self, from: data)).map { .caption(who: $0.who, text: $0.text, final: $0.final) }
        case "card":
            return (try? decoder.decode(CardMessage.self, from: data)).map { .card($0.card) }
        default:
            return nil
        }
    }

    static func encode(_ up: CallUp) -> URLSessionWebSocketTask.Message {
        switch up {
        case .audio(let data):
            return .data(data)
        case .mute(let on):
            return .string(#"{"type":"mute","on":\#(on)}"#)
        case .image(let id):
            let body = (try? JSONSerialization.data(withJSONObject: ["type": "image", "id": id])) ?? Data()
            return .string(String(decoding: body, as: UTF8.self))
        }
    }

    private struct Head: Decodable { let type: String }
    private struct StateMessage: Decodable { let state: CallState }
    private struct CaptionMessage: Decodable { let who: CallDown.Who; let text: String; let final: Bool }
    private struct CardMessage: Decodable { let card: Card }
}

enum CallError: Error, LocalizedError, Sendable {
    case refused
    case closed(String)

    var errorDescription: String? {
        switch self {
        case .refused: "Pair this phone in Settings."
        case .closed(let why): why.isEmpty ? "The call ended." : why
        }
    }
}

/// One call over `GET /v1/call` (a WebSocket). Sends the device token with the handshake.
final class CallConnection: @unchecked Sendable {
    private let task: URLSessionWebSocketTask
    private let onUnauthorized: (@Sendable () -> Void)?
    private let lock = NSLock()
    private var hungUp = false
    /// True once `close()` was called, so ending the call isn't reported as an error.
    private var closedByUs: Bool { lock.withLock { hungUp } }

    /// `apiBase` is the API root including `/v1`, as `HTTPJuneAPI.baseURL` holds it.
    init(apiBase: URL, token: String, session: URLSession = .shared, onUnauthorized: (@Sendable () -> Void)? = nil) {
        self.onUnauthorized = onUnauthorized
        var parts = URLComponents(url: apiBase.appendingPathComponent("call"), resolvingAgainstBaseURL: false)!
        parts.scheme = parts.scheme == "https" ? "wss" : "ws"
        var request = URLRequest(url: parts.url!)
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        task = session.webSocketTask(with: request)
    }

    /// Opens the call and yields messages until it ends. Finishing the stream closes the socket.
    func messages() -> AsyncThrowingStream<CallDown, Error> {
        let task = self.task
        return AsyncThrowingStream { [self] continuation in
            task.resume()
            let reader = Task {
                do {
                    while !Task.isCancelled {
                        switch try await task.receive() {
                        case .string(let text):
                            if let message = CallCodec.decode(text) { continuation.yield(message) }
                        case .data(let data):
                            continuation.yield(.audio(data))
                        @unknown default:
                            break
                        }
                    }
                    continuation.finish()
                } catch {
                    if self.closedByUs { continuation.finish(); return }
                    // A server that refuses before the upgrade answers the handshake with 401/403
                    // (or closes with 1008 policy violation, depending on the stack).
                    let status = (task.response as? HTTPURLResponse)?.statusCode
                    if task.closeCode == .policyViolation || status == 401 || status == 403 {
                        self.onUnauthorized?()
                        continuation.finish(throwing: CallError.refused)
                    } else if let reason = task.closeReason, !reason.isEmpty {
                        continuation.finish(throwing: CallError.closed(String(decoding: reason, as: UTF8.self)))
                    } else {
                        continuation.finish(throwing: error)
                    }
                }
            }
            continuation.onTermination = { _ in
                reader.cancel()
                task.cancel(with: .normalClosure, reason: nil)
            }
        }
    }

    func send(_ message: CallUp) async throws {
        // Resuming is a no-op once running; it keeps a first send from racing `messages()`.
        task.resume()
        try await task.send(CallCodec.encode(message))
    }

    func close() {
        lock.withLock { hungUp = true }
        task.cancel(with: .normalClosure, reason: nil)
    }
}

extension HTTPJuneAPI {
    /// A new call to this server, or nil when the phone isn't paired.
    func makeCall() -> CallConnection? {
        guard let token else { return nil }
        return CallConnection(apiBase: baseURL, token: token, onUnauthorized: onUnauthorized)
    }
}
