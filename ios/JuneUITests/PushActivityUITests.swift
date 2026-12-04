import XCTest

/// Notifications and What June Did in sample mode: the recap card and Settings lead to the page, Undo works, and the
/// notification settings save quiet hours.
final class PushActivityUITests: XCTestCase {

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

    /// Anything on screen with this label or identifier.
    @MainActor
    private func element(_ app: XCUIApplication, _ id: String) -> XCUIElement {
        app.descendants(matching: .any).matching(NSPredicate(format: "identifier == %@ OR label == %@", id, id)).firstMatch
    }

    /// Flips a switch. A row's switch is the whole row, and its middle is the label, so the tap goes to the switch at the end.
    @MainActor
    private func flip(_ toggle: XCUIElement) {
        toggle.coordinate(withNormalizedOffset: CGVector(dx: 0.92, dy: 0.5)).tap()
    }

    /// Waits for a switch to show `value` ("1" on, "0" off).
    @MainActor
    private func expect(_ toggle: XCUIElement, hasValue value: String, file: StaticString = #filePath, line: UInt = #line) {
        let done = XCTNSPredicateExpectation(predicate: NSPredicate(format: "value == %@", value), object: toggle)
        XCTAssertEqual(XCTWaiter.wait(for: [done], timeout: 10), .completed, "The switch didn't turn to \(value)", file: file, line: line)
    }

    /// Swipes the front list up until `target` is on screen.
    @MainActor
    private func scrollTo(_ target: XCUIElement, in app: XCUIApplication, file: StaticString = #filePath, line: UInt = #line) {
        for _ in 0..<12 {
            if target.exists, target.isHittable { return }
            app.scrollViews.firstMatch.swipeUp()
        }
        XCTAssertTrue(target.exists && target.isHittable, "Could not scroll to \(target)", file: file, line: line)
    }

    /// "Cancel" is what undoing a reminder is called, so the question closes with "Keep it": never two buttons named Cancel (issue 691).
    @MainActor
    func testUndoingAReminderDoesNotAskWithTwoCancels() {
        let app = launch(["-JuneTab", "today"])
        let recap = app.buttons["See what I did"]
        XCTAssertTrue(app.buttons["Days"].firstMatch.waitForExistence(timeout: 15), "No tabs")
        scrollTo(recap, in: app)
        recap.tap()
        XCTAssertTrue(app.navigationBars["What June Did"].waitForExistence(timeout: 10))

        let cancelReminder = app.buttons["undo-atv_reminder"]
        scrollTo(cancelReminder, in: app)
        cancelReminder.tap()
        let asking = app.alerts.firstMatch
        XCTAssertTrue(asking.waitForExistence(timeout: 5), "Cancelling a reminder didn't ask first")
        XCTAssertEqual(asking.buttons.matching(identifier: "Cancel").count, 1, "Two buttons are named Cancel")
        XCTAssertTrue(asking.buttons["Keep it"].exists, "No way to keep the reminder")
        asking.buttons["Keep it"].tap()
        XCTAssertFalse(element(app, "undone-atv_reminder").exists, "Keeping it undid it")
    }

    @MainActor
    func testRecapCardOpensWhatJuneDidAndUndoWorks() {
        let app = launch(["-JuneTab", "today"])
        let recap = app.buttons["See what I did"]
        XCTAssertTrue(app.buttons["Days"].firstMatch.waitForExistence(timeout: 15), "No tabs")
        scrollTo(recap, in: app)
        recap.tap()

        XCTAssertTrue(app.navigationBars["What June Did"].waitForExistence(timeout: 10))
        // Newest first, by day, with the reason and the "On her own" mark.
        XCTAssertTrue(app.staticTexts["Today"].waitForExistence(timeout: 10))
        XCTAssertTrue(element(app, "Made the Budget app").exists)
        XCTAssertTrue(app.staticTexts["You connected your cards"].exists)
        XCTAssertTrue(app.staticTexts["On her own"].firstMatch.exists)
        XCTAssertTrue(app.staticTexts["Yesterday"].waitForExistence(timeout: 5))
        // Already undone in the sample data.
        XCTAssertTrue(element(app, "undone-atv_undone").waitForExistence(timeout: 5))

        // "Remove" takes something away, so it asks first. Cancel leaves it alone.
        let remove = app.buttons["undo-atv_budget"]
        XCTAssertTrue(remove.waitForExistence(timeout: 5))
        remove.tap()
        let asking = app.alerts.firstMatch
        XCTAssertTrue(asking.waitForExistence(timeout: 5), "Remove didn't ask first")
        asking.buttons["Cancel"].tap()
        XCTAssertFalse(element(app, "undone-atv_budget").exists)
        remove.tap()
        let confirm = app.alerts.firstMatch.buttons["Remove"]
        XCTAssertTrue(confirm.waitForExistence(timeout: 5))
        confirm.tap()
        XCTAssertTrue(element(app, "undone-atv_budget").waitForExistence(timeout: 10), "The item doesn't show as undone")
        XCTAssertFalse(remove.exists, "Undo is still offered")

        // "Put back" goes straight through.
        let putBack = app.buttons["undo-atv_filed"]
        XCTAssertTrue(putBack.exists)
        putBack.tap()
        XCTAssertTrue(element(app, "undone-atv_filed").waitForExistence(timeout: 10))

        // Older days load with Show more. One of them can't be undone anymore.
        let more = app.buttons["activityMore"]
        scrollTo(more, in: app)
        more.tap()
        let late = app.buttons["undo-atv_expired"]
        XCTAssertTrue(late.waitForExistence(timeout: 10))
        scrollTo(late, in: app)
        late.tap()
        XCTAssertTrue(app.staticTexts["This can no longer be undone."].waitForExistence(timeout: 10))
        XCTAssertFalse(late.exists)
        XCTAssertFalse(more.exists, "Show more should be gone after the last page")

        app.navigationBars["What June Did"].buttons["Done"].tap()  // not app.buttons["Done"]: a Today reminder card has a Done too
        XCTAssertFalse(app.navigationBars["What June Did"].waitForExistence(timeout: 2))
    }

