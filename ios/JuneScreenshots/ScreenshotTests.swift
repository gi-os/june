import XCTest

/// Saves App Store screenshots of the main screens in sample mode (no server needed).
///
/// This is not part of the normal test run. The JuneScreenshots scheme runs it, and `ios/screenshots.sh`
/// does that on each required device size and collects the pictures into `ios/screenshots/`.
final class ScreenshotTests: XCTestCase {

    @MainActor private var isPad: Bool { UIDevice.current.userInterfaceIdiom == .pad }

    /// Launches the app on one screen, waits for it to settle, and attaches a picture of the whole display.
    @MainActor
    private func shoot(_ name: String, _ arguments: [String], settle: TimeInterval = 3) {
        // iPad shows the two-page spread, which needs the width.
        XCUIDevice.shared.orientation = isPad ? .landscapeLeft : .portrait
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES",
                               "-serverURL", ""] + arguments
        app.launch()
        XCTAssertTrue(app.buttons["Days"].firstMatch.waitForExistence(timeout: 20), "No tabs for \(name)")
        Thread.sleep(forTimeInterval: settle)   // sample data arrives after a short pause, and sheets animate in
        let attachment = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
        app.terminate()
    }

    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor func testToday() { shoot("01-today", ["-JuneTab", "today"]) }
    @MainActor func testDays() { shoot("02-days", ["-JuneTab", "days"]) }
    @MainActor func testChat() { shoot("03-chat", ["-JuneTab", "chat"]) }
    @MainActor func testMap() { shoot("04-map", ["-JuneTab", "map"]) }
    @MainActor func testLearned() { shoot("05-learned", ["-JuneTab", "learned"]) }
    /// June asks before it spends money.
    @MainActor func testProposal() { shoot("06-proposal", ["-JuneTab", "today", "-JuneProposal", "prop_latte"]) }
    /// A page June wrote from what it learned.
    @MainActor func testPage() { shoot("07-page", ["-JuneTab", "today", "-JuneWiki", "pg_gpu_setup"]) }
}
