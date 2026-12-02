import UIKit

/// Sample browser: a few drawn pages. Input moves the state, so the screen can be tried without a server.
extension MockJuneAPI {
    func browser() async throws -> BrowserStatus {
        BrowserStatus(state: .needsYou, url: "https://example.com/checkout", title: "Checkout", note: "Enter the code")
    }

    func browserLive() throws -> any BrowserLive { MockBrowserLive() }
}

final class MockBrowserLive: BrowserLive, @unchecked Sendable {
    private typealias Continuation = AsyncThrowingStream<BrowserDown, Error>.Continuation

    private let lock = NSLock()
    private var state: BrowserState = .needsYou
    private var page = 0
    private var continuation: Continuation?
    private var ticker: Task<Void, Never>?

    static let size = CGSize(width: 1280, height: 800)
    private static let pages: [(url: String, title: String, tint: UIColor)] = [
        ("https://example.com/checkout", "Checkout", UIColor(red: 0.96, green: 0.92, blue: 0.85, alpha: 1)),
        ("https://example.com/orders", "Your orders", UIColor(red: 0.85, green: 0.9, blue: 0.84, alpha: 1)),
        ("https://example.com/help", "Help", UIColor(red: 0.84, green: 0.88, blue: 0.94, alpha: 1)),
    ]

    func messages() -> AsyncThrowingStream<BrowserDown, Error> {
        AsyncThrowingStream { continuation in
            lock.withLock { self.continuation = continuation }
            push(page: 0)
            continuation.yield(.state(.needsYou, note: "Enter the code"))
            // While June works, the page changes now and then.
            let ticker = Task { [weak self] in
                while !Task.isCancelled {
                    try? await Task.sleep(for: .seconds(2))
                    self?.tick()
                }
            }
            lock.withLock { self.ticker = ticker }
            continuation.onTermination = { [weak self] _ in self?.close() }
        }
    }

    func send(_ message: BrowserUp) async throws {
        switch message {
        case .handBack:
            set(.working, note: nil)
        case .back:
            set(.yours, note: nil)
            push(page: max(0, lock.withLock { page } - 1))
        case .go:
            set(.yours, note: nil)
            push(page: 2)
        default:
            set(.yours, note: nil)
        }
    }

    func close() {
        let (c, t) = lock.withLock { () -> (Continuation?, Task<Void, Never>?) in
            defer { continuation = nil; ticker = nil }
            return (continuation, ticker)
        }
        t?.cancel()
        c?.finish()
    }

    private func tick() {
        let (working, index) = lock.withLock { (state == .working, page) }
        if working { push(page: (index + 1) % Self.pages.count) }
    }

    private func set(_ new: BrowserState, note: String?) {
        let c = lock.withLock { () -> Continuation? in
            state = new
            return continuation
        }
        c?.yield(.state(new, note: note))
    }

    private func push(page index: Int) {
        let c = lock.withLock { () -> Continuation? in
            page = index
            return continuation
        }
        let info = Self.pages[index]
        c?.yield(.page(url: info.url, title: info.title))
        if let jpeg = Self.render(title: info.title, url: info.url, tint: info.tint) {
            c?.yield(.frame(image: jpeg, width: Int(Self.size.width), height: Int(Self.size.height)))
        }
    }

    /// A simple drawn page: a header, a few lines and a button.
    private static func render(title: String, url: String, tint: UIColor) -> Data? {
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        let image = UIGraphicsImageRenderer(size: size, format: format).image { ctx in
            tint.setFill()
            ctx.fill(CGRect(origin: .zero, size: size))
            UIColor.white.setFill()
            ctx.fill(CGRect(x: 0, y: 0, width: size.width, height: 90))
            let head: [NSAttributedString.Key: Any] = [.font: UIFont.systemFont(ofSize: 44, weight: .semibold),
                                                       .foregroundColor: UIColor(white: 0.15, alpha: 1)]
            title.draw(at: CGPoint(x: 60, y: 22), withAttributes: head)
            let body: [NSAttributedString.Key: Any] = [.font: UIFont.systemFont(ofSize: 30),
                                                       .foregroundColor: UIColor(white: 0.35, alpha: 1)]
            url.draw(at: CGPoint(x: 60, y: 130), withAttributes: body)
            UIColor(white: 0.5, alpha: 0.25).setFill()
            for i in 0..<4 { ctx.fill(CGRect(x: 60, y: 220 + CGFloat(i) * 70, width: 900 - CGFloat(i) * 120, height: 28)) }
            UIColor(red: 0.72, green: 0.38, blue: 0.25, alpha: 1).setFill()
            UIBezierPath(roundedRect: CGRect(x: 60, y: 560, width: 320, height: 90), cornerRadius: 45).fill()
            let button: [NSAttributedString.Key: Any] = [.font: UIFont.systemFont(ofSize: 36, weight: .medium),
                                                         .foregroundColor: UIColor.white]
            "Continue".draw(at: CGPoint(x: 135, y: 586), withAttributes: button)
        }
        return image.jpegData(compressionQuality: 0.8)
    }
}
