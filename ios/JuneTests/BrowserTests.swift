import Foundation
import Testing
@testable import June

/// Contract 0.5: June's browser.
struct BrowserCodecTests {

    private func json(_ message: URLSessionWebSocketTask.Message) throws -> [String: Any] {
        guard case .string(let text) = message else { Issue.record("expected a text frame"); return [:] }
        return try #require(JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any])
    }

    @Test func encodesTapAndScroll() throws {
        let tap = try json(BrowserCodec.encode(.tap(x: 640, y: 400)))
        #expect(tap["type"] as? String == "tap")
        #expect(tap["x"] as? Double == 640)
        #expect(tap["y"] as? Double == 400)
        let scroll = try json(BrowserCodec.encode(.scroll(x: 10, y: 20, dx: 0, dy: -300)))
        #expect(scroll["type"] as? String == "scroll")
        #expect(scroll["dy"] as? Double == -300)
        #expect(scroll["dx"] as? Double == 0)
    }

    @Test func encodesTextKeysAndNavigation() throws {
        #expect(try json(BrowserCodec.encode(.text("hello")))["text"] as? String == "hello")
        let key = try json(BrowserCodec.encode(.key(.backspace)))
        #expect(key["type"] as? String == "key")
        #expect(key["key"] as? String == "Backspace")
        #expect(try json(BrowserCodec.encode(.key(.up)))["key"] as? String == "ArrowUp")
        #expect(try json(BrowserCodec.encode(.go("https://example.com")))["url"] as? String == "https://example.com")
        #expect(try json(BrowserCodec.encode(.back))["type"] as? String == "back")
        #expect(try json(BrowserCodec.encode(.handBack))["type"] as? String == "hand_back")
    }

    @Test func decodesFrame() throws {
        let bytes = Data([0xFF, 0xD8, 0xFF, 0xD9])
        let text = #"{"type":"frame","image":"\#(bytes.base64EncodedString())","width":1280,"height":800}"#
        #expect(BrowserCodec.decode(text) == .frame(image: bytes, width: 1280, height: 800))
        #expect(BrowserCodec.decode(#"{"type":"frame","image":"not base64!","width":1,"height":1}"#) == nil)
    }

