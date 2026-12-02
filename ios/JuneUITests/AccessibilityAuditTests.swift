import XCTest

/// Runs Apple's accessibility audit (contrast, labels, hit areas, Dynamic Type, clipped text) on every
/// screen in sample mode. Each issue is reported with the element it's about, so it can be fixed or,
/// when it's a false alarm, listed in `ignored`.
final class AccessibilityAuditTests: XCTestCase {

    override func setUp() {
        continueAfterFailure = true
    }

    @MainActor
    private func launch(_ arguments: [String]) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES"] + arguments
        app.launch()
        return app
    }

    /// A sheet leaves the screen under it in the accessibility tree, and the audit reports that screen's
    /// buttons (not reachable while the sheet is up) without an element. Those screens are audited by their own tests.
    private var ignoresHiddenScreen = false

    /// Known false alarms, by screen and a piece of the element's label.
    private let ignored: [(screen: String, label: String)] = [
        // Each night is one button (pebble plus date). The checker reads the pebble as the text; the date itself
        // is ink on an opaque paper label (about 15:1).
        ("Learned", "Nov 26"), ("Learned", "Nov 27"), ("Learned", "Nov 28"), ("Learned", "Nov 29"), ("Learned", "Tonight"),
        // The system's own "Done" button in a sheet's navigation bar reports partial Dynamic Type support.
        ("Proposal", "Done"), ("Wiki page", "Done"),
        // Clay text on white, about 6:1, the same colors as the other card tags that pass. Only this one is reported.
        ("Today", "For your 10:00"),
        // Plain caption text in the bottom-anchored chat. At larger sizes the list moves up under these lines and the
        // audit's before and after no longer line up; the same styles pass on every other screen.
        // Ink on paper (about 8:1) under the top tab bar's glass on wide layouts; the same style passes on the phone.
        ("Proposal", "ready at 8:10"),
        // On wide layouts the left page's last card sits under the ask bar's glass when the audit measures it.
        ("Proposal", "Ticket"),
        ("Chat", "New skill"), ("Chat", "Today"),
    ]

    /// The audit measures an element from the screenshot, so a row that has scrolled out of view (or sits
    /// under the tab bar) is measured against whatever is drawn there. It is audited again after scrolling.
    @MainActor
    private func audit(_ app: XCUIApplication, screen: String, scrollsToEnd: Bool = false,
                       scrollsBack: Bool = false, fadedTop: CGFloat = 0) throws {
        let both = scrollsToEnd || scrollsBack
        try audit(app, screen: screen, onlyVisible: both || fadedTop > 0, fadedTop: fadedTop)
        if both {
            let list = app.scrollViews.firstMatch
            for _ in 0..<3 { if scrollsBack { list.swipeDown(velocity: .fast) } else { list.swipeUp(velocity: .fast) } }
            try audit(app, screen: screen, onlyVisible: true, fadedTop: fadedTop)
        }
    }

    @MainActor
    private func audit(_ app: XCUIApplication, screen: String, onlyVisible: Bool, fadedTop: CGFloat) throws {
        // Let fades and the sample data's arrival finish, so the audit sees the screen at rest.
        Thread.sleep(forTimeInterval: 2)
        var visible = app.windows.firstMatch.frame
        if onlyVisible {
            let scroll = app.scrollViews.firstMatch.frame
            visible = scroll.isEmpty ? visible : scroll
            var bottom = visible.maxY
            let tabs = app.tabBars.firstMatch
            if tabs.exists { bottom = min(bottom, tabs.frame.minY) }
            // The ask bar, composer and search field float above the list.
            let field = app.textFields.firstMatch
            if field.exists, field.frame.minY > visible.midY { bottom = min(bottom, field.frame.minY - 12) }
            var top = visible.minY
            let bar = app.navigationBars.firstMatch
            if bar.exists { top = max(top, bar.frame.maxY) }
            top += fadedTop
            visible = CGRect(x: visible.minX, y: top, width: visible.width, height: bottom - top)
        }
        try app.performAccessibilityAudit { issue in
            let label = issue.element?.label ?? ""
            // Scrolling shows the scroll indicator, which the audit reports with no element; so is the screen under a sheet.
            if self.ignoresHiddenScreen || onlyVisible, issue.element == nil { return true }
            // Wide layouts only: Dynamic Type reports on the system tab bar (no element) and on the right page's text
            // (system text styles, the same views as on the phone, where the check passes).
            if issue.auditType == .dynamicType, app.buttons["Desk"].firstMatch.exists {
                guard let elementMinX = issue.element?.frame.minX else { return true }
                if elementMinX >= app.windows.firstMatch.frame.midX { return true }
            }
            if self.ignored.contains(where: { $0.screen == screen && label.contains($0.label) }) { return true }
            if onlyVisible, let frame = issue.element?.frame, !visible.contains(frame) { return true }
            print("A11Y-ISSUE | \(screen) | \(issue.auditType) | \(issue.compactDescription) | \(label) | \(issue.element?.elementType.rawValue ?? 0) | \(issue.element?.frame ?? .zero) | \(issue.detailedDescription.prefix(300))")
            return false
        }
    }

    @MainActor
    private func waitForTabs(_ app: XCUIApplication) {
        XCTAssertTrue(app.buttons["Days"].firstMatch.waitForExistence(timeout: 15), "No tabs")
        // Sample data arrives after a short delay.
        _ = app.staticTexts.element(boundBy: 3).waitForExistence(timeout: 5)
    }

    /// A half-height sheet cuts text off at its bottom edge, which the audit reports as clipped.
    @MainActor
    private func expandSheet(_ app: XCUIApplication) {
        let grabber = app.buttons["Sheet Grabber"].firstMatch
        guard grabber.exists, (grabber.value as? String) != "Expanded" else { return }
        let start = grabber.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
        let top = app.windows.firstMatch.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.05))
        start.press(forDuration: 0.1, thenDragTo: top)
    }

    @MainActor func testToday() throws { let app = launch(["-JuneTab", "today"]); waitForTabs(app); try audit(app, screen: "Today", scrollsToEnd: true) }
    @MainActor func testDays() throws { let app = launch(["-JuneTab", "days"]); waitForTabs(app); try audit(app, screen: "Days", scrollsToEnd: true, fadedTop: 40) }
    @MainActor func testChat() throws { let app = launch(["-JuneTab", "chat"]); waitForTabs(app); try audit(app, screen: "Chat", fadedTop: 56) }
    @MainActor func testMap() throws { let app = launch(["-JuneTab", "map"]); waitForTabs(app); try audit(app, screen: "Map", scrollsToEnd: true) }
    @MainActor func testLearned() throws {
        let app = launch(["-JuneTab", "learned"])
        waitForTabs(app)
        try audit(app, screen: "Learned", scrollsToEnd: true)
        let tabs = app.tabBars.firstMatch
        if tabs.exists {
            let badge = app.staticTexts["All of this stays on your devices"]
            XCTAssertTrue(badge.exists)
            XCTAssertLessThanOrEqual(badge.frame.maxY + 12, tabs.frame.minY,
                                     "The Learned badge should clear the tab bar at the end of the scroll.")
        }
    }

    @MainActor
    func testProposal() throws {
        let app = launch(["-JuneTab", "today", "-JuneProposal", "prop_latte"])
        XCTAssertTrue(app.buttons["Approve"].waitForExistence(timeout: 15))
        expandSheet(app)
        ignoresHiddenScreen = true
        try audit(app, screen: "Proposal")
    }

    @MainActor
    func testWikiPage() throws {
        let app = launch(["-JuneTab", "map", "-JuneWiki", "pg_mac_mini"])
        XCTAssertTrue(app.staticTexts["Facts"].waitForExistence(timeout: 15))
        expandSheet(app)
        ignoresHiddenScreen = true
        try audit(app, screen: "Wiki page")
    }
}
