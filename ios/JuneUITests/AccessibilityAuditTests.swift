import XCTest

/// Runs Apple's accessibility audit (contrast, labels, hit areas, Dynamic Type, clipped text) on every
/// screen in sample mode. Each issue is reported with the element it's about, so it can be fixed or,
/// when it's a false alarm, listed in `ignored`.
///
/// The audit moves the screen it measures: at the end of a list it scrolls the list while it works, and the answers it
/// gives for that run can be wrong (a contrast failure on text that measures 9:1 from its own screenshot). Its contrast
/// check is also slow, seconds per audit and more on a busy Mac, and an audit that times out keeps running inside the
/// simulator and slows the next one down. So these tests:
/// 1. wait until the screen stops moving before each audit, instead of sleeping a fixed time;
/// 2. count only issues about elements that were fully on screen before the audit started;
/// 3. run the audit again on the screen the first run left (up to three times) and report only what every run
///    reports: a real problem comes back every time, a list that moved under the audit does not;
/// 4. do not pile up audits after a timeout: one more try after a pause, then stop.
/// Run them with `ios/Scripts/ui-tests.sh`, which uses a fresh simulator every time.
final class AccessibilityAuditTests: XCTestCase {

    override func setUp() {
        continueAfterFailure = true
    }

    /// A home model with Claude ready as an agent (the sample server's default) says what can go to Claude too.
    @MainActor func testLearnedOnAHomeModelWithClaudeReady() throws {
        let app = launch(["-JuneTab", "learned"])
        waitForTabs(app)
        XCTAssertTrue(app.staticTexts["Stays at home, except what June sends to Claude to answer you."].waitForExistence(timeout: 15))
        XCTAssertFalse(app.staticTexts["Stays on your machines at home."].exists)
    }

    /// On a server that runs on Claude, the line under Learned says what goes to Claude (`-JuneCloudBrain YES`).
    @MainActor func testLearnedOnAClaudeServer() throws {
        let app = launch(["-JuneTab", "learned", "-JuneCloudBrain", "YES"])
        waitForTabs(app)
        XCTAssertTrue(app.staticTexts["Stays at home, except what June sends to Claude to answer you."].waitForExistence(timeout: 15))
        XCTAssertFalse(app.staticTexts["Stays on your machines at home."].exists)
    }

