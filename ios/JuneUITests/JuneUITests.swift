import XCTest

/// Taps through the app in sample mode (no server needed), so CI and the simulator can check
/// the parts no build can: that every tab opens and that a proposal can be approved and denied.
final class JuneUITests: XCTestCase {

    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor
    private func launch(_ arguments: [String]) -> XCUIApplication {
        let app = XCUIApplication()
        // Debug builds only: skip the system passcode prompt, which a UI test can't answer.
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES"] + arguments
        app.launch()
        return app
    }

    @MainActor
    private func noErrors(_ app: XCUIApplication, file: StaticString = #filePath, line: UInt = #line) {
        let error = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'Could not'")).firstMatch
        XCTAssertFalse(error.exists, "Error on screen: \(error.label)", file: file, line: line)
    }

    /// A tab's button: in the bottom tab bar on iPhone, in the top bar on iPad.
    @MainActor
    private func tab(_ app: XCUIApplication, _ name: String) -> XCUIElement {
        let inTabBar = app.tabBars.buttons[name]
        return inTabBar.exists ? inTabBar : app.buttons[name].firstMatch
    }

    @MainActor
    func testEveryTabOpens() {
        let app = launch(["-JuneTab", "today"])
        XCTAssertTrue(app.buttons["Days"].firstMatch.waitForExistence(timeout: 15), "No tabs")
        for name in ["Days", "Chat", "Map", "Learned", "Today"] {
            let button = tab(app, name)
            XCTAssertTrue(button.waitForExistence(timeout: 5), "No \(name) tab")
            button.tap()
            XCTAssertTrue(tab(app, name).isSelected, "\(name) didn't open")
            noErrors(app)
        }
    }

    @MainActor
    func testWorkMeetingOpensFromTodayAndDays() {
        let app = launch(["-JuneTab", "today"])
        XCTAssertTrue(app.staticTexts["You owe Robin the quote by Friday."].waitForExistence(timeout: 15))
        let open = app.buttons["Open meeting"].firstMatch
        XCTAssertTrue(open.waitForExistence(timeout: 15))
        open.tap()
        XCTAssertTrue(app.staticTexts["What you owe"].waitForExistence(timeout: 10))
        XCTAssertTrue(app.staticTexts.containing(NSPredicate(format: "label CONTAINS %@", "To Robin")).firstMatch.exists)
        XCTAssertTrue(app.staticTexts["Decisions"].exists)
        XCTAssertFalse(app.buttons["Record"].exists)
        XCTAssertFalse(app.buttons["Record again"].exists)
        // The sheet's own Done (Today's reminder cards have one too).
        app.navigationBars.buttons["Done"].tap()

        tab(app, "Days").tap()
        let workMeeting = app.buttons.matching(NSPredicate(format: "label CONTAINS %@ AND label CONTAINS %@ AND label CONTAINS %@",
                                                            "Project check-in", "Notes", "Work")).firstMatch
        XCTAssertTrue(workMeeting.waitForExistence(timeout: 10))
        workMeeting.tap()
        XCTAssertTrue(app.staticTexts["What you owe"].waitForExistence(timeout: 10))
        XCTAssertTrue(app.staticTexts["Prep"].exists)
    }

    @MainActor
    func testWorkCloudRequiresConfirmation() {
        let app = launch(["-JuneSetup", "YES"])
        let start = app.buttons["Get started"]
        XCTAssertTrue(start.waitForExistence(timeout: 10))
        start.tap()
        let picker = app.descendants(matching: .any)["workCloud"].firstMatch
        XCTAssertTrue(picker.waitForExistence(timeout: 10))
        let title = app.staticTexts["Send work meetings to Claude?"]

        func choose(_ option: String) {
            picker.tap()
            let button = app.buttons[option]
            XCTAssertTrue(button.waitForExistence(timeout: 5))
            button.tap()
        }

        func expectSelection(_ option: String) {
            let selected = XCTNSPredicateExpectation(predicate: NSPredicate(format: "value == %@", option), object: picker)
            XCTAssertEqual(XCTWaiter.wait(for: [selected], timeout: 5), .completed)
        }

        expectSelection("Never")
        choose("Just do it")
        XCTAssertTrue(title.waitForExistence(timeout: 5))
        app.buttons["Cancel"].tap()
        expectSelection("Never")

        choose("Just do it")
        XCTAssertTrue(title.waitForExistence(timeout: 5))
        app.buttons["Allow"].tap()
        expectSelection("Just do it")

        choose("Ask me")
        expectSelection("Ask me")
        XCTAssertFalse(title.exists)
        choose("Never")
        expectSelection("Never")
        XCTAssertFalse(title.exists)
    }

