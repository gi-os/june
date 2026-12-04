import Foundation
import CoreGraphics

// The browser socket from docs/api.md ("Browser"). Foundation only, so it can be tested without a screen.

enum BrowserState: String, LenientEnum, Sendable {
    case idle, working
    case needsYou = "needs_you"
    case yours
    static var fallback: BrowserState { .idle }
}

/// Why June needs you in the browser (`help.reason`). A value this app doesn't know reads as `other`.
enum BrowserHelpReason: String, LenientEnum, Sendable {
    case personCheck = "person_check", oneTimeCode = "one_time_code", signIn = "sign_in", payment, other
    static var fallback: BrowserHelpReason { .other }
}

/// What is on the page that a person check has no use for (`help.warning`, new in 0.13). A value this app doesn't know
/// is a warning all the same.
enum BrowserHelpWarning: String, LenientEnum, Sendable {
    case passwordField = "password_field", cardField = "card_field", other
    static var fallback: BrowserHelpWarning { .other }
}

/// What June asked, while she waits for you and while you have the browser (new in 0.13). A server that doesn't send
/// it is an older one: the app words the request from `note` alone, as before.
struct BrowserHelp: Codable, Sendable, Equatable {
    var reason: BrowserHelpReason
    /// The registered domain of the page June was on (`shop.example`). Absent on a blank page.
    var site: String?
    /// The full host of the page June was on (`pay.shop.example`).
    var host: String?
    /// The check is gone (the page moved on, or its answer field is filled): time to give the browser back. It can go
    /// away again if the check comes back, and it never changes who has the browser.
    var done: Bool?
    /// A password or a card field is on the page now, while June waits on a person check: there to be shown plainly.
    var warning: BrowserHelpWarning?
}

/// `GET /browser`. `site` and `host` say where the page is now (new in 0.13), not where June asked.
struct BrowserStatus: Codable, Sendable, Equatable {
    var state: BrowserState
    var url: String?
    var title: String?
    var site: String?
    var host: String?
    var note: String?
    var help: BrowserHelp?
}

/// Messages from the server.
enum BrowserDown: Sendable, Equatable {
    /// A JPEG of the page and its size in pixels.
    case frame(image: Data, width: Int, height: Int)
    case page(url: String, title: String, site: String? = nil, host: String? = nil)
    case state(BrowserState, note: String?, help: BrowserHelp? = nil)
}

enum BrowserKey: String, Sendable, CaseIterable {
    case enter = "Enter", tab = "Tab", backspace = "Backspace", escape = "Escape"
    case up = "ArrowUp", down = "ArrowDown", left = "ArrowLeft", right = "ArrowRight"
}

/// Where a press on the page is: just came down, moving, or let go (new in 0.13, for sliders and drag puzzles).
enum BrowserPointerPhase: String, Sendable {
    case down, move, up
}

/// Messages to the server. Positions are in frame pixels.
enum BrowserUp: Sendable, Equatable {
    case tap(x: Double, y: Double)
    /// A press on the page that stays down while it moves. Always ends with `up`.
    case pointer(BrowserPointerPhase, x: Double, y: Double)
    case scroll(x: Double, y: Double, dx: Double, dy: Double)
    case text(String)
    case key(BrowserKey)
    case go(String)
    case back
    case handBack
}

enum BrowserCodec {
    /// Decodes a text frame. Unknown types return nil, so newer servers don't break the view.
    static func decode(_ text: String) -> BrowserDown? {
        guard let data = text.data(using: .utf8) else { return nil }
        let decoder = JuneCoding.makeDecoder()
        guard let head = try? decoder.decode(Head.self, from: data) else { return nil }
        switch head.type {
        case "frame":
            guard let m = try? decoder.decode(FrameMessage.self, from: data),
                  let image = Data(base64Encoded: m.image) else { return nil }
            return .frame(image: image, width: m.width, height: m.height)
        case "page":
            return (try? decoder.decode(PageMessage.self, from: data)).map {
                .page(url: $0.url ?? "", title: $0.title ?? "", site: $0.site, host: $0.host)
            }
        case "state":
            return (try? decoder.decode(StateMessage.self, from: data)).map { .state($0.state, note: $0.note, help: $0.help) }
        default:
            return nil
        }
    }

    static func encode(_ up: BrowserUp) -> URLSessionWebSocketTask.Message {
        let object: [String: Any]
        switch up {
        case .tap(let x, let y): object = ["type": "tap", "x": x, "y": y]
        case .pointer(let phase, let x, let y): object = ["type": "pointer", "phase": phase.rawValue, "x": x, "y": y]
        case .scroll(let x, let y, let dx, let dy): object = ["type": "scroll", "x": x, "y": y, "dx": dx, "dy": dy]
        case .text(let text): object = ["type": "text", "text": text]
        case .key(let key): object = ["type": "key", "key": key.rawValue]
        case .go(let url): object = ["type": "go", "url": url]
        case .back: object = ["type": "back"]
        case .handBack: object = ["type": "hand_back"]
        }
        let body = (try? JSONSerialization.data(withJSONObject: object, options: [.sortedKeys])) ?? Data()
        return .string(String(decoding: body, as: UTF8.self))
    }