    @MainActor
    private func launch(_ arguments: [String]) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES"] + arguments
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
        ("Proposal", "Done"), ("Wiki page", "Done"), ("Reminders", "Done"), ("Apps list", "Done"), ("Budget app", "Done"), ("What June Did", "Done"), ("Notifications", "Done"), ("More to Connect", "Done"),
        // On wide layouts the Apps list sits on the right page and the audit also reads the Map's header on the left page,
        // which the Map's own audit leaves out (it only audits inside its list).
        ("Apps list", "Everything"),
        // The heading of a group of sources keeps the style it had before (ink2 on paper, about 6:1); the checker
        // reads it against the shadow of the card above.
        ("Sources", "PHONE"),
        // The chat's list is anchored at the bottom. The Dynamic Type check makes the text larger and compares the
        // screen before and after; the list moves up under these two lines and they no longer line up (the same
        // styles pass on every other screen).
        ("Chat", "New skill"), ("Chat", "Today"), ("Chat waiting", "New skill"), ("Chat waiting", "Today"),
        // The line under the first waiting message is small ink (ink3, about 8:1 on paper) at the foot of the same
        // bottom-anchored list, and the audit reports it the way it reports the two lines above (hit area, Dynamic Type, contrast)
        // while the rest of the waiting state (the bubble, its place in line and Take back) passes.
        ("Chat waiting", "June is still answering"),
        // Ink on paper (about 8:1) under the top tab bar's glass on wide layouts; the same style passes on the phone.
        ("Proposal", "ready at 8:10"),
        // The day names at the top of What June Did sit right under the nav bar's glass on iPad; they are ink (about 14:1)
        // on paper, the same style as the headers that pass on the phone.
        ("What June Did", "Today"), ("What June Did", "Yesterday"),
        // The labels of the quiet hours rows are the system's own text (a label next to a picker). On iPad's page sheet the
        // Dynamic Type check reports them; the same rows pass on the phone.
        ("Notifications", "From"), ("Notifications", "To"),
        // On wide layouts the left page's last cards sit under the ask bar's glass when the audit measures it.
        ("Proposal", "Ticket"), ("Proposal", "Morning Light"), ("Proposal", "Now playing"), ("Proposal", "See money"),
        // Today's cards stay in the accessibility tree under the Reminders sheet, and the audit measures them through
        // the sheet's glass. They are audited on Today.
        ("Reminders", "Show me"), ("Reminders", "Promise"), ("Reminders", "You said you'd reply"),
        // On Today, the line under the greeting goes from one line to its parts when the audit makes the text larger. They are the
        // same views in a new place, which the audit cannot follow; the same styles pass on every other screen. (A card's tag and
        // badge used to be listed here too; they are one layout now, and the audit follows them.)
        ("Today", "Monday, Nov 30"),
        // The place card sits at the bottom of the map and grows upward as the text grows. The Dynamic Type check makes the text
        // larger and compares the screen before and after, so its two lines no longer line up (the same text styles pass
        // everywhere else, and the card's own layout is checked at the largest size by a screenshot).
        ("Place card", "Market hall"), ("Place card", "11 items · seen yesterday"),
        // The card over the idea map is the same card, at the same place, with one more line.
        ("Idea card", "Mac mini"), ("Idea card", "Wi-Fi drops overnight"), ("Idea card", "home lab · 3 links"),
        // On an iPad the list of the idea map's pages is a sheet in the middle of the screen. The audit also reads the row just
        // under the sheet's bottom edge, which is not drawn yet, and calls its contrast bad (seen in the element screenshot).
        ("Idea list", "Backup drive"), ("Idea list", "Weekly copy on Sunday"),
    ]

    /// Known false alarms of the Dynamic Type check only (contrast, hit area and clipping stay checked), by screen and a piece of
    /// the element's label. On a phone Learned's line about the changes and "How you write" go from side by side to one under the
    /// other when the audit makes the text larger: the same views in a new place, which the audit reads as text that did not grow.
    /// Both grow with the text (`LearnedUITests` checks the row at the largest size).
    private let ignoredDynamicType: [(screen: String, label: String)] = [
        ("Learned", "Four changes"), ("Learned", "How you write"),
    ]

    /// MapKit's own views on the two map screens, by their whole label: the attribution link ("Legal", too small to hit) and
    /// the count on a cluster of pins (a fixed-size label on the pin's tint, reported for contrast and Dynamic Type).
    private let mapKitsOwn: [(screen: String, label: String)] = [
        ("Places map", "Legal"), ("Places map", "2"), ("Place card", "Legal"), ("Place card", "2"),
    ]

    /// Where a long screen is audited: as it opens, or scrolled to the end of its list.
    private enum Stop { case start, end }

    /// The first list on screen, as the snapshot sees it.
    private func firstList(in node: any XCUIElementSnapshot) -> (any XCUIElementSnapshot)? {
        if node.elementType == .scrollView { return node }
        for child in node.children { if let list = firstList(in: child) { return list } }
        return nil
    }

    /// What the screen looks like right now, as the positions of its texts (the list's, when there is a list).
    /// Two equal readings a moment apart mean nothing is moving.
    @MainActor
    private func look(_ app: XCUIApplication) -> [CGFloat] {
        guard let root = try? app.snapshot() else { return [] }
        var positions: [CGFloat] = []
        func visit(_ node: any XCUIElementSnapshot) {
            if node.elementType == .staticText { positions.append(node.frame.minY) }
            node.children.forEach(visit)
        }
        visit(firstList(in: root) ?? root)
        return positions
    }

    /// Waits until the screen stops moving (fades, the sample data's arrival, a list that is still scrolling).
    @MainActor
    private func settle(_ app: XCUIApplication) {
        var previous = look(app)
        var steady = 0
        let deadline = Date().addingTimeInterval(20)
        while steady < 3, Date() < deadline {
            Thread.sleep(forTimeInterval: 0.4)
            let now = look(app)
            steady = now == previous ? steady + 1 : 0
            previous = now
        }
    }

    /// True when the last text of the first list is fully inside it, so the list is scrolled to its end (or fits).
    @MainActor
    private func listIsAtEnd(_ app: XCUIApplication) -> Bool {
        guard let root = try? app.snapshot(), let list = firstList(in: root) else { return true }
        var last: CGRect?
        func visit(_ node: any XCUIElementSnapshot) {
            if node.elementType == .staticText { last = node.frame }
            node.children.forEach(visit)
        }
        visit(list)
        guard let last else { return true }
        return last.maxY <= list.frame.maxY + 1
    }

    /// Scrolls the list to its end, one swipe at a time. A swipe that does not move the list is not enough to stop:
    /// under load a swipe can be lost or fall short and leave the last lines cut off.
    @MainActor
    private func scrollToEnd(_ app: XCUIApplication, endMarker: XCUIElement? = nil) {
        let list = app.scrollViews.firstMatch
        for _ in 0..<8 {
            if let endMarker {
                let clearance: CGFloat = app.tabBars.firstMatch.exists ? 12 : 0
                let bottom = visibleArea(app, fadedTop: 0).maxY
                if endMarker.exists, endMarker.frame.maxY + clearance <= bottom { return }
            } else if listIsAtEnd(app) {
                return
            }
            list.swipeUp(velocity: .fast)
            settle(app)
        }
    }

    /// Labels of the elements that sit fully inside `area` right now.
    @MainActor
    private func labels(in area: CGRect, of app: XCUIApplication) -> Set<String> {
        guard let root = try? app.snapshot() else { return [] }
        var found = Set<String>()
        func visit(_ node: any XCUIElementSnapshot) {
            if !node.label.isEmpty, area.contains(node.frame) { found.insert(node.label) }
            node.children.forEach(visit)
        }
        visit(root)
        return found
    }

    /// The part of the screen that is audited: the list between the bars, without the strip where older content
    /// fades out (`fadedTop`), or the right page of a wide layout on its own (`rightPage`).
    @MainActor
    private func visibleArea(_ app: XCUIApplication, fadedTop: CGFloat, rightPage: Bool = false) -> CGRect {
        if rightPage {
            let window = app.windows.firstMatch.frame
            var top = window.minY
            let bar = app.navigationBars.firstMatch
            if bar.exists { top = max(top, bar.frame.maxY) }
            return CGRect(x: window.midX, y: top, width: window.width / 2, height: window.maxY - top)
        }
        var visible = app.windows.firstMatch.frame
        // A screen with no list (the map of places) is audited whole: asking for the frame of a scroll view that is not
        // there fails the test.
        let list = app.scrollViews.firstMatch
        let scroll = list.exists ? list.frame : .zero
        visible = scroll.isEmpty ? visible : scroll
        var bottom = visible.maxY
        let tabs = app.tabBars.firstMatch
        // Like the ask bar below, the tab bar's glass reaches a little above its frame.
        if tabs.exists { bottom = min(bottom, tabs.frame.minY - 12) }
        // The ask bar, composer and search field float above the list.
        let field = app.textFields.firstMatch
        if field.exists, field.frame.minY > visible.midY { bottom = min(bottom, field.frame.minY - 12) }
        // So do a proposal's Approve and Deny, pinned over the end of its content.
        let decision = app.otherElements["proposal.decision"]
        if decision.exists, decision.frame.minY > visible.midY { bottom = min(bottom, decision.frame.minY - 12) }
        var top = visible.minY
        let bar = app.navigationBars.firstMatch
        if bar.exists { top = max(top, bar.frame.maxY) }
        top += fadedTop
        return CGRect(x: visible.minX, y: top, width: visible.width, height: bottom - top)
    }

    private struct Found: Hashable {
        let type: UInt64
        let label: String
    }

    /// Audits long screens at each of `stops`, and screens that fit as they open. `rightPage`: on a wide layout only the page
    /// on the right (the screen on the left has its own test); on a phone the whole screen, as before.
    @MainActor
    private func audit(_ app: XCUIApplication, screen: String, stops: [Stop] = [], fadedTop: CGFloat = 0,
                       endMarker: XCUIElement? = nil, rightPage: Bool = false) throws {
        // The tab screens open from their launch arguments, so a retry can start the app again. A sheet is opened by the test.
        let relaunches = !ignoresHiddenScreen
        let rightPage = rightPage && app.buttons["Desk"].firstMatch.exists
        if stops.isEmpty {
            try audit(app, screen: screen, stop: nil, fadedTop: fadedTop, relaunches: relaunches, rightPage: rightPage)
        }
        for stop in stops {
            try audit(app, screen: screen, stop: stop, fadedTop: fadedTop, relaunches: relaunches, endMarker: endMarker,
                      rightPage: rightPage)
        }
    }

    @MainActor
    private func audit(_ app: XCUIApplication, screen: String, stop: Stop?, fadedTop: CGFloat, relaunches: Bool,
                       endMarker: XCUIElement? = nil, rightPage: Bool = false) throws {
        // Only a part of the screen is audited when a list scrolls or fades at an edge; short screens are audited whole.
        let partial = stop != nil || fadedTop > 0 || rightPage
        var agreed: Set<Found>?
        var finished = 0
        var timeouts = 0
        while finished < 3 {
            // The list is put in place once. Every later audit runs on the screen the one before it left, which no longer needs to move.
            if stop == .end, finished == 0 { scrollToEnd(app, endMarker: endMarker) }
            settle(app)
            let area = visibleArea(app, fadedTop: fadedTop, rightPage: rightPage)
            let onScreen = partial ? labels(in: area, of: app) : []
            let window = app.windows.firstMatch.frame.insetBy(dx: -1, dy: -1)
            let before = look(app)
            let started = Date()
            var found = Set<Found>()
            // The third audit reports to XCTest (which keeps the screenshots), and only what the audits before it reported too.
            let reports = finished == 2 ? agreed : nil
            do {
                try app.performAccessibilityAudit { issue in
                    let label = issue.element?.label ?? ""
                    // Scrolling shows the scroll indicator, which the audit reports with no element; so is the screen under a sheet.
                    if self.ignoresHiddenScreen || partial, issue.element == nil { return true }
                    // An element the screen's edge cuts off is measured against the black outside the screen (a row of filters that
                    // scrolls sideways has its last chip cut), so its text can read as too light when it is not.
                    if issue.auditType == .contrast, let frame = issue.element?.frame, !frame.isEmpty, !window.contains(frame) { return true }
                    // Wide layouts only: Dynamic Type reports on the system tab bar (no element) and on the right page's text
                    // (system text styles, the same views as on the phone, where the check passes).
                    if issue.auditType == .dynamicType, app.buttons["Desk"].firstMatch.exists {
                        guard let elementMinX = issue.element?.frame.minX else { return true }
                        if elementMinX >= app.windows.firstMatch.frame.midX { return true }
                    }
                    if self.ignored.contains(where: { $0.screen == screen && label.contains($0.label) }) { return true }
                    if issue.auditType == .dynamicType, self.ignoredDynamicType.contains(where: { $0.screen == screen && label.contains($0.label) }) { return true }
                    if self.mapKitsOwn.contains(where: { $0.screen == screen && $0.label == label }) { return true }
                    if partial, !onScreen.contains(label) { return true }
                    // Two elements can share a label (two Promise cards), so the one reported is judged by where it is.
                    if partial, let frame = issue.element?.frame, !frame.isEmpty, !area.contains(frame) { return true }
                    let key = Found(type: issue.auditType.rawValue, label: label)
                    found.insert(key)
                    // Every run lists what it saw, so an audit that times out later still leaves its findings in the log.
                    print("A11Y-SEEN | \(screen) | audit \(finished + 1) | \(issue.auditType) | \(issue.compactDescription) | \(label) | \(issue.element?.elementType.rawValue ?? 0) | \(issue.element?.frame ?? .zero)")
                    guard let reports, reports.contains(key) else { return true }
                    print("A11Y-ISSUE | \(screen) | \(issue.auditType) | \(issue.compactDescription) | \(label) | \(issue.element?.elementType.rawValue ?? 0) | \(issue.element?.frame ?? .zero) | \(issue.detailedDescription.prefix(300))")
                    return false
                }
            } catch {
                // "Audit failed to complete in time". The audit that timed out keeps running inside the simulator (in
                // testmanagerd, one busy thread for each), and every one that piles up makes the next audits slower and
                // more likely to time out too. So one more try, on a freshly launched app because the same one tends to
                // hang the same way, and then stop.
                timeouts += 1
                var load = [Double](repeating: 0, count: 3)
                getloadavg(&load, 3)
                print("A11Y-NOTE | \(screen) | audit timed out after \(Int(Date().timeIntervalSince(started))) s (load average \(Int(load[0])))")
                if timeouts > 1 {
                    XCTFail("\(screen): \(error.localizedDescription) twice. The audits keep running in this simulator, "
                            + "so run the tests again on a fresh one: ios/Scripts/ui-tests.sh")
                    return
                }
                Thread.sleep(forTimeInterval: 10)
                if relaunches {
                    app.terminate()
                    app.launch()
                    waitForTabs(app)
                    agreed = nil
                    finished = 0
                }
                continue
            }
            finished += 1
            print("A11Y-NOTE | \(screen) | audit \(finished) | \(String(format: "%.1f", Date().timeIntervalSince(started))) s | "
                  + "\(found.count) issues | the audit \(before == look(app) ? "left" : "moved") the list")
            agreed = agreed.map { $0.intersection(found) } ?? found
            // Clean once, or nothing in common between audits: what was reported came from the screen moving.
            if agreed?.isEmpty == true || reports != nil { return }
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

    @MainActor func testToday() throws { let app = launch(["-JuneTab", "today"]); waitForTabs(app); try audit(app, screen: "Today", stops: [.start, .end]) }
    @MainActor func testDays() throws { let app = launch(["-JuneTab", "days"]); waitForTabs(app); try audit(app, screen: "Days", stops: [.start, .end], fadedTop: 40) }
    @MainActor func testChat() throws { let app = launch(["-JuneTab", "chat"]); waitForTabs(app); try audit(app, screen: "Chat", stops: [.end], fadedTop: 56) }
    /// A message sent while June is still answering (`-JuneBusy`): the lighter bubble, its place in line and "Take back".
    @MainActor func testChatWaitingMessage() throws {
        let app = launch(["-JuneTab", "chat", "-JuneBusy", "YES"])
        waitForTabs(app)
        let field = app.descendants(matching: .any).matching(NSPredicate(format: "label == %@", "Message June")).firstMatch
        XCTAssertTrue(field.waitForExistence(timeout: 15), "No message field")
        field.tap()
        field.typeText("Can you check the model server tonight?")
        app.buttons["Send"].firstMatch.tap()
        XCTAssertTrue(app.descendants(matching: .any).matching(identifier: "queuedBubble").firstMatch.waitForExistence(timeout: 15),
                      "The message didn't show as queued")
        XCTAssertTrue(app.buttons["takeBack"].firstMatch.exists || app.buttons["Take back"].firstMatch.exists, "No Take back")
        XCTAssertTrue(app.staticTexts["June is still answering."].exists, "No line that June is answering")
        ignoresHiddenScreen = true        // the message was sent in this run: a relaunch would lose it
        try audit(app, screen: "Chat waiting", stops: [.end], fadedTop: 56)
    }
    /// The idea map, behind the switch (sample mode has places, so the map opens first). It is one canvas with no list to
    /// scroll, so it is audited whole.
    @MainActor func testMap() throws {
        let app = launch(["-JuneTab", "map"])
        waitForTabs(app)
        let board = app.buttons["Board"].firstMatch
        XCTAssertTrue(board.waitForExistence(timeout: 15), "No Board switch")
        board.tap()
        XCTAssertTrue(app.descendants(matching: .any)["idea-map"].waitForExistence(timeout: 15), "No idea map")
        try audit(app, screen: "Map")
    }

    /// The idea map with a page's card over it.
    @MainActor func testMapIdeaCard() throws {
        let app = launch(["-JuneTab", "map", "-JuneIdea", "pg_mac_mini"])
        XCTAssertTrue(app.descendants(matching: .any)["idea-card"].waitForExistence(timeout: 15), "No card")
        try audit(app, screen: "Idea card")
    }

    /// The idea map's pages as a list.
    @MainActor func testMapIdeaList() throws {
        let app = launch(["-JuneTab", "map", "-JuneIdea", "pg_mac_mini"])
        XCTAssertTrue(app.descendants(matching: .any)["idea-card"].waitForExistence(timeout: 15), "No idea map")
        // On an iPad the tabs take the top bar's room and the screen's buttons sit behind More.
        let list = app.buttons["List"].firstMatch
        if !list.waitForExistence(timeout: 3) { app.buttons["More"].firstMatch.tap() }
        XCTAssertTrue(list.waitForExistence(timeout: 10), "No List button")
        list.tap()
        XCTAssertTrue(app.navigationBars["Pages"].waitForExistence(timeout: 10), "No list")
        ignoresHiddenScreen = true
        try audit(app, screen: "Idea list", stops: [.start])
    }

    /// The map of places: the header with its switch, and the map with its pins.
    @MainActor func testMapPlaces() throws {
        let app = launch(["-JuneTab", "map"])
        XCTAssertTrue(app.descendants(matching: .any)["places-map"].waitForExistence(timeout: 15), "No map")
        try audit(app, screen: "Places map")
    }

    /// A tapped place: its card with the count and the way to its page (opened by a launch argument, as a pin tap depends on the zoom).
    @MainActor func testPlaceCard() throws {
        let app = launch(["-JuneTab", "map", "-JunePlace", "plc_market"])
        XCTAssertTrue(app.descendants(matching: .any)["place-card"].waitForExistence(timeout: 15), "No place card")
        try audit(app, screen: "Place card")
    }
    @MainActor func testLearned() throws {
        let app = launch(["-JuneTab", "learned", "-JuneHomeOnly", "YES"])
        waitForTabs(app)
        let badge = app.staticTexts["Stays on your machines at home."]
        XCTAssertTrue(badge.waitForExistence(timeout: 15))
        // At the end of the list the header has scrolled up under the status bar, where the system blurs it and the status bar's
        // icons sit on it: that strip is left out, as on Days.
        try audit(app, screen: "Learned", stops: [.start, .end], fadedTop: 100, endMarker: badge)
        let tabs = app.tabBars.firstMatch
        if tabs.exists {
            scrollToEnd(app, endMarker: badge)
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
        // With its full content (contract 0.10) the card is longer than the screen: audited as it opens and at its end.
        let expires = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'Expires'")).firstMatch
        try audit(app, screen: "Proposal", stops: [.start, .end], endMarker: expires)
    }

    /// What June Did opens as a sheet over Today (`-JuneActivity YES`), one page of items with Undo.
    @MainActor
    func testWhatJuneDid() throws {
        let app = launch(["-JuneTab", "today", "-JuneActivity", "YES"])
        XCTAssertTrue(app.buttons["undo-atv_budget"].waitForExistence(timeout: 15))
        ignoresHiddenScreen = true
        try audit(app, screen: "What June Did")
    }

    /// The notification settings, as a sheet (`-JuneNotifications YES`).
    @MainActor
    func testNotificationSettings() throws {
        let app = launch(["-JuneTab", "today", "-JuneNotifications", "YES"])
        XCTAssertTrue(app.switches["notificationsOn"].waitForExistence(timeout: 15))
        expandSheet(app)
        ignoresHiddenScreen = true
        try audit(app, screen: "Notifications")
    }

    /// The apps list, opened from Map's Apps entry.
    @MainActor
    func testAppsList() throws {
        let app = launch(["-JuneTab", "map", "-JuneApp", "list"])
        XCTAssertTrue(app.descendants(matching: .any)["app-app_budget"].waitForExistence(timeout: 15))
        expandSheet(app)
        ignoresHiddenScreen = true
        try audit(app, screen: "Apps list")
    }

    /// The sample Budget app: stats, progress, a chart, a form, lists, a table and buttons.
    @MainActor
    func testBudgetApp() throws {
        let app = launch(["-JuneTab", "map", "-JuneApp", "app_budget"])
        let last = app.buttons["Clear expenses"].firstMatch
        XCTAssertTrue(app.descendants(matching: .any)["stat-Spent"].waitForExistence(timeout: 15))
        expandSheet(app)
        ignoresHiddenScreen = true
        // The strip under the navigation bar's glass is left out, as on Days: text there is measured against the blur.
        try audit(app, screen: "Budget app", stops: [.start, .end], fadedTop: 100, endMarker: last)
    }

    @MainActor
    func testReminders() throws {
        let app = launch(["-JuneTab", "today", "-JuneReminders", "YES"])
        XCTAssertTrue(app.buttons["Mark Pay the water bill done"].waitForExistence(timeout: 15))
        expandSheet(app)
        ignoresHiddenScreen = true
        // On a wide layout the left page is Today, audited by testToday; its cards under the ask bar's glass are not Reminders'.
        try audit(app, screen: "Reminders", rightPage: true)
    }

    @MainActor
    func testWikiPage() throws {
        let app = launch(["-JuneTab", "map", "-JuneWiki", "pg_mac_mini"])
        XCTAssertTrue(app.staticTexts["Facts"].waitForExistence(timeout: 15))
        expandSheet(app)
        ignoresHiddenScreen = true
        try audit(app, screen: "Wiki page")
    }

    /// Settings > Sources: the suggestions, the connected sources and the More to Connect row. Settings is a long list
    /// that builds its rows as they scroll in, so the sheet is pulled up and scrolled until Sources is on screen.
    @MainActor
    private func openSources(_ app: XCUIApplication) {
        let gear = app.buttons["Settings"].firstMatch
        XCTAssertTrue(gear.waitForExistence(timeout: 15), "No Settings button on Today")
        gear.tap()
        let sources = app.buttons["Sources"].firstMatch
        XCTAssertTrue(app.navigationBars["Settings"].waitForExistence(timeout: 15), "Settings did not open")
        expandSheet(app)
        var swipes = 0
        while !sources.isHittable && swipes < 10 { app.swipeUp(); swipes += 1 }
        XCTAssertTrue(sources.waitForExistence(timeout: 5), "No Sources in Settings")
        sources.tap()
        XCTAssertTrue(app.staticTexts["SUGGESTED"].waitForExistence(timeout: 10))
    }

    /// On a wide layout the audit reads the ink2 headings and rows in the page sheet as low contrast, though they
    /// measure above 4.5:1 in screenshots (#437). These two screens are audited on the phone until that is settled.
    @MainActor
    private func skipOnWideLayouts(_ app: XCUIApplication) throws {
        waitForTabs(app)
        if app.buttons["Desk"].firstMatch.exists { throw XCTSkip("Contrast on wide layouts is tracked in #437") }
    }

    @MainActor
    func testSources() throws {
        let app = launch(["-JuneTab", "today"])
        try skipOnWideLayouts(app)
        openSources(app)
        ignoresHiddenScreen = true
        try audit(app, screen: "Sources")
    }

    @MainActor
    func testMoreToConnect() throws {
        let app = launch(["-JuneTab", "today"])
        try skipOnWideLayouts(app)
        openSources(app)
        let more = app.buttons["moreToConnect"].firstMatch
        if !more.isHittable { app.swipeUp() }
        XCTAssertTrue(more.waitForExistence(timeout: 5))
        more.tap()
        XCTAssertTrue(app.staticTexts["Read channels and draft replies"].waitForExistence(timeout: 10))
        ignoresHiddenScreen = true
        try audit(app, screen: "More to Connect")
    }
}
