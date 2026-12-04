import XCTest

/// Desk's New task button can be tapped on the wide layout (the iPad), where the tab bar floats over the top of the
/// left page, and it opens the New task sheet (not Chat, which lies under the bar).
final class DeskNewTaskUITests: XCTestCase {

    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor
    func testNewTaskButtonIsHittableAndOpensTheSheet() {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES",
                               "-JuneTab", "desk", "-JuneWide", "YES", "-serverURL", ""]
        app.launch()
        XCTAssertTrue(app.buttons["Days"].firstMatch.waitForExistence(timeout: 15), "No tabs")

        let plus = app.buttons["New task"].firstMatch
        XCTAssertTrue(plus.waitForExistence(timeout: 10), "No New task button on Desk")
        XCTAssertTrue(plus.isHittable, "The New task button is covered")
        let tabs = app.buttons["Chat"].firstMatch
        if tabs.exists { XCTAssertFalse(tabs.frame.intersects(plus.frame), "The New task button is under the tab bar") }
        plus.tap()
        XCTAssertTrue(app.navigationBars["New task"].waitForExistence(timeout: 10), "The New task sheet didn't open")
    }
}