    @Test func decodesPageAndState() {
        #expect(BrowserCodec.decode(#"{"type":"page","url":"https://example.com","title":"Example"}"#)
                == .page(url: "https://example.com", title: "Example"))
        #expect(BrowserCodec.decode(#"{"type":"state","state":"needs_you","note":"Enter the code"}"#)
                == .state(.needsYou, note: "Enter the code"))
        #expect(BrowserCodec.decode(#"{"type":"state","state":"working"}"#) == .state(.working, note: nil))
        #expect(BrowserCodec.decode(#"{"type":"state","state":"somethingnew"}"#) == .state(.idle, note: nil))
    }

    @Test func ignoresUnknownMessages() {
        #expect(BrowserCodec.decode(#"{"type":"cursor","x":1}"#) == nil)
        #expect(BrowserCodec.decode("nonsense") == nil)
    }

    @Test func decodesStatus() throws {
        let data = Data(#"{"state":"needs_you","url":"https://example.com","title":"Example","note":"Solve the check"}"#.utf8)
        let status = try JuneCoding.makeDecoder().decode(BrowserStatus.self, from: data)
        #expect(status == BrowserStatus(state: .needsYou, url: "https://example.com", title: "Example", note: "Solve the check"))
        let bare = try JuneCoding.makeDecoder().decode(BrowserStatus.self, from: Data(#"{"state":"idle"}"#.utf8))
        #expect(bare.url == nil)
    }
}

struct BrowserGeometryTests {
    let frame = CGSize(width: 1280, height: 800)

    @Test func fillsViewOfSameShape() throws {
        let view = CGSize(width: 640, height: 400)
        let p = try #require(BrowserGeometry.framePoint(CGPoint(x: 320, y: 200), view: view, frame: frame))
        #expect(p == CGPoint(x: 640, y: 400))
    }

    @Test func accountsForBarsAboveAndBelow() throws {
        // A tall view: the picture is 400 wide and 250 tall, centered, with 125 above and below.
        let view = CGSize(width: 400, height: 500)
        let rect = BrowserGeometry.imageRect(view: view, frame: frame)
        #expect(rect == CGRect(x: 0, y: 125, width: 400, height: 250))
        let p = try #require(BrowserGeometry.framePoint(CGPoint(x: 200, y: 250), view: view, frame: frame))
        #expect(p == CGPoint(x: 640, y: 400))
        #expect(BrowserGeometry.framePoint(CGPoint(x: 200, y: 100), view: view, frame: frame) == nil)
        #expect(BrowserGeometry.framePoint(CGPoint(x: 200, y: 400), view: view, frame: frame) == nil)
    }

    @Test func accountsForBarsAtTheSides() throws {
        // A wide view: the picture is 800 tall and 1280 wide at scale 1, with 360 on each side.
        let view = CGSize(width: 2000, height: 800)
        let p = try #require(BrowserGeometry.framePoint(CGPoint(x: 360, y: 0), view: view, frame: frame))
        #expect(p == CGPoint(x: 0, y: 0))
        #expect(BrowserGeometry.framePoint(CGPoint(x: 100, y: 400), view: view, frame: frame) == nil)
    }

    @Test func keepsEdgesInsideTheFrame() throws {
        let view = CGSize(width: 640, height: 400)
        let p = try #require(BrowserGeometry.framePoint(CGPoint(x: 640, y: 400), view: view, frame: frame).map { $0 }
                             ?? BrowserGeometry.framePoint(CGPoint(x: 639.9, y: 399.9), view: view, frame: frame))
        #expect(p.x <= 1279 && p.y <= 799)
    }

    @Test func convertsDragDistance() {
        let d = BrowserGeometry.frameDistance(CGSize(width: 10, height: -50), view: CGSize(width: 640, height: 400), frame: frame)
        #expect(d == CGSize(width: 20, height: -100))
        #expect(BrowserGeometry.frameDistance(CGSize(width: 1, height: 1), view: .zero, frame: frame) == .zero)
    }
}

// MARK: The model

/// A browser connection the test drives by hand.
private final class FakeBrowser: BrowserLive, @unchecked Sendable {
    private let lock = NSLock()
    private var continuation: AsyncThrowingStream<BrowserDown, Error>.Continuation?
    private var sentMessages: [BrowserUp] = []
    private var isClosed = false
    /// When set, the connection fails as soon as it opens.
    var failOnOpen: Error?

    var sent: [BrowserUp] { lock.withLock { sentMessages } }
    var closed: Bool { lock.withLock { isClosed } }

    func messages() -> AsyncThrowingStream<BrowserDown, Error> {
        AsyncThrowingStream { continuation in
            lock.withLock { self.continuation = continuation }
            if let failOnOpen { continuation.finish(throwing: failOnOpen) }
        }
    }
    func send(_ message: BrowserUp) async throws { lock.withLock { sentMessages.append(message) } }
    func close() { lock.withLock { isClosed = true; continuation?.finish() } }

    func push(_ message: BrowserDown) { lock.withLock { continuation }?.yield(message) }
    func end(with error: Error? = nil) { lock.withLock { continuation }?.finish(throwing: error) }
}

/// Collects the connections a model asks for.
@MainActor
private final class Maker {
    var made: [FakeBrowser] = []
    var failWith: Error?
    var failOnOpen: Error?
    func make() throws -> any BrowserLive {
        if let failWith { throw failWith }
        let fake = FakeBrowser()
        fake.failOnOpen = failOnOpen
        made.append(fake)
        return fake
    }
}

@MainActor
private func eventually(_ what: String = "", _ check: () -> Bool) async -> Bool {
    for _ in 0..<300 {
        if check() { return true }
        try? await Task.sleep(for: .milliseconds(10))
    }
    return check()
}

@MainActor
struct BrowserModelTests {
    let fast: (Int) -> Duration = { _ in .milliseconds(5) }

    private func model(_ maker: Maker) -> BrowserModel {
        BrowserModel(retryDelay: fast) { try maker.make() }
    }

    @Test func sendsNothingWhileDisconnected() async {
        let maker = Maker()
        let model = model(maker)
        model.send(.tap(x: 1, y: 2))               // before start
        #expect(model.state == .idle)
        model.start()
        #expect(await eventually { maker.made.count == 1 })
        model.send(.tap(x: 1, y: 2))               // started, nothing heard yet
        #expect(model.state == .idle)
        #expect(maker.made[0].sent.isEmpty)
        model.stop()
    }

    @Test func inputTakesTheBrowserAndGoesOutInOrder() async {
        let maker = Maker()
        let model = model(maker)
        model.start()
        #expect(await eventually { maker.made.count == 1 })
        maker.made[0].push(.state(.needsYou, note: "Enter the code"))
        #expect(await eventually { model.connected })
        #expect(model.needsNote == "Enter the code")
        #expect(model.canHandBack)

        for n in 0..<20 { model.send(.text("\(n)")) }
        model.send(.key(.enter))
        #expect(await eventually { maker.made[0].sent.count == 21 })
        #expect(maker.made[0].sent == (0..<20).map { .text("\($0)") } + [.key(.enter)])
        #expect(model.state == .yours)
        #expect(model.needsNote == nil)
        #expect(model.canHandBack)

        model.send(.handBack)
        #expect(await eventually { maker.made[0].sent.last == .handBack })
        maker.made[0].push(.state(.working, note: nil))
        #expect(await eventually { model.state == .working })
        #expect(!model.canHandBack)
        model.stop()
    }

    @Test func resumesFromNeedsYouWithoutInput() async {
        let maker = Maker()
        let model = model(maker)
        model.start()
        #expect(await eventually { maker.made.count == 1 })
        maker.made[0].push(.state(.needsYou, note: "Check this page"))
        #expect(await eventually { model.canHandBack })
        model.send(.handBack)
        #expect(await eventually { maker.made[0].sent == [.handBack] })
        #expect(model.state == .needsYou)
        maker.made[0].push(.state(.idle, note: nil))
        #expect(await eventually { model.state == .idle })
        #expect(!model.canHandBack)
        model.stop()
    }

    @Test func readsPageFramesAndState() async {
        let maker = Maker()
        let model = model(maker)
        model.start()
        #expect(await eventually { maker.made.count == 1 })
        maker.made[0].push(.page(url: "https://example.com", title: "Example"))
        maker.made[0].push(.state(.working, note: nil))
        #expect(await eventually { model.title == "Example" && model.state == .working })
        #expect(model.url == "https://example.com")
        #expect(model.stateLine == "June is browsing")
        model.stop()
    }

    @Test func reconnectsWhenTheSocketDrops() async {
        let maker = Maker()
        let model = model(maker)
        model.start()
        #expect(await eventually { maker.made.count == 1 })
        maker.made[0].push(.state(.working, note: nil))
        #expect(await eventually { model.connected })
        maker.made[0].end(with: URLError(.networkConnectionLost))
        #expect(await eventually { maker.made.count == 2 })
        #expect(!model.failed)
        // Sending waits for the new connection to say something.
        model.send(.tap(x: 1, y: 1))
        #expect(maker.made[1].sent.isEmpty)
        maker.made[1].push(.state(.idle, note: nil))
        #expect(await eventually { model.connected })
        model.send(.tap(x: 1, y: 1))
        #expect(await eventually { maker.made[1].sent == [.tap(x: 1, y: 1)] })
        #expect(maker.made[0].sent.isEmpty)
        model.stop()
    }

    @Test func givesUpAfterAFewTries() async {
        let maker = Maker()
        maker.failOnOpen = URLError(.cannotConnectToHost)
        let model = model(maker)
        model.start()
        #expect(await eventually { model.failed })
        #expect(maker.made.count == 4)
        #expect(model.failure == "Could not connect.")
        model.retry()
        #expect(!model.failed)
        #expect(await eventually { model.failed })
        #expect(maker.made.count == 8)
    }

    @Test func doesNotRetryWhenRefused() async {
        let maker = Maker()
        maker.failOnOpen = BrowserError.refused
        let model = model(maker)
        model.start()
        #expect(await eventually { model.failed })
        #expect(maker.made.count == 1)
        #expect(model.failure == "Pair this phone in Settings.")
    }

    @Test func doesNotRetryWhenThePhoneIsNotPaired() async {
        let maker = Maker()
        maker.failWith = JuneAPIError.notPaired
        let model = model(maker)
        model.start()
        #expect(await eventually { model.failed })
        #expect(model.failure == "Pair this phone in Settings.")
    }

    @Test func stopClosesTheConnectionAndStaysStopped() async {
        let maker = Maker()
        let model = model(maker)
        model.start()
        #expect(await eventually { maker.made.count == 1 })
        maker.made[0].push(.state(.yours, note: nil))
        #expect(await eventually { model.connected })
        model.stop()
        #expect(maker.made[0].closed)
        #expect(!model.connected)
        model.send(.tap(x: 1, y: 1))
        try? await Task.sleep(for: .milliseconds(100))
        #expect(maker.made.count == 1)              // no reconnect after stop
        #expect(maker.made[0].sent.isEmpty)
        #expect(!model.failed)
    }

    @Test func startingAgainRightAfterStoppingRunsOneConnection() async {
        let maker = Maker()
        let model = model(maker)
        model.start()
        #expect(await eventually { maker.made.count == 1 })
        model.stop()
        model.start()
        #expect(await eventually { maker.made.count == 2 })
        try? await Task.sleep(for: .milliseconds(100))
        #expect(maker.made.count == 2)
        #expect(!maker.made[1].closed)              // the old loop left the new connection alone
        maker.made[1].push(.state(.idle, note: nil))
        #expect(await eventually { model.connected })
        model.stop()
    }
}

// MARK: The connection

private final class BrowserStatusProtocol: URLProtocol, @unchecked Sendable {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let url = request.url,
              url.path.hasSuffix("/v1/browser"),
              request.value(forHTTPHeaderField: "Authorization") == "Bearer sample",
              let pathStatus = url.pathComponents.dropFirst().first,
              let status = Int(pathStatus),
              let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: nil)
        else {
            client?.urlProtocol(self, didFailWithError: URLError(.badURL))
            return
        }
        let body = url.path.contains("/proxy/")
            ? "Access denied"
            : #"{"error":{"code":"unauthorized","message":"Missing or unknown device token"}}"#
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}

