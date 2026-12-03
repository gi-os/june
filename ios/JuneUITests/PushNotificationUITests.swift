import XCTest

/// Real notifications on a simulator: allows them, then taps banners that `xcrun simctl push` delivers.
/// Run it with `ios/Scripts/push-demo.sh`, which sends the payloads and keeps screenshots. On its own it skips.
final class PushNotificationUITests: XCTestCase {

    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor private var springboard: XCUIApplication { XCUIApplication(bundleIdentifier: "com.apple.springboard") }

    /// The folder the script and this test hand over through (and the screenshots go to).
    private func folder() throws -> String {
        guard let dir = ProcessInfo.processInfo.environment["JUNE_PUSH_DEMO"] else {
            throw XCTSkip("Run by ios/Scripts/push-demo.sh")
        }
        return dir
    }

    @MainActor
    private func shot(_ name: String, in dir: String) {
        try? XCUIScreen.main.screenshot().pngRepresentation.write(to: URL(fileURLWithPath: "\(dir)/\(name).png"))
    }

    /// Tells the script push `n` can go, then waits for the banner with `title` and taps it.
    @MainActor
    private func tapBanner(_ n: Int, titled title: String, in dir: String) {
        FileManager.default.createFile(atPath: "\(dir)/ready-\(n)", contents: Data())
        let banner = springboard.descendants(matching: .any)
            .matching(NSPredicate(format: "label CONTAINS %@", title)).firstMatch
        XCTAssertTrue(banner.waitForExistence(timeout: 90), "No banner for \(title)")
        shot("\(n)-banner", in: dir)
        banner.tap()
    }

    @MainActor
    func testTappingNotificationsOpensTheirScreens() throws {
        let dir = try folder()
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES",
                               "-JuneTab", "today", "-JuneNotifications", "YES"]
        app.launch()

        // Ask for permission the way a person does: the button, then the system's question.
        let allow = app.buttons["allowNotifications"]
        XCTAssertTrue(allow.waitForExistence(timeout: 20), "No Allow Notifications button")
        shot("0-before-allowing", in: dir)
        allow.tap()
        let question = springboard.alerts.firstMatch
        XCTAssertTrue(question.waitForExistence(timeout: 20), "The system didn't ask")
        shot("0-system-question", in: dir)
        question.buttons["Allow"].tap()
        XCTAssertFalse(allow.waitForExistence(timeout: 3), "Allow Notifications is still offered")

        // 1. A proposal with nothing to pay opens where you approve it.
        XCUIDevice.shared.press(.home)
        tapBanner(1, titled: "Send the invoice reply", in: dir)
        XCTAssertTrue(app.buttons["Approve"].waitForExistence(timeout: 20), "The proposal didn't open")
        shot("1-after-tap", in: dir)

        // 2. The evening recap opens What June Did.
        XCUIDevice.shared.press(.home)
        tapBanner(2, titled: "What June did today", in: dir)
        XCTAssertTrue(app.navigationBars["What June Did"].waitForExistence(timeout: 20), "What June Did didn't open")
        shot("2-after-tap", in: dir)

        // 3. A proposal with a cost (a private one) opens the app on it, for Face ID.
        XCUIDevice.shared.press(.home)
        tapBanner(3, titled: "June has something for you", in: dir)
        XCTAssertTrue(app.buttons["Approve"].waitForExistence(timeout: 20), "The costly proposal didn't open")
        shot("3-after-tap", in: dir)
    }
}