    /// Wide layouts only (iPad, open iPhone Duo): the detail opens on the right page, Done empties
    /// that page, and Desk is a tab.
    @MainActor
    func testWideOpensTheDetailOnTheRight() throws {
        let app = launch(["-JuneTab", "today", "-JuneProposal", "prop_latte"])
        XCTAssertTrue(app.buttons["Days"].firstMatch.waitForExistence(timeout: 15), "No tabs")
        guard tab(app, "Desk").waitForExistence(timeout: 3) else { throw XCTSkip("Not a wide layout") }

        XCTAssertTrue(app.buttons["Approve"].waitForExistence(timeout: 10), "The proposal didn't open on the right")
        let greeting = app.staticTexts.matching(NSPredicate(format: "label IN %@", ["Still up?", "Good morning.", "Good afternoon.", "Good evening."])).firstMatch
        XCTAssertTrue(greeting.exists, "Today should stay on the left")
        app.navigationBars.buttons["Done"].firstMatch.tap()
        XCTAssertTrue(app.staticTexts["Tap anything on the left and it opens here."].waitForExistence(timeout: 5),
                      "Done didn't empty the right page")

        tab(app, "Desk").tap()
        XCTAssertTrue(tab(app, "Desk").isSelected, "Desk didn't open")
        noErrors(app)
    }

    @MainActor
    func testApproveAProposalWithACost() {
        let app = launch(["-JuneTab", "today", "-JuneProposal", "prop_latte"])
        let approve = app.buttons["Approve"]
        XCTAssertTrue(approve.waitForExistence(timeout: 15), "The proposal didn't open")
        approve.tap()

        // A proposal with a cost asks once more, showing the amount.
        let confirm = app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Confirm'")).firstMatch
        XCTAssertTrue(confirm.waitForExistence(timeout: 5), "No confirm step for a cost")
        confirm.tap()

        // Once the decision is sent, the confirm step goes away and no error shows.
        let gone = NSPredicate(format: "exists == false")
        expectation(for: gone, evaluatedWith: confirm)
        waitForExpectations(timeout: 15)
        XCTAssertFalse(app.buttons["Approve"].exists, "Still waiting for a decision")
        XCTAssertFalse(app.staticTexts["Could not send that."].exists)
        XCTAssertFalse(app.staticTexts["Could not confirm it's you."].exists)
    }

    /// Against a real server, only when one is given: `TEST_RUNNER_JUNE_SERVER=http://127.0.0.1:8787`
    /// and `TEST_RUNNER_JUNE_PAIR_CODE=123456` in front of `xcodebuild test` (Debug builds pair at launch).
    /// Approves `prop_latte` with its revision and waits for the outcome to come back over the stream.
    @MainActor
    func testApproveAgainstAServer() throws {
        let env = ProcessInfo.processInfo.environment
        guard let server = env["JUNE_SERVER"], let code = env["JUNE_PAIR_CODE"] else {
            throw XCTSkip("No server given")
        }
        let app = XCUIApplication()
        app.launchArguments = ["-JuneServer", server, "-JunePairCode", code, "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES",
                               "-JuneTab", "today", "-JuneProposal", "prop_latte"]
        app.launch()

        let approve = app.buttons["Approve"]
        XCTAssertTrue(approve.waitForExistence(timeout: 20), "The proposal didn't open (is prop_latte still waiting?)")
        approve.tap()
        let confirm = app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Confirm'")).firstMatch
        XCTAssertTrue(confirm.waitForExistence(timeout: 10), "No confirm step for a cost")
        confirm.tap()

        // The server records the decision at once; the outcome arrives later as a stream event.
        let gone = NSPredicate(format: "exists == false")
        expectation(for: gone, evaluatedWith: confirm)
        waitForExpectations(timeout: 15)
        XCTAssertFalse(app.buttons["Approve"].exists, "Still waiting for a decision")
        XCTAssertFalse(app.staticTexts["This changed. Check it again."].exists, "The server saw a different revision")
        let working = app.staticTexts["Working on it"]
        let finished = NSPredicate(format: "exists == false")
        expectation(for: finished, evaluatedWith: working)
        waitForExpectations(timeout: 30)
        noErrors(app)
    }

