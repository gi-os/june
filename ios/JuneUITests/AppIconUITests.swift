import XCTest

/// Settings changes the app icon for real: the picker asks iOS, iOS shows its message, and the picker shows the
/// new choice. The test puts the first icon back at the end.
final class AppIconUITests: XCTestCase {

    override func setUp() {
        continueAfterFailure = false
    }

    private func element(_ app: XCUIApplication, _ identifier: String) -> XCUIElement {
        app.descendants(matching: .any).matching(identifier: identifier).firstMatch
    }

    /// iOS says "You have changed the icon" after every change. On iOS 27 the message belongs to the home screen,
    /// not to the app; both are checked, in case that differs between versions.
    @MainActor
    private func dismissIconMessage(_ app: XCUIApplication) {
        let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        let deadline = Date().addingTimeInterval(30)
        while Date() < deadline {
            for owner in [app, springboard] {
                let ok = owner.alerts.buttons["OK"].firstMatch
                if ok.exists { ok.tap(); return }
            }
            usleep(300_000)
        }
        XCTFail("iOS showed no message after the icon change")
    }

    @MainActor
    private func waitUntilSelected(_ element: XCUIElement, _ message: String) {
        let selected = expectation(for: NSPredicate(format: "isSelected == true"), evaluatedWith: element)
        XCTAssertEqual(XCTWaiter().wait(for: [selected], timeout: 10), .completed, message)
    }

    @MainActor
    func testSettingsChangesTheIconAndBack() {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES",
                               "-JuneTab", "today"]
        app.launch()
        let gear = app.buttons["Settings"].firstMatch
        XCTAssertTrue(gear.waitForExistence(timeout: 15), "No Settings button on Today")
        gear.tap()
        XCTAssertTrue(app.navigationBars["Settings"].waitForExistence(timeout: 10), "Settings didn't open")

        // The section is near the end of the list.
        let ochre = element(app, "appIcon-ochre")
        var swipes = 0
        while !(ochre.exists && ochre.isHittable) && swipes < 12 {
            app.swipeUp()
            swipes += 1
        }
        XCTAssertTrue(ochre.exists && ochre.isHittable, "No app icons in Settings")

        let clay = element(app, "appIcon-clay")
        for color in ["clay", "ochre", "sage", "mist", "lilac"] {
            XCTAssertTrue(element(app, "appIcon-\(color)").exists, "No \(color) icon")
        }
        // An earlier run that stopped halfway may have left another icon on.
        if !clay.isSelected {
            clay.tap()
            dismissIconMessage(app)
            waitUntilSelected(clay, "Clay wasn't selected")
        }

        ochre.tap()
        dismissIconMessage(app)
        waitUntilSelected(ochre, "Ochre wasn't selected after picking it")
        XCTAssertFalse(clay.isSelected, "Clay stayed selected")
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS 'Ochre'")).firstMatch.exists,
                      "Settings doesn't name the new icon")

        clay.tap()
        dismissIconMessage(app)
        waitUntilSelected(clay, "Clay wasn't selected after going back")
    }
}
