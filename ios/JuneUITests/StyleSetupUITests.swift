import XCTest

final class StyleSetupUITests: XCTestCase {
    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor
    private func openStyleCheck() -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneSetup", "YES"]
        app.launch()

        let start = app.buttons["Get started"]
        XCTAssertTrue(start.waitForExistence(timeout: 15))
        start.tap()
        app.buttons["Continue"].tap()
        let keepGoing = app.buttons["Keep going in the background"]
        XCTAssertTrue(keepGoing.waitForExistence(timeout: 5))
        let ready = XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: keepGoing)
        XCTAssertEqual(XCTWaiter.wait(for: [ready], timeout: 5), .completed)
        keepGoing.tap()
        app.buttons["Skip all"].tap()

        XCTAssertTrue(app.buttons["Sounds good. See you at two."].waitForExistence(timeout: 5))
        XCTAssertTrue(app.buttons["Thanks for setting it up! Looking forward to seeing you at two."].exists)
        return app
    }

    @MainActor
    func testStyleCheckCanBeAnswered() {
        let app = openStyleCheck()
        app.buttons["Sounds good. See you at two."].tap()
        XCTAssertTrue(app.staticTexts["What June learned about you"].waitForExistence(timeout: 5))
        app.buttons["Back"].tap()
        XCTAssertFalse(app.staticTexts["Which sounds more like you?"].exists)
    }

    @MainActor
    func testStyleCheckCanBeSkipped() {
        let app = openStyleCheck()
        app.buttons["Skip"].tap()
        XCTAssertTrue(app.staticTexts["What June learned about you"].waitForExistence(timeout: 5))
        app.buttons["Back"].tap()
        XCTAssertTrue(app.staticTexts["Which sounds more like you?"].waitForExistence(timeout: 5))
    }
}
