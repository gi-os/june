import XCTest

/// Settings changes the app icon for real: the picker asks iOS, iOS shows its message, and the picker shows the
/// new choice. The test puts the first icon back at the end.
///
/// While iOS's message is up, the test talks only to the home screen, which owns the message. The app sits behind
/// it and may not answer: on a slow machine a tap sent through the app waited a minute for the app to settle, and
/// the next question to the app timed out. So the tap goes through the home screen's coordinates, and the app is
/// asked again only after the message is gone.
final class AppIconUITests: XCTestCase {

    override func setUp() {
        continueAfterFailure = false
    }

    private func element(_ app: XCUIApplication, _ identifier: String) -> XCUIElement {
        app.descendants(matching: .any).matching(identifier: identifier).firstMatch
    }

    /// Picks one icon in the picker, closes iOS's "You have changed the icon" message and waits for the picker to
    /// show the choice.
    @MainActor
    private func pick(_ button: XCUIElement, _ name: String) {
        let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        let frame = button.frame
        springboard.coordinate(withNormalizedOffset: .zero)
            .withOffset(CGVector(dx: frame.midX, dy: frame.midY))
            .tap()
        let ok = springboard.alerts.buttons["OK"].firstMatch
        XCTAssertTrue(ok.waitForExistence(timeout: 60), "iOS showed no message after picking \(name)")
        ok.tap()
        let selected = expectation(for: NSPredicate(format: "isSelected == true"), evaluatedWith: button)
        XCTAssertEqual(XCTWaiter().wait(for: [selected], timeout: 30), .completed, "\(name) wasn't selected")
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
        if !clay.isSelected { pick(clay, "Clay") }

        pick(ochre, "Ochre")
        XCTAssertFalse(clay.isSelected, "Clay stayed selected")
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS 'Ochre'")).firstMatch.exists,
                      "Settings doesn't name the new icon")

        pick(clay, "Clay")
        XCTAssertFalse(ochre.isSelected, "Ochre stayed selected")
    }
}