    @MainActor
    func testAddAFactToAWikiPage() {
        let app = launch(["-JuneTab", "map", "-JuneWiki", "pg_mac_mini"])
        // A vertical TextField can show up as a text field or a text view.
        let types = [XCUIElement.ElementType.textField.rawValue, XCUIElement.ElementType.textView.rawValue]
        let field = app.descendants(matching: .any).matching(NSPredicate(
            format: "elementType IN %@ AND (placeholderValue == %@ OR label == %@)", types, "Add a fact", "Add a fact")).firstMatch
        XCTAssertTrue(app.staticTexts["Facts"].waitForExistence(timeout: 15), "The page didn't open")
        // The row to add a fact is at the end of the list, which only builds rows as they scroll in.
        var swipes = 0
        while !field.exists && swipes < 6 { app.swipeUp(); swipes += 1 }
        XCTAssertTrue(field.exists, "No place to add a fact")
        field.tap()
        let fact = "Moved to the top shelf."
        field.typeText(fact)
        app.buttons["Add"].tap()
        // Until the save returns, the field still holds the fact, and a vertical field can show it as static text.
        let cleared = expectation(for: NSPredicate(format: "NOT (value CONTAINS %@)", fact), evaluatedWith: field)
        wait(for: [cleared], timeout: 10)
        // The new fact goes to the top of the list, which may have scrolled out of view with its rows unbuilt.
        let added = app.staticTexts[fact]
        swipes = 0
        while !added.waitForExistence(timeout: 2) && swipes < 6 { app.swipeDown(); swipes += 1 }
        XCTAssertTrue(added.waitForExistence(timeout: 10), "The new fact didn't show")
        noErrors(app)
    }

    /// Asks for a latte in Chat and opens the card June raises.
    @MainActor
    private func askForALatte(_ app: XCUIApplication) {
        let field = app.descendants(matching: .any).matching(NSPredicate(format: "label == %@", "Message June")).firstMatch
        XCTAssertTrue(field.waitForExistence(timeout: 15), "No message field")
        field.tap()
        field.typeText("Get me a latte")
        app.buttons["Send"].firstMatch.tap()
        let card = app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Order a latte'")).firstMatch
        XCTAssertTrue(card.waitForExistence(timeout: 15), "No card in the reply")
        card.tap()
    }

    /// After a card from Chat is approved, June says how it went in Chat by herself, with no relaunch.
    @MainActor
    func testAfterYouApproveACardInChatJuneSaysHowItWent() {
        let app = launch(["-JuneTab", "chat"])
        askForALatte(app)
        let approve = app.buttons["Approve"]
        XCTAssertTrue(approve.waitForExistence(timeout: 10), "The card didn't open")
        approve.tap()
        let confirm = app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Confirm'")).firstMatch
        XCTAssertTrue(confirm.waitForExistence(timeout: 5), "No confirm step for a cost")
        confirm.tap()
        app.buttons["Done"].firstMatch.tap()
        XCTAssertTrue(app.staticTexts["June: Done. Order 1234 placed."].waitForExistence(timeout: 30), "June's follow-up didn't show")
        noErrors(app)
    }

    /// After a card from Chat is turned down, June says so in one line.
    @MainActor
    func testAfterYouSayNoToACardInChatJuneSaysSoInALine() {
        let app = launch(["-JuneTab", "chat"])
        askForALatte(app)
        let deny = app.buttons["Deny"]
        XCTAssertTrue(deny.waitForExistence(timeout: 10), "The card didn't open")
        deny.tap()
        XCTAssertTrue(app.staticTexts["Denied"].waitForExistence(timeout: 10), "Denying didn't stick")
        app.buttons["Done"].firstMatch.tap()
        XCTAssertTrue(app.staticTexts["June: OK, I won't."].waitForExistence(timeout: 20), "June's one line didn't show")
        noErrors(app)
    }

    @MainActor
    func testDenyAProposal() {
        let app = launch(["-JuneTab", "today", "-JuneProposal", "prop_table"])
        let deny = app.buttons["Deny"]
        XCTAssertTrue(deny.waitForExistence(timeout: 15), "The proposal didn't open")
        deny.tap()
        XCTAssertTrue(app.staticTexts["Denied"].waitForExistence(timeout: 10), "Denying didn't stick")
        noErrors(app)
    }
}
