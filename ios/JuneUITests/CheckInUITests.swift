import XCTest

/// A check-in's Reply on Today opens Chat on that check-in, even when it's older than the loaded page.
final class CheckInUITests: XCTestCase {

    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor
    func testReplyScrollsChatToAnOlderCheckIn() {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES",
                               "-JuneTab", "today", "-JuneCheckIn", "YES", "-serverURL", ""]
        app.launch()

        let reply = app.buttons["Reply"].firstMatch
        XCTAssertTrue(reply.waitForExistence(timeout: 15), "No check-in on Today")
        reply.tap()

        let checkIn = app.staticTexts["June: The model server is still offline. Want the SSH steps before tonight?"]
        XCTAssertTrue(checkIn.waitForExistence(timeout: 10), "Check-in didn't load")
        let shown = NSPredicate(format: "hittable == true")
        XCTAssertEqual(XCTWaiter.wait(for: [expectation(for: shown, evaluatedWith: checkIn)], timeout: 5), .completed,
                       "Chat didn't scroll to the check-in")
        let latest = app.staticTexts["June: Saved it to your Ideas board."]
        XCTAssertFalse(latest.exists && latest.isHittable, "Chat is still at the newest message")

        let screenshot = XCTAttachment(screenshot: app.screenshot())
        screenshot.name = "Chat on the check-in"
        screenshot.lifetime = .keepAlways
        add(screenshot)
    }
}
