import XCTest

/// On Today, a card's tag and its "Needs your OK" badge grow with the text size, and at the largest size they stay inside
/// the card without covering each other (issue 738). The sample card "Fig & Olive has a table for two on Friday" has both.
final class TodayCardTagUITests: XCTestCase {

    override func setUp() {
        continueAfterFailure = false
    }

    private func launch(size: String?) -> XCUIApplication {
        let app = XCUIApplication()
        var arguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES",
                         "-JuneTab", "today", "-serverURL", ""]
        if let size { arguments += ["-UIPreferredContentSizeCategoryName", size] }
        app.launchArguments = arguments
        app.launch()
        XCTAssertTrue(app.buttons["Days"].firstMatch.waitForExistence(timeout: 15), "No tabs")
        return app
    }

    /// Scrolls Today's list in small steps until the element is in the middle part of the screen.
    @MainActor
    private func reveal(_ element: XCUIElement, in app: XCUIApplication) {
        let window = app.windows.firstMatch
        XCTAssertTrue(element.waitForExistence(timeout: 15), "No \(element.label)")
        for _ in 0..<30 {
            let frame = element.frame
            if frame.minY > 120, frame.maxY < window.frame.height - 160 { return }
            // Drag where the element is, so on a wide layout it is the page with the card that scrolls.
            let x = min(max(frame.midX / window.frame.width, 0.1), 0.9)
            let from = window.coordinate(withNormalizedOffset: CGVector(dx: x, dy: frame.minY > 120 ? 0.7 : 0.35))
            let to = window.coordinate(withNormalizedOffset: CGVector(dx: x, dy: frame.minY > 120 ? 0.45 : 0.6))
            from.press(forDuration: 0.05, thenDragTo: to)
        }
        XCTFail("Could not bring \(element.label) on screen")
    }

    @MainActor
    func testTagAndBadgeGrowWithTheTextAndStayInsideTheCard() {
        let normal = launch(size: nil)
        let normalTag = normal.staticTexts["Dinner"].firstMatch
        let normalBadge = normal.staticTexts["Needs your OK"].firstMatch
        reveal(normalTag, in: normal)
        XCTAssertTrue(normalBadge.exists, "No badge at the normal size")
        let tagHeight = normalTag.frame.height
        let badgeHeight = normalBadge.frame.height
        normal.terminate()

        let large = launch(size: "UICTContentSizeCategoryAccessibilityXXXL")
        let tag = large.staticTexts["Dinner"].firstMatch
        let badge = large.staticTexts["Needs your OK"].firstMatch
        reveal(tag, in: large)
        XCTAssertTrue(badge.exists, "No badge at the largest size")

        XCTAssertGreaterThan(tag.frame.height, tagHeight * 1.5, "The tag did not grow: \(tagHeight) pt to \(tag.frame.height) pt")
        XCTAssertGreaterThan(badge.frame.height, badgeHeight * 1.5, "The badge did not grow: \(badgeHeight) pt to \(badge.frame.height) pt")

        let width = large.windows.firstMatch.frame.width
        XCTAssertGreaterThanOrEqual(tag.frame.minX, 0, "The tag is cut at the left")
        XCTAssertLessThanOrEqual(tag.frame.maxX, width, "The tag is wider than the screen")
        XCTAssertGreaterThanOrEqual(badge.frame.minX, 0, "The badge is cut at the left")
        XCTAssertLessThanOrEqual(badge.frame.maxX, width, "The badge is wider than the screen")
        let apart = badge.frame.minX >= tag.frame.maxX || badge.frame.minY >= tag.frame.maxY || tag.frame.minX >= badge.frame.maxX
        XCTAssertTrue(apart, "The badge \(badge.frame) covers the tag \(tag.frame)")
    }
}