    @MainActor
    func testSettingsOpensWhatJuneDid() {
        let app = launch(["-JuneTab", "today"])
        app.buttons["Settings"].firstMatch.tap()
        let row = app.buttons["openActivity"]
        scrollTo(row, in: app)
        row.tap()
        XCTAssertTrue(app.navigationBars["What June Did"].waitForExistence(timeout: 10))
        XCTAssertTrue(element(app, "Made the Budget app").waitForExistence(timeout: 10))
    }

    @MainActor
    func testNotificationsSaveKindsAndQuietHours() {
        let app = launch(["-JuneTab", "today"])
        app.buttons["Settings"].firstMatch.tap()
        let row = app.buttons["openNotifications"]
        scrollTo(row, in: app)
        row.tap()
        XCTAssertTrue(app.navigationBars["Notifications"].waitForExistence(timeout: 10))

        // The five kinds, with the short names.
        for name in ["Needs your OK", "Reminders", "Done", "Suggestions", "Evening recap"] {
            XCTAssertTrue(app.switches[name].waitForExistence(timeout: 5), "No switch for \(name)")
        }
        let suggestions = app.switches["Suggestions"]
        XCTAssertEqual(suggestions.value as? String, "1")
        flip(suggestions)
        XCTAssertEqual(suggestions.value as? String, "0")

        // The master switch dims the rest.
        let master = app.switches["notificationsOn"]
        XCTAssertEqual(master.value as? String, "1")
        flip(master)
        XCTAssertEqual(master.value as? String, "0")
        XCTAssertFalse(app.switches["Reminders"].isEnabled)
        flip(master)
        XCTAssertTrue(app.switches["Reminders"].isEnabled)

        // Quiet hours: on from 10 PM to 7 AM. Move the start, then turn them off and on again.
        let quiet = app.switches["quietHours"]
        scrollTo(quiet, in: app)
        XCTAssertEqual(quiet.value as? String, "1")
        // The rows under the switch aren't built until the list scrolls to them.
        let from = element(app, "quietFrom")
        scrollTo(from, in: app)
        XCTAssertTrue(element(app, "quietTo").exists)
        from.tap()
        // The picker opens as a popover with a wheel for the hour. Move it one hour on.
        let hour = app.pickerWheels.element(boundBy: 0)
        XCTAssertTrue(hour.waitForExistence(timeout: 10), "No time wheel:\n\(app.debugDescription)")
        let shown = hour.value as? String ?? ""
        let digits = String(shown.prefix { $0.isNumber })
        XCTAssertFalse(digits.isEmpty, "Unexpected hour wheel value \(shown)")
        let next = String(((Int(digits) ?? 10) % 12) + 1)
        // The wheel reads "10 o'clock" but is set by its bare number.
        hour.adjust(toPickerWheelValue: next)
        // Tap the title of the screen, outside the popover, to close it, and wait until the wheel is gone.
        app.navigationBars["Notifications"].staticTexts["Notifications"].tap()
        if !hour.waitForNonExistence(timeout: 5) { from.tap() }
        XCTAssertTrue(hour.waitForNonExistence(timeout: 5), "The time popover didn't close")
        // The row now shows the new hour ("11:00 PM").
        let moved = app.descendants(matching: .any)
            .matching(NSPredicate(format: "label CONTAINS %@ OR value CONTAINS %@", "\(next):00", "\(next):00")).firstMatch
        XCTAssertTrue(moved.waitForExistence(timeout: 10), "The start time didn't change to \(next):00")

        // Off, then on again. The switch may have moved while the picker was open, so find it first.
        scrollTo(quiet, in: app)
        flip(quiet)
        expect(quiet, hasValue: "0")
        XCTAssertFalse(element(app, "quietFrom").exists)
        flip(quiet)
        expect(quiet, hasValue: "1")
        scrollTo(element(app, "quietFrom"), in: app)
    }

    @MainActor
    func testLinksOpenTheScreens() {
        let app = launch(["-JuneTab", "today"])
        XCTAssertTrue(app.buttons["Days"].firstMatch.waitForExistence(timeout: 15), "No tabs")

        app.open(URL(string: "june://activity")!)
        XCTAssertTrue(app.navigationBars["What June Did"].waitForExistence(timeout: 10))
        app.navigationBars["What June Did"].buttons["Done"].tap()  // not app.buttons["Done"]: a Today reminder card has a Done too

        app.open(URL(string: "june://settings/notifications")!)
        XCTAssertTrue(app.navigationBars["Notifications"].waitForExistence(timeout: 10))
        XCTAssertTrue(app.switches["notificationsOn"].waitForExistence(timeout: 5))
    }
}