struct BrowserHandshakeTests {
    @Test func opensTheLiveSocketWithTheDeviceToken() throws {
        let base = try #require(URL(string: "https://june.example.com/v1"))
        let connection = BrowserConnection(apiBase: base, token: "device-token")
        #expect(connection.request.url?.absoluteString == "wss://june.example.com/v1/browser/live")
        #expect(connection.request.value(forHTTPHeaderField: "Authorization") == "Bearer device-token")
        connection.close()
        let plain = BrowserConnection(apiBase: try #require(URL(string: "http://home.example.com:8787/v1")), token: "t")
        #expect(plain.request.url?.absoluteString == "ws://home.example.com:8787/v1/browser/live")
        plain.close()
    }

    @Test func theAPIHandsOutAConnectionOnlyWhenPaired() throws {
        let paired = try HTTPJuneAPI(serverAddress: "https://june.example.com", token: "t")
        #expect(try paired.browserLive() is BrowserConnection)
        let unpaired = try HTTPJuneAPI(serverAddress: "https://june.example.com", token: nil)
        #expect(throws: JuneAPIError.self) { try unpaired.browserLive() }
    }

    @Test func upgradeFailureIsNotProofOfRevocation() {
        #expect(BrowserConnection.needsAuthorizationCheck(closeCode: .invalid, status: 403, errorCode: nil))
        #expect(BrowserConnection.needsAuthorizationCheck(closeCode: .invalid, status: nil, errorCode: .badServerResponse))
        #expect(BrowserConnection.needsAuthorizationCheck(closeCode: .policyViolation, status: nil, errorCode: nil))
        #expect(!BrowserConnection.needsAuthorizationCheck(closeCode: .goingAway, status: nil, errorCode: .networkConnectionLost))
    }

    @Test(arguments: ["403", "404", "401/proxy", "401"])
    func onlyJuneUnauthorizedConfirmsRevocation(path: String) async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [BrowserStatusProtocol.self]
        let api = try HTTPJuneAPI(serverAddress: "https://june.example.com/\(path)", token: "sample",
                                  session: URLSession(configuration: config))
        #expect(await api.browserUnauthorized() == (path == "401"))
    }
}

