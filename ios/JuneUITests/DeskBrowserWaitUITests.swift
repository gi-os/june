import XCTest

/// A Desk task parked in June's browser says so, until when, and Open goes there. Wide layouts only (iPad, open
/// iPhone Duo), where Desk is a tab, so on a phone this skips.
final class DeskBrowserWaitUITests: XCTestCase {

    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor
    func testAParkedTaskSaysItWaitsAndOpensTheBrowser() throws {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES",
                               "-JuneTab", "desk", "-serverURL", ""]
        app.launch()
        XCTAssertTrue(app.buttons["Days"].firstMatch.waitForExistence(timeout: 15), "No tabs")
        guard app.buttons["Desk"].firstMatch.waitForExistence(timeout: 3) else { throw XCTSkip("Not a wide layout") }

        // The list says it needs you in the browser.
        let row = app.buttons.containing(NSPredicate(format: "label CONTAINS %@", "Book a table for Friday")).firstMatch
        XCTAssertTrue(row.waitForExistence(timeout: 10), "No parked task in Desk")
        XCTAssertTrue(row.label.contains("Needs you in the browser"), "The row doesn't say where it waits: \(row.label)")
        row.tap()

        // The task says where, and until when, and Open goes there.
        let card = app.otherElements["deskBrowserWait"]
        XCTAssertTrue(card.waitForExistence(timeout: 10), "The task doesn't say it waits for you")
        XCTAssertTrue(card.staticTexts.containing(NSPredicate(format: "label CONTAINS %@", "finishes without you")).firstMatch.exists,
                      "No word on when it stops")
        let open = app.buttons["deskOpenBrowser"]
        XCTAssertTrue(open.exists, "No Open")
        open.tap()
        XCTAssertTrue(app.images["browserFrame"].firstMatch.waitForExistence(timeout: 10), "Open didn't open the browser")
    }
}
