import XCTest

/// The first things a person does, taken one after another in sample mode (no server needed): from the welcome to a
/// first message, a message taken back, and the map with a place tapped. Each test is one path through several screens,
/// and fails if a step on the way gives an error or shows nothing. Approving a card is covered by `JuneUITests`
/// (`testAfterYouApproveACardInChatJuneSaysHowItWent`, `testApproveAProposalWithACost`, `testDenyAProposal`) and the
/// browser by `BrowserUITests`.
///
/// A test that holds an `XCTExpectFailure` block is for a known defect: it passes while the defect is there, and fails
/// ("Failed to fail") once a fix makes the step pass. The fix's own pull request deletes that block and nothing else.
final class JourneysUITests: XCTestCase {

    override func setUp() {
        continueAfterFailure = false
    }

    /// `welcomed: false` brings the welcome back, whatever an earlier run saved.
    @MainActor
    private func launch(_ arguments: [String], welcomed: Bool = true) -> XCUIApplication {
        let app = XCUIApplication()
        // Debug builds only: skip the system passcode prompt, which a UI test can't answer.
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", welcomed ? "YES" : "NO"] + arguments
        app.launch()
        return app
    }

    private func element(_ app: XCUIApplication, _ identifier: String) -> XCUIElement {
        app.descendants(matching: .any).matching(identifier: identifier).firstMatch
    }

    private func labeled(_ app: XCUIApplication, _ label: String) -> XCUIElement {
        app.descendants(matching: .any).matching(NSPredicate(format: "label == %@", label)).firstMatch
    }

    @MainActor
    private func noErrors(_ app: XCUIApplication, file: StaticString = #filePath, line: UInt = #line) {
        // (not a card's note, "Could not check this": the sample Today has an unchecked card on purpose)
        let error = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'Could not' AND identifier != 'streamNote'")).firstMatch
        XCTAssertFalse(error.exists, "Error on screen: \(error.label)", file: file, line: line)
    }

    /// A tab's button: in the bottom tab bar on iPhone, in the top bar on iPad.
    @MainActor
    private func tab(_ app: XCUIApplication, _ name: String) -> XCUIElement {
        let inTabBar = app.tabBars.buttons[name]
        return inTabBar.exists ? inTabBar : app.buttons[name].firstMatch
    }

    /// Types into the message field and sends.
    @MainActor
    private func say(_ app: XCUIApplication, _ words: String) {
        let field = labeled(app, "Message June")
        XCTAssertTrue(field.waitForExistence(timeout: 15), "No message field")
        field.tap()
        field.typeText(words)
        app.buttons["Send"].firstMatch.tap()
    }

