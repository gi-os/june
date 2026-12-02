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

    @MainActor
    func testDoneOnAReminderCardTicksItInTheRemindersApp() {
        let app = launch(["-JuneTab", "today"])
        let card = app.staticTexts["Call the dentist back"]
        XCTAssertTrue(card.waitForExistence(timeout: 15), "No reminder card")
        let done = app.buttons["cardDone_card_reminder_dentist"]
        XCTAssertTrue(done.waitForExistence(timeout: 5), "No Done button on the card")
        XCTAssertEqual(done.label, "Done")
        done.tap()
        XCTAssertTrue(card.waitForNonExistence(timeout: 10), "The card should leave Today")
        // The other reminder's card stays.
        XCTAssertTrue(app.staticTexts["Pay the water bill"].exists)

        // The phone did what the server asked: the reminder is done in the (sample) Reminders app, and June's two adds are there.
        app.buttons["Settings"].tap()
        let open = app.buttons["openReminders"]
        XCTAssertTrue(open.waitForExistence(timeout: 10))
        open.tap()
        XCTAssertTrue(checkbox(app, "Pay the water bill").waitForExistence(timeout: 10), "The Reminders screen didn't open")
        XCTAssertTrue(checkbox(app, "Call the dentist back").waitForNonExistence(timeout: 10), "The reminder wasn't ticked off")

        filter(app, "Groceries").tap()
        XCTAssertTrue(checkbox(app, "Oat milk").waitForExistence(timeout: 10), "June's reminder wasn't added")
        filter(app, "Scheduled").tap()
        XCTAssertTrue(checkbox(app, "Buy a birthday card").waitForExistence(timeout: 10))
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
        XCTAssertTrue(checkbox(app, "Water the plants").waitForExistence(timeout: 5))
        XCTAssertFalse(checkbox(app, "Call the dentist back").exists)

        // Closing it brings Today back.
        app.navigationBars.buttons["Done"].tap()
        XCTAssertTrue(app.staticTexts["Pay the water bill"].waitForExistence(timeout: 10))
    }

    @MainActor
    private func waitForValue(_ element: XCUIElement, _ value: String, timeout: TimeInterval = 10) -> Bool {
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline {
            if element.value as? String == value { return true }
            Thread.sleep(forTimeInterval: 0.2)
        }
        return element.value as? String == value
    }
}
