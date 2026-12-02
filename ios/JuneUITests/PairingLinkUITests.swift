import XCTest

/// Opening a june://pair link: the app asks first, names the server, and only pairs on Pair.
final class PairingLinkUITests: XCTestCase {

    override func setUp() {
        continueAfterFailure = false
    }

    private static func appLink(server: String, code: String) -> URL {
        var comps = URLComponents()
        comps.scheme = "june"
        comps.host = "pair"
        comps.queryItems = [URLQueryItem(name: "server", value: server), URLQueryItem(name: "code", value: code)]
        // URLComponents leaves ":" and "/" as they are in a query; encode them like the server does.
        let query = comps.percentEncodedQuery?
            .replacingOccurrences(of: ":", with: "%3A").replacingOccurrences(of: "/", with: "%2F")
        comps.percentEncodedQuery = query
        return comps.url!
    }

    @MainActor
    private func launch() -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES", "-JuneTab", "today",
                               "-serverURL", ""]
        app.launch()
        XCTAssertTrue(app.buttons["Days"].firstMatch.waitForExistence(timeout: 15), "No tabs")
        return app
    }

    @MainActor
    func testALinkAsksBeforePairing() {
        let app = launch()
        app.open(Self.appLink(server: "https://home.example-tailnet.ts.net/june", code: "123456"))

        XCTAssertTrue(app.staticTexts["Pair with this server?"].waitForExistence(timeout: 10), "Settings didn't ask")
        // LabeledContent may read as one element ("Server", value) or two.
        let name = "home.example-tailnet.ts.net/june"
        let named = app.descendants(matching: .any)
            .matching(NSPredicate(format: "label CONTAINS %@ OR value CONTAINS %@", name, name)).firstMatch
        XCTAssertTrue(named.exists, "The server isn't named")
        XCTAssertTrue(app.buttons["pairFromLink"].exists)

        app.buttons["Cancel"].firstMatch.tap()
        XCTAssertFalse(app.staticTexts["Pair with this server?"].exists, "Cancel didn't drop the link")
        let field = app.textFields["Server address"].firstMatch
        if field.exists {
            XCTAssertNotEqual(field.value as? String, "https://home.example-tailnet.ts.net/june",
                              "Cancel shouldn't change the server")
        }
    }

    @MainActor
    func testABrokenLinkSaysSo() {
        let app = launch()
        app.open(URL(string: "june://pair?code=123456")!)
        XCTAssertTrue(app.staticTexts["Could not read this pairing link."].waitForExistence(timeout: 10))
        app.buttons["OK"].firstMatch.tap()
        XCTAssertFalse(app.staticTexts["Could not read this pairing link."].exists)
    }

    /// Pairs for real. Run with a server:
    /// `TEST_RUNNER_JUNE_SERVER=http://127.0.0.1:8787 TEST_RUNNER_JUNE_PAIR_CODE=123456 xcodebuild test …`
    @MainActor
    func testALinkPairsWithAServer() throws {
        let env = ProcessInfo.processInfo.environment
        guard let server = env["JUNE_SERVER"], let code = env["JUNE_PAIR_CODE"] else {
            throw XCTSkip("No server given")
        }
        let app = launch()
        app.open(Self.appLink(server: server, code: code))
        let pair = app.buttons["pairFromLink"]
        XCTAssertTrue(pair.waitForExistence(timeout: 10), "Settings didn't ask")
        pair.tap()
        let paired = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'Paired with'")).firstMatch
        XCTAssertTrue(paired.waitForExistence(timeout: 15), "Didn't pair")
    }

    /// Once paired, a link with a code the server turns down keeps the link up with the reason
    /// instead of saying it paired.
    @MainActor
    func testARejectedCodeDoesNotSayPaired() throws {
        let env = ProcessInfo.processInfo.environment
        guard let server = env["JUNE_SERVER"], let code = env["JUNE_PAIR_CODE"] else {
            throw XCTSkip("No server given")
        }
        let app = launch()
        let pair = app.buttons["pairFromLink"]
        let paired = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'Paired with'")).firstMatch

        app.open(Self.appLink(server: server, code: code))
        XCTAssertTrue(pair.waitForExistence(timeout: 10), "Settings didn't ask")
        pair.tap()
        XCTAssertTrue(paired.waitForExistence(timeout: 15), "Didn't pair")

        app.open(Self.appLink(server: server, code: code + "9"))
        XCTAssertTrue(pair.waitForExistence(timeout: 10), "Settings didn't ask again")
        let hint = app.staticTexts["June will use this server from now on."]
        XCTAssertTrue(hint.exists)
        pair.tap()
        // The hint gives way to the server's reason once the attempt is over.
        let gone = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: hint)
        XCTAssertEqual(XCTWaiter.wait(for: [gone], timeout: 15), .completed, "No reason shown")
        XCTAssertFalse(paired.exists, "Said it paired with a rejected code")
        XCTAssertTrue(pair.exists, "The link should stay up")
    }
}
