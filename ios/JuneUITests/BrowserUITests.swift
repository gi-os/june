import XCTest

/// june://browser opens June's browser; in sample mode it plays a few pages and answers input.
final class BrowserUITests: XCTestCase {

    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor
    func testWatchTakeOverAndHandBack() {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneTab", "today",
                               "-serverURL", ""]
        app.launch()
        XCTAssertTrue(app.buttons["Days"].firstMatch.waitForExistence(timeout: 15), "No tabs")

        app.open(URL(string: "june://browser")!)

        let image = app.images["browserFrame"].firstMatch
        XCTAssertTrue(image.waitForExistence(timeout: 10), "No browser image")
        XCTAssertTrue(image.label.hasPrefix("June's browser"), "Image isn't labeled")

        let state = app.staticTexts["browserState"]
        XCTAssertTrue(state.waitForExistence(timeout: 10), "No state line")
        XCTAssertEqual(state.label, "June needs you: Enter the code")
        XCTAssertTrue(app.buttons["browserHandBack"].exists, "Hand back should show when June needs you")

        image.tap()
        XCTAssertTrue(NSPredicate(format: "label == %@", "You have it")
            .evaluate(with: state) || state.waitForLabel("You have it", timeout: 5), "A tap didn't take the browser")

        app.buttons["browserHandBack"].tap()
        XCTAssertTrue(state.waitForLabel("June is browsing", timeout: 5), "Hand back didn't give it back")
        XCTAssertFalse(app.buttons["browserHandBack"].exists, "Hand back should hide while June works")
    }
}

private extension XCUIElement {
    /// Waits until the element's label equals `text`.
    func waitForLabel(_ text: String, timeout: TimeInterval) -> Bool {
        let predicate = NSPredicate(format: "label == %@", text)
        let wait = XCTNSPredicateExpectation(predicate: predicate, object: self)
        return XCTWaiter().wait(for: [wait], timeout: timeout) == .completed
    }
}
