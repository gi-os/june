import XCTest

/// A page on the right (wide layouts) starts clear of the tab bar. On the iPad the bar floats across the gutter at the top
/// of the window, and it covered the start of the page's title.
final class RightPageUITests: XCTestCase {

    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor
    private func launch(_ arguments: [String]) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES",
                               "-JuneWide", "YES", "-serverURL", ""] + arguments
        app.launch()
        XCTAssertTrue(app.buttons["Days"].firstMatch.waitForExistence(timeout: 15), "No tabs")
        return app
    }

    /// No tab button overlaps the page's navigation bar, and so none overlaps its title.
    @MainActor
    private func assertClearOfTabs(_ app: XCUIApplication, bar title: String, file: StaticString = #filePath, line: UInt = #line) {
        let bar = app.navigationBars[title]
        XCTAssertTrue(bar.waitForExistence(timeout: 15), "No page titled \(title)", file: file, line: line)
        for name in ["Today", "Days", "Chat", "Map", "Learned", "Desk"] {
            let tab = app.buttons[name].firstMatch
            guard tab.exists, !tab.frame.isEmpty else { continue }
            XCTAssertFalse(tab.frame.intersects(bar.frame), "The \(name) tab \(tab.frame) is over the bar of \(title) \(bar.frame); window \(app.windows.firstMatch.frame); title \(bar.staticTexts[title].firstMatch.frame)", file: file, line: line)
        }
    }

    @MainActor
    func testAProposalStartsBelowTheTabBar() {
        let app = launch(["-JuneTab", "today", "-JuneProposal", "prop_latte"])
        assertClearOfTabs(app, bar: "Needs your OK")
    }
}
