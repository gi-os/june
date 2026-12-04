import UIKit

/// Sample browser: a few drawn pages. The first one is a person check, so the whole hand-off can be tried without a
/// server: June stopped on it, you tick the box, and the button gives the browser back. Input moves the state.
extension MockJuneAPI {
    func browser() async throws -> BrowserStatus {
        BrowserStatus(state: .needsYou, url: MockBrowserLive.checkURL, title: "Checkout", site: "example.com",
                      host: "example.com", note: MockBrowserLive.checkNote, help: MockBrowserLive.checkHelp)
    }

    func browserLive() throws -> any BrowserLive { MockBrowserLive() }
}

final class MockBrowserLive: BrowserLive, @unchecked Sendable {
    private typealias Continuation = AsyncThrowingStream<BrowserDown, Error>.Continuation

    private let lock = NSLock()
    private var state: BrowserState = .needsYou
    private var page = 0
    /// Whether the box on the person check is ticked.
    private var verified = false
    private var lastInput = Date.distantPast
    /// Which person check the first page shows: a box to tick, or a slider to drag across (`-JuneCheck slider`).
    private enum Check { case box, slider }
    private let check: Check = LaunchFlags.string("JuneCheck") == "slider" ? .slider : .box
    /// How far along its track the slider's handle is, 0 to 1, and whether a finger holds it.
    private var handle: CGFloat = 0
    private var holding = false
    /// What June asked, from her asking until the browser is hers again (the server's `help`).
    private var help: BrowserHelp? = MockBrowserLive.checkHelp
    private var continuation: Continuation?
    private var ticker: Task<Void, Never>?

    static let size = CGSize(width: 1280, height: 800)
    static let checkNote = "Solve the check on example.com"
    /// What a server that knows person checks says along with the note.
    static let checkHelp = BrowserHelp(reason: .personCheck, site: "example.com", host: "example.com")
    static let checkURL = "https://example.com/checkout"
    /// The box of the person check, in page pixels. It is small on purpose: on a phone, ticking it takes a zoom.
    static let checkBox = CGRect(x: 384, y: 392, width: 56, height: 56)
    /// What counts as a tap on it: the box and its words, as on a real check.
    static let checkRow = CGRect(x: 364, y: 372, width: 520, height: 96)
    /// The checkout's button, in page pixels. It takes you on once the box is ticked.
    static let continueButton = CGRect(x: 384, y: 524, width: 260, height: 76)
    /// The slider's track, in page pixels. Its handle is a square as high as the track.
    static let track = CGRect(x: 384, y: 392, width: 520, height: 64)

    private static let pages: [(url: String, title: String, tint: UIColor)] = [
        (checkURL, "Checkout", UIColor(red: 0.96, green: 0.92, blue: 0.85, alpha: 1)),
        ("https://example.com/orders", "Your orders", UIColor(red: 0.85, green: 0.9, blue: 0.84, alpha: 1)),
        ("https://example.com/help", "Help", UIColor(red: 0.84, green: 0.88, blue: 0.94, alpha: 1)),
    ]

