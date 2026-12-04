import XCTest

/// Reminders in sample mode: Done on a Today card, and the Reminders screen. Sample mode keeps its reminders in
/// memory, so nothing here touches the Reminders app.
final class RemindersUITests: XCTestCase {

    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor
    private func launch(_ arguments: [String]) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES"] + arguments
        app.launch()
        return app
    }

    /// The checkbox of one reminder on the Reminders screen.
    @MainActor
    private func checkbox(_ app: XCUIApplication, _ title: String) -> XCUIElement {
        app.buttons["Mark \(title) done"]
    }

    /// A filter at the top of the Reminders screen (its value is how many reminders it holds).
    @MainActor
    private func filter(_ app: XCUIApplication, _ name: String) -> XCUIElement {
        app.buttons["reminderFilter_\(name)"]
    }

    /// True on the wide layouts (iPad), where Desk is a tab.
    @MainActor
    private func isWide(_ app: XCUIApplication) -> Bool {
        app.buttons["Desk"].firstMatch.waitForExistence(timeout: 3)
    }

    @MainActor
    func testDoneOnAReminderCardRemovesIt() {
        let app = launch(["-JuneTab", "today"])
        let card = app.staticTexts["Call the dentist back"]
        XCTAssertTrue(card.waitForExistence(timeout: 30), "No reminder card")
        let done = app.buttons["cardDone_card_reminder_dentist"]
        XCTAssertTrue(done.waitForExistence(timeout: 20), "No Done button on the card")
        XCTAssertEqual(done.label, "Done")
        done.tap()
        XCTAssertTrue(card.waitForNonExistence(timeout: 30), "The card should leave Today")
        // The other reminder's card stays.
        XCTAssertTrue(app.staticTexts["Pay the water bill"].exists)
    }

    @MainActor
    func testDoneOnAReminderCardTicksItInTheRemindersApp() throws {
        let app = launch(["-JuneTab", "today"])
        XCTAssertTrue(app.staticTexts["Call the dentist back"].waitForExistence(timeout: 30), "No reminder card")
        // The Settings step is checked on the phone; on wide layouts the Reminders screen is covered by the list test.
        try XCTSkipIf(isWide(app), "Opens Reminders from Settings, which is checked on the phone")
        let done = app.buttons["cardDone_card_reminder_dentist"]
        XCTAssertTrue(done.waitForExistence(timeout: 20), "No Done button on the card")
        done.tap()
        XCTAssertTrue(app.staticTexts["Call the dentist back"].waitForNonExistence(timeout: 30), "The card should leave Today")

        // The phone did what the server asked: the reminder is done in the (sample) Reminders app, and June's two adds are there.
        app.buttons["Settings"].firstMatch.tap()
        XCTAssertTrue(app.navigationBars["Settings"].waitForExistence(timeout: 15), "Settings didn't open")
        let open = app.buttons["openReminders"]
        // The row sits below the fold, and the list only builds it once it scrolls near.
        let list = app.collectionViews.firstMatch
        for _ in 0..<10 where !open.isHittable { list.swipeUp() }
        XCTAssertTrue(open.isHittable, "No Reminders row in Settings")
        open.tap()
        XCTAssertTrue(checkbox(app, "Pay the water bill").waitForExistence(timeout: 30), "The Reminders screen didn't open")
        XCTAssertTrue(checkbox(app, "Call the dentist back").waitForNonExistence(timeout: 30), "The reminder wasn't checked off")

        filter(app, "Groceries").tap()
        XCTAssertTrue(checkbox(app, "Oat milk").waitForExistence(timeout: 30), "June's reminder wasn't added")
        filter(app, "Scheduled").tap()
        XCTAssertTrue(checkbox(app, "Buy a birthday card").waitForExistence(timeout: 30))
    }

    @MainActor
    func testTickingAReminderInTheList() {
        let app = launch(["-JuneTab", "today", "-JuneReminders", "YES"])
        let water = checkbox(app, "Pay the water bill")
        XCTAssertTrue(water.waitForExistence(timeout: 15), "The Reminders screen didn't open")
        XCTAssertTrue(checkbox(app, "Call the dentist back").exists)
        XCTAssertEqual(water.value as? String, "Not done")
        let today = filter(app, "Today")
        XCTAssertEqual(today.value as? String, "2")

        water.tap()

        // Done at once: checked, and no longer counted.
        XCTAssertTrue(waitForValue(water, "Done"), "The checkbox didn't turn to Done")
        XCTAssertEqual(today.value as? String, "1")
        XCTAssertFalse(app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'Could not'")).firstMatch.exists)

        // A list shows its own reminders only.
        filter(app, "Home").tap()
        XCTAssertTrue(checkbox(app, "Water the plants").waitForExistence(timeout: 20))
        XCTAssertFalse(checkbox(app, "Call the dentist back").exists)

        // Closing it brings Today back.
        app.navigationBars.buttons["Done"].tap()
        XCTAssertTrue(app.staticTexts["Pay the water bill"].waitForExistence(timeout: 30))
    }

    @MainActor
    private func waitForValue(_ element: XCUIElement, _ value: String, timeout: TimeInterval = 30) -> Bool {
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline {
            if element.value as? String == value { return true }
            Thread.sleep(forTimeInterval: 0.2)
        }
        return element.value as? String == value
    }
}
