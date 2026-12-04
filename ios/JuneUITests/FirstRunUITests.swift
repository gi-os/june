import XCTest

/// What App Review sees on a fresh install with no server: what June is, the sample data to look at,
/// and where to connect a real server.
final class FirstRunUITests: XCTestCase {

    override func setUp() {
        continueAfterFailure = false
    }

    /// `-JuneWelcomed NO` brings the welcome back, whatever an earlier run saved.
    @MainActor
    private func launchFresh() -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "NO",
                               "-JuneTab", "today", "-serverURL", ""]
        app.launch()
        return app
    }

    private func element(_ app: XCUIApplication, _ identifier: String) -> XCUIElement {
        app.descendants(matching: .any).matching(identifier: identifier).firstMatch
    }

    @MainActor
    func testWelcomeExplainsJuneThenShowsTheSampleData() {
        let app = launchFresh()
        XCTAssertTrue(app.staticTexts["Welcome to June"].waitForExistence(timeout: 15), "No welcome on a fresh install")
        XCTAssertTrue(element(app, "welcomeConnect").exists, "No Connect your June")
        XCTAssertTrue(element(app, "welcomeGuide").exists, "No link to the setup guide")

        element(app, "welcomeLookAround").tap()
        XCTAssertTrue(app.buttons["Days"].firstMatch.waitForExistence(timeout: 10), "No tabs after Look around")
        XCTAssertFalse(app.staticTexts["Welcome to June"].exists, "The welcome stayed up")
        let greeting = app.staticTexts.matching(NSPredicate(format: "label IN %@", ["Still up?", "Good morning.", "Good afternoon.", "Good evening."])).firstMatch
        XCTAssertTrue(greeting.waitForExistence(timeout: 10), "Today shows no sample data")
    }

    @MainActor
    func testConnectOpensSettingsWithTheSetupGuide() {
        let app = launchFresh()
        let connect = element(app, "welcomeConnect")
        XCTAssertTrue(connect.waitForExistence(timeout: 15), "No Connect your June")
        connect.tap()
        XCTAssertTrue(app.navigationBars["Settings"].waitForExistence(timeout: 10), "Settings didn't open")
        XCTAssertTrue(app.staticTexts["Connect your June"].exists, "No Connect your June section")
        XCTAssertTrue(element(app, "setupGuideLink").exists, "No setup guide link in Settings")
    }

    /// After the welcome is gone, Settings still has the guide, for as long as there's no server.
    @MainActor
    func testSettingsKeepsTheGuide() {
        let app = launchFresh()
        element(app, "welcomeLookAround").tap()
        let gear = app.buttons["Settings"].firstMatch
        XCTAssertTrue(gear.waitForExistence(timeout: 10), "No Settings button on Today")
        gear.tap()
        XCTAssertTrue(element(app, "setupGuideLink").waitForExistence(timeout: 10), "No setup guide link in Settings")
    }
}