    func messages() -> AsyncThrowingStream<BrowserDown, Error> {
        AsyncThrowingStream { continuation in
            lock.withLock { self.continuation = continuation }
            continuation.yield(.state(.needsYou, note: Self.checkNote, help: Self.checkHelp))
            push(page: 0)
            // While June works, the page changes now and then. With no input from you for the idle time, she may go on.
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
            lock.withLock { verified = false }
            set(.working, note: nil)
        case .back:
            // Back off the page with the password field, and the warning goes with it.
            lock.withLock { help?.warning = nil }
            took()
            push(page: max(0, lock.withLock { page } - 1))
        case .go:
            // The page it goes to has a password field: a person check has no use for one, so the server warns.
            lock.withLock { help?.warning = .passwordField }
            took()
            push(page: 2)
        case .pointer(let phase, let x, let y):
            slide(phase, CGPoint(x: x, y: y))
        case .tap(let x, let y):
            // Ticking the box clears the check: the server then says it looks done.
            let ticked = lock.withLock { () -> Bool in
                guard check == .box, page == 0, !verified, Self.checkRow.contains(CGPoint(x: x, y: y)) else { return false }
                verified = true
                help?.done = true
                return true
            }
            // With the box ticked, the button takes you on to the next page.
            let goesOn = lock.withLock { page == 0 && verified && !ticked && Self.continueButton.contains(CGPoint(x: x, y: y)) }
            took()
            if ticked { push(page: 0) } else if goesOn { push(page: 1) }
        default:
            took()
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
        let (current, index, last) = lock.withLock { (state, page, lastInput) }
        if current == .working { push(page: index == 1 ? 2 : 1) }
        if current == .yours, Date.now.timeIntervalSince(last) >= BrowserIdle.limit { set(.idle, note: nil) }
    }

    /// A press on the slider: it takes hold of the handle, follows the finger, and clears the check if it is let go
    /// at the far end (else the handle goes back).
    private func slide(_ phase: BrowserPointerPhase, _ at: CGPoint) {
        guard check == .slider else { took(); return }
        let changed = lock.withLock { () -> Bool in
            guard page == 0, !verified else { return false }
            let travel = Self.track.width - Self.track.height
            switch phase {
            case .down:
                let handleRect = CGRect(x: Self.track.minX + handle * travel, y: Self.track.minY,
                                        width: Self.track.height, height: Self.track.height).insetBy(dx: -30, dy: -30)
                holding = handleRect.contains(at)
                return holding
            case .move:
                guard holding else { return false }
                handle = min(max((at.x - Self.track.minX - Self.track.height / 2) / travel, 0), 1)
                lastInput = .now
                return true
            case .up:
                guard holding else { return false }
                holding = false
                if handle >= 0.95 { verified = true; help?.done = true } else { handle = 0 }
                return true
            }
        }
        if phase != .move { took() }
        if changed { push(page: 0) }
    }

    /// Any input takes the browser.
    private func took() {
        lock.withLock { lastInput = .now }
        set(.yours, note: nil)
    }

    private func set(_ new: BrowserState, note: String?) {
        let (c, asked) = lock.withLock { () -> (Continuation?, BrowserHelp?) in
            state = new
            // The request ends when the browser is hers again.
            if new == .idle || new == .working { help = nil }
            return (continuation, help)
        }
        c?.yield(.state(new, note: note, help: asked))
    }

    private func push(page index: Int) {
        let (c, ticked, along) = lock.withLock { () -> (Continuation?, Bool, CGFloat) in
            page = index
            return (continuation, verified, handle)
        }
        let info = Self.pages[index]
        // A page that has been checked says so in its title, which is how a test sees where a tap landed.
        let title = index == 0 && ticked ? "\(info.title), verified" : info.title
        c?.yield(.page(url: info.url, title: title, site: "example.com", host: "example.com"))
        let jpeg = index == 0 ? Self.renderCheck(verified: ticked, slider: check == .slider, handle: along)
                              : Self.render(title: info.title, url: info.url, tint: info.tint)
        if let jpeg {
            c?.yield(.frame(image: jpeg, width: Int(Self.size.width), height: Int(Self.size.height)))
        }
    }

    private static var headStyle: [NSAttributedString.Key: Any] {
        [.font: UIFont.systemFont(ofSize: 44, weight: .semibold), .foregroundColor: UIColor(white: 0.15, alpha: 1)]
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
            title.draw(at: CGPoint(x: 60, y: 22), withAttributes: headStyle)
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

    /// The checkout page with a person check in the middle: a card, a small box with its words, and a button that
    /// only works once the box is ticked.
    private static func renderCheck(verified: Bool, slider: Bool, handle: CGFloat) -> Data? {
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        let clay = UIColor(red: 0.72, green: 0.38, blue: 0.25, alpha: 1)
        let sage = UIColor(red: 0.37, green: 0.48, blue: 0.34, alpha: 1)
        let image = UIGraphicsImageRenderer(size: size, format: format).image { ctx in
            pages[0].tint.setFill()
            ctx.fill(CGRect(origin: .zero, size: size))
            UIColor.white.setFill()
            ctx.fill(CGRect(x: 0, y: 0, width: size.width, height: 90))
            "Checkout".draw(at: CGPoint(x: 60, y: 22), withAttributes: headStyle)

            let card = UIBezierPath(roundedRect: CGRect(x: 330, y: 200, width: 620, height: 430), cornerRadius: 28)
            UIColor.white.setFill()
            card.fill()
            UIColor(white: 0.84, alpha: 1).setStroke()
            card.lineWidth = 2
            card.stroke()
            "Quick check".draw(at: CGPoint(x: 384, y: 240), withAttributes: headStyle)
            let sub: [NSAttributedString.Key: Any] = [.font: UIFont.systemFont(ofSize: 28),
                                                      .foregroundColor: UIColor(white: 0.4, alpha: 1)]
            (slider ? "Slide to the end to go on." : "Confirm you are a person to go on.")
                .draw(at: CGPoint(x: 384, y: 306), withAttributes: sub)

            if slider {
                drawSlider(verified: verified, handle: handle, sage: sage, clay: clay)
            }
            let box = UIBezierPath(roundedRect: checkBox, cornerRadius: 12)
            if slider {
                // no box on this one
            } else if verified {
                sage.setFill()
                box.fill()
                let tick = UIBezierPath()
                tick.move(to: CGPoint(x: checkBox.minX + 13, y: checkBox.midY + 2))
                tick.addLine(to: CGPoint(x: checkBox.minX + 24, y: checkBox.maxY - 15))
                tick.addLine(to: CGPoint(x: checkBox.maxX - 12, y: checkBox.minY + 15))
                UIColor.white.setStroke()
                tick.lineWidth = 7
                tick.lineCapStyle = .round
                tick.lineJoinStyle = .round
                tick.stroke()
            } else {
                UIColor.white.setFill()
                box.fill()
                UIColor(white: 0.55, alpha: 1).setStroke()
                box.lineWidth = 4
                box.stroke()
            }
            let label: [NSAttributedString.Key: Any] = [.font: UIFont.systemFont(ofSize: 34),
                                                        .foregroundColor: UIColor(white: 0.15, alpha: 1)]
            if !slider { "I am a person".draw(at: CGPoint(x: checkBox.maxX + 28, y: checkBox.minY + 10), withAttributes: label) }

            (verified ? clay : UIColor(white: 0.82, alpha: 1)).setFill()
            UIBezierPath(roundedRect: CGRect(x: 384, y: 524, width: 260, height: 76), cornerRadius: 38).fill()
            let button: [NSAttributedString.Key: Any] = [.font: UIFont.systemFont(ofSize: 32, weight: .medium),
                                                         .foregroundColor: verified ? UIColor.white : UIColor(white: 0.5, alpha: 1)]
            "Continue".draw(at: CGPoint(x: 450, y: 545), withAttributes: button)
        }
        return image.jpegData(compressionQuality: 0.8)
    }

    /// The slider: a track, a handle that is as high as the track, and what it has covered.
    private static func drawSlider(verified: Bool, handle: CGFloat, sage: UIColor, clay: UIColor) {
        let travel = track.width - track.height
        let handleX = track.minX + (verified ? 1 : handle) * travel
        UIColor(white: 0.9, alpha: 1).setFill()
        UIBezierPath(roundedRect: track, cornerRadius: track.height / 2).fill()
        (verified ? sage : clay.withAlphaComponent(0.35)).setFill()
        UIBezierPath(roundedRect: CGRect(x: track.minX, y: track.minY, width: handleX - track.minX + track.height,
                                         height: track.height), cornerRadius: track.height / 2).fill()
        let knob = CGRect(x: handleX, y: track.minY, width: track.height, height: track.height).insetBy(dx: 4, dy: 4)
        UIColor.white.setFill()
        UIBezierPath(roundedRect: knob, cornerRadius: knob.height / 2).fill()
        UIColor(white: 0.5, alpha: 1).setStroke()
        let arrow = UIBezierPath()
        arrow.move(to: CGPoint(x: knob.midX - 8, y: knob.midY - 12))
        arrow.addLine(to: CGPoint(x: knob.midX + 8, y: knob.midY))
        arrow.addLine(to: CGPoint(x: knob.midX - 8, y: knob.midY + 12))
        arrow.lineWidth = 5
        arrow.lineCapStyle = .round
        arrow.lineJoinStyle = .round
        arrow.stroke()
    }
}