    /// Waits for something to go away (a query that finds nothing is a pass, not an error).
    @MainActor
    private func waitUntilGone(_ element: XCUIElement, timeout: TimeInterval = 10, _ message: String) {
        let gone = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: element)
        XCTAssertEqual(XCTWaiter().wait(for: [gone], timeout: timeout), .completed, message)
    }

    /// Taps the pin of Market hall on the map, the way a person opens a place, and waits for its card. The card's
    /// buttons are found by their words: its own id, `place-card`, is covered by the map's (issue 603).
    @MainActor
    private func openMarketHallCard(_ app: XCUIApplication, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertTrue(app.staticTexts["5 places"].waitForExistence(timeout: 15), "The header doesn't say how many places there are",
                      file: file, line: line)
        let pin = app.otherElements.matching(NSPredicate(format: "label BEGINSWITH 'Market hall, 11 items'")).firstMatch
        XCTAssertTrue(pin.waitForExistence(timeout: 15), "No pin for Market hall on the map", file: file, line: line)
        pin.tap()
        XCTAssertTrue(app.buttons["Open page Market hall"].waitForExistence(timeout: 15), "The card didn't open after a tap on the pin",
                      file: file, line: line)
    }

    /// A new install with no server: the welcome, "Look around", the sample Today, Chat, and a first message that gets an
    /// answer.
    @MainActor
    func testFromTheWelcomeToTheFirstMessage() {
        let app = launch(["-JuneTab", "today", "-serverURL", ""], welcomed: false)
        XCTAssertTrue(app.staticTexts["Welcome to June"].waitForExistence(timeout: 15), "No welcome on a fresh install")
        element(app, "welcomeLookAround").tap()
        XCTAssertTrue(app.buttons["Days"].firstMatch.waitForExistence(timeout: 10), "No tabs after Look around")
        XCTAssertTrue(app.staticTexts["Good morning."].waitForExistence(timeout: 10), "Today shows no sample data")

        tab(app, "Chat").tap()
        XCTAssertTrue(tab(app, "Chat").isSelected, "Chat didn't open")
        say(app, "Hello June")
        XCTAssertTrue(labeled(app, "You: Hello June").waitForExistence(timeout: 10), "Your message isn't in the chat")
        let answer = app.descendants(matching: .any).matching(NSPredicate(format: "label BEGINSWITH 'June: Got it'")).firstMatch
        XCTAssertTrue(answer.waitForExistence(timeout: 30), "June didn't answer the first message")
        noErrors(app)
    }

    /// A message sent while June is still answering waits in line, says so, and goes away when it is taken back.
    @MainActor
    func testAMessageSentWhileJuneIsAnsweringIsTakenBack() {
        let app = launch(["-JuneTab", "chat", "-JuneBusy", "YES"])
        let words = "Can you check the GPU box tonight?"
        say(app, words)

        let queued = element(app, "queuedBubble")
        XCTAssertTrue(queued.waitForExistence(timeout: 15), "The message didn't show as queued")
        XCTAssertTrue(queued.label.contains("Next in line"), "No place in line: \(queued.label)")
        XCTAssertTrue(app.staticTexts["June is still answering."].exists, "No line that June is answering")

        let takeBack = element(app, "takeBack")
        XCTAssertTrue(takeBack.exists, "No Take back")
        takeBack.tap()
        waitUntilGone(queued, "The message stayed in line after Take back")
        XCTAssertFalse(app.staticTexts["June is still answering."].exists, "The line about June answering stayed")
        XCTAssertFalse(labeled(app, "You: \(words)").exists, "The message was kept in the chat")
        noErrors(app)
    }

    /// The map opens on its places (the header counts them), and the board is one switch away and back.
    @MainActor
    func testTheMapShowsItsPlacesAndABoardIsOneSwitchAway() {
        let app = launch(["-JuneTab", "map"])
        XCTAssertTrue(element(app, "places-map").waitForExistence(timeout: 15), "No map of places")
        XCTAssertTrue(app.staticTexts["5 places"].waitForExistence(timeout: 15), "The header doesn't say how many places there are")

        let board = app.segmentedControls.buttons["Board"].firstMatch
        XCTAssertTrue(board.waitForExistence(timeout: 10), "No Board switch")
        board.tap()
        XCTAssertTrue(app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Open board'")).firstMatch.waitForExistence(timeout: 10),
                      "The board shows no boards")
        app.segmentedControls.buttons["Map"].firstMatch.tap()  // the switch, not the Map tab
        XCTAssertTrue(element(app, "places-map").waitForExistence(timeout: 10), "The switch didn't bring the map back")
        noErrors(app)
    }

    /// A tap on a place opens its card with what it holds, and Close puts the card away.
    @MainActor
    func testTappingAPlaceOpensItsCardAndCloseClearsIt() {
        let app = launch(["-JuneTab", "map"])
        openMarketHallCard(app)
        let words = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'Market hall, 11 items'")).firstMatch
        XCTAssertTrue(words.exists, "The card doesn't say how many items the place holds")

        let open = app.buttons["Open page Market hall"]
        app.buttons["Close"].firstMatch.tap()
        waitUntilGone(open, "The card stayed after Close")
        noErrors(app)
    }

    /// Open on the card goes to the place's page, with what the sample says about the place.
    @MainActor
    func testOpenOnAPlaceCardShowsThePlacesPage() {
        let app = launch(["-JuneTab", "map"])
        openMarketHallCard(app)
        app.buttons["Open page Market hall"].tap()
        XCTAssertTrue(app.buttons["Done"].firstMatch.waitForExistence(timeout: 10), "No page opened after Open")
        let summary = app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS 'olive bread'")).firstMatch
        XCTAssertTrue(summary.waitForExistence(timeout: 10), "The page doesn't show what the sample says about the market")
        XCTAssertFalse(app.staticTexts["Could not load this page."].exists, "The place's page could not be loaded")
    }

    /// A card opened by the launch argument is the same card (`AccessibilityAuditTests.testPlaceCard` opens it that
    /// way). KNOWN DEFECT, issue 603: the map's id covers the card's own, so `place-card` never shows.
    @MainActor
    func testThePlaceCardIsFoundByItsOwnIdentifier() {
        let app = launch(["-JuneTab", "map", "-JunePlace", "plc_market"])
        XCTAssertTrue(app.buttons["Open page Market hall"].waitForExistence(timeout: 15), "The card didn't open by the launch argument")

        continueAfterFailure = true
        XCTExpectFailure("issue 603: the map's id covers the card's own, so place-card never shows") {
            XCTAssertTrue(element(app, "place-card").waitForExistence(timeout: 5), "No place card by its own id")
        }
    }
}
