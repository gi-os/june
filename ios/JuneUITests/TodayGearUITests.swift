import XCTest

/// The Settings button in the Today header can be tapped on every layout, including the wide one where the
/// tab bar floats over the top of the page.
final class TodayGearUITests: XCTestCase {

    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor
    func testSettingsButtonIsHittableAndOpensSettings() {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES",
                               "-JuneTab", "today", "-serverURL", ""]
        app.launch()
        XCTAssertTrue(app.buttons["Days"].firstMatch.waitForExistence(timeout: 15), "No tabs")

        let gear = app.buttons["Settings"].firstMatch
        XCTAssertTrue(gear.waitForExistence(timeout: 10), "No Settings button on Today")
        XCTAssertTrue(gear.isHittable, "The Settings button is covered")
        gear.tap()
        XCTAssertTrue(app.navigationBars["Settings"].waitForExistence(timeout: 10), "Settings didn't open")
    }
}