// MARK: Opening it

@MainActor
struct BrowserRoutingTests {
    private func store(wide: Bool = false) -> AppStore {
        let app = AppStore()
        app.isWide = wide
        return app
    }

    @Test func aTodayCardLinkOpensIt() {
        let app = store()
        app.perform(Action(id: "a1", label: "Take a look", kind: .link, target: "june://browser"))
        #expect(app.browserRoute)
        #expect(app.detail == .browser)
    }

    @Test func theAppLinkOpensItAndClosesSettings() {
        let app = store()
        app.showSettings = true
        app.open(URL(string: "june://browser")!)
        #expect(app.browserRoute)
        #expect(!app.showSettings)
        #expect(app.pairingLink == nil)
    }

    @Test func settingsOpensItAndTheNewestPickWinsOnTheSpread() {
        let app = store(wide: true)
        app.moneyRoute = true
        app.showSettings = true
        app.openBrowser()
        #expect(app.detail == .browser)
        #expect(!app.moneyRoute)
        #expect(!app.showSettings)
        app.closeDetail()
        #expect(!app.browserRoute)
    }

    @Test func aNewConnectionClosesIt() {
        let app = store()
        let originalAddress = app.serverURL
        defer { app.serverURL = originalAddress }
        app.openBrowser()
        app.serverURL = "https://browser-reset.example"
        app.applyServerAddress()
        #expect(!app.browserRoute)
    }

    @Test func openingFromSettingsAppliesTheEditedServerBeforeRouting() {
        let app = store()
        let originalAddress = app.serverURL
        defer { app.serverURL = originalAddress }
        app.showSettings = true
        app.serverURL = "https://browser-settings.example"
        app.openBrowser()
        #expect(app.activeServer == "https://browser-settings.example")
        #expect(!app.showSettings)
        #expect(app.browserRoute)
    }
}