    private struct Head: Decodable { let type: String }
    private struct FrameMessage: Decodable { let image: String; let width: Int; let height: Int }
    private struct PageMessage: Decodable { let url: String?; let title: String?; let site: String?; let host: String? }
    private struct StateMessage: Decodable { let state: BrowserState; let note: String?; let help: BrowserHelp? }
}

/// Where taps land: the picture is drawn aspect-fit inside its view, so there can be bars on two sides.
enum BrowserGeometry {
    /// The rectangle the frame occupies inside a view of `view` size, aspect-fit and centered.
    static func imageRect(view: CGSize, frame: CGSize) -> CGRect {
        guard view.width > 0, view.height > 0, frame.width > 0, frame.height > 0 else { return .zero }
        let scale = min(view.width / frame.width, view.height / frame.height)
        let size = CGSize(width: frame.width * scale, height: frame.height * scale)
        return CGRect(x: (view.width - size.width) / 2, y: (view.height - size.height) / 2,
                      width: size.width, height: size.height)
    }

    /// A point in the view as a pixel in the frame, or nil when it falls on the bars.
    static func framePoint(_ point: CGPoint, view: CGSize, frame: CGSize) -> CGPoint? {
        let rect = imageRect(view: view, frame: frame)
        guard rect.width > 0, rect.contains(point) else { return nil }
        let scale = frame.width / rect.width
        return CGPoint(x: min(max((point.x - rect.minX) * scale, 0), frame.width - 1),
                       y: min(max((point.y - rect.minY) * scale, 0), frame.height - 1))
    }

    /// A drag in view points as a distance in frame pixels.
    static func frameDistance(_ points: CGSize, view: CGSize, frame: CGSize) -> CGSize {
        let rect = imageRect(view: view, frame: frame)
        guard rect.width > 0 else { return .zero }
        let scale = frame.width / rect.width
        return CGSize(width: points.width * scale, height: points.height * scale)
    }
}

/// One live browser connection. The real one is a WebSocket; sample mode has its own.
protocol BrowserLive: Sendable {
    /// Opens the connection and yields messages until it ends.
    func messages() -> AsyncThrowingStream<BrowserDown, Error>
    func send(_ message: BrowserUp) async throws
    func close()
}

enum BrowserError: Error, LocalizedError, Sendable {
    case refused
    case closed(String)

    var errorDescription: String? {
        switch self {
        case .refused: "Pair this phone in Settings."
        case .closed(let why): why.isEmpty ? "Could not connect." : why
        }
    }
}

/// `GET /v1/browser/live` (a WebSocket). Sends the device token with the handshake.
final class BrowserConnection: BrowserLive, @unchecked Sendable {
    private let task: URLSessionWebSocketTask
    /// The handshake request, with the device token.
    let request: URLRequest
    private let confirmsUnauthorized: @Sendable () async -> Bool
    private let lock = NSLock()
    private var closing = false
    private var closedByUs: Bool { lock.withLock { closing } }

    /// `apiBase` is the API root including `/v1`, as `HTTPJuneAPI.baseURL` holds it.
    init(apiBase: URL, token: String, session: URLSession = .shared,
         confirmsUnauthorized: @escaping @Sendable () async -> Bool = { false }) {
        self.confirmsUnauthorized = confirmsUnauthorized
        var parts = URLComponents(url: apiBase.appendingPathComponent("browser/live"), resolvingAgainstBaseURL: false)!
        parts.scheme = parts.scheme == "https" ? "wss" : "ws"
        var request = URLRequest(url: parts.url!)
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        self.request = request
        task = session.webSocketTask(with: request)
        // Frames are base64 JPEGs, well past the 1 MB default.
        task.maximumMessageSize = 16 * 1024 * 1024
    }

    func messages() -> AsyncThrowingStream<BrowserDown, Error> {
        let task = self.task
        return AsyncThrowingStream { [self] continuation in
            task.resume()
            let reader = Task {
                do {
                    while !Task.isCancelled {
                        if case .string(let text) = try await task.receive(), let message = BrowserCodec.decode(text) {
                            continuation.yield(message)
                        }
                    }
                    continuation.finish()
                } catch {
                    if self.closedByUs { continuation.finish(); return }
                    let status = (task.response as? HTTPURLResponse)?.statusCode
                    let rejected = Self.needsAuthorizationCheck(
                        closeCode: task.closeCode, status: status, errorCode: (error as? URLError)?.code
                    )
                    if rejected, await self.confirmsUnauthorized() {
                        continuation.finish(throwing: BrowserError.refused)
                    } else if let reason = task.closeReason, !reason.isEmpty {
                        continuation.finish(throwing: BrowserError.closed(String(decoding: reason, as: UTF8.self)))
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

    // Older servers may reject the upgrade even when the device token is valid.
    static func needsAuthorizationCheck(closeCode: URLSessionWebSocketTask.CloseCode, status: Int?,
                                        errorCode: URLError.Code?) -> Bool {
        closeCode == .policyViolation || status == 401 || status == 403 || errorCode == .badServerResponse
    }

    func send(_ message: BrowserUp) async throws {
        task.resume()
        try await task.send(BrowserCodec.encode(message))
    }

    func close() {
        lock.withLock { closing = true }
        task.cancel(with: .normalClosure, reason: nil)
    }
}
