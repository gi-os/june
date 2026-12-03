import XCTest

/// Apps in sample mode: the list from Map, the sample Budget app, its form, and deleting an app.
final class AppsUITests: XCTestCase {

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

    /// Any element by its accessibility identifier.
    @MainActor
    private func element(_ app: XCUIApplication, _ id: String) -> XCUIElement {
        app.descendants(matching: .any)[id].firstMatch
    }

    @MainActor
    private func openBudget(_ app: XCUIApplication) {
        let apps = app.buttons["Apps"].firstMatch
        XCTAssertTrue(apps.waitForExistence(timeout: 15), "No Apps entry on Map")
        apps.tap()
        let budget = element(app, "app-app_budget")
        XCTAssertTrue(budget.waitForExistence(timeout: 10), "The Budget app is not in the list")
        budget.tap()
        XCTAssertTrue(element(app, "stat-Spent").waitForExistence(timeout: 10), "The Budget page did not open")
    }

    /// Scrolls the page until the element is on screen, and waits for it to stop moving.
    @MainActor
    private func scrollTo(_ target: XCUIElement, in app: XCUIApplication) {
        for _ in 0..<12 where !(target.exists && target.isHittable) {
            app.swipeUp()
        }
        XCTAssertTrue(target.exists && target.isHittable, "Could not scroll to \(target)")
        Thread.sleep(forTimeInterval: 0.6)
    }

    /// Taps a text field until it has the keyboard focus (a tap while the page is still settling can miss).
    @MainActor
    private func focus(_ field: XCUIElement, in app: XCUIApplication) {
        scrollTo(field, in: app)
        let focused = NSPredicate(format: "hasKeyboardFocus == true")
        for _ in 0..<3 {
            field.tap()
            let wait = XCTWaiter().wait(for: [XCTNSPredicateExpectation(predicate: focused, object: field)], timeout: 3)
            if wait == .completed { return }
        }
        XCTFail("\(field) did not get the keyboard focus")
    }

    /// Closes the keyboard with its Done button.
    @MainActor
    private func closeKeyboard(_ app: XCUIApplication) {
        let done = app.toolbars.buttons["Done"].firstMatch
        if done.waitForExistence(timeout: 2) { done.tap() }
    }

    @MainActor
    func testAddingAnExpenseChangesTheTotals() {
        let app = launch(["-JuneTab", "map"])
        openBudget(app)
        let spent = element(app, "stat-Spent")
        let left = element(app, "stat-Left")
        XCTAssertTrue(spent.label.contains("$919"), "Spent starts at \(spent.label)")
        XCTAssertTrue(left.label.contains("$361"), "Left starts at \(left.label)")

        let name = element(app, "field-name")
        focus(name, in: app)
        name.typeText("Coffee beans")
        let amount = element(app, "field-amount")
        focus(amount, in: app)
        amount.typeText("25")
        closeKeyboard(app)
        let add = element(app, "form-submit-add_expense")
        scrollTo(add, in: app)
        add.tap()

        let notice = element(app, "app-notice")
        XCTAssertTrue(notice.waitForExistence(timeout: 10), "No message after adding")
        XCTAssertTrue(notice.label.contains("Added $25.00 for Coffee beans"), "Message: \(notice.label)")
        // The form starts over, and the totals moved: 918.70 + 25.00 spent, 361.30 - 25.00 left.
        XCTAssertTrue(spent.label.contains("$944"), "Spent is \(spent.label)")
        XCTAssertTrue(left.label.contains("$336"), "Left is \(left.label)")
        let cleared = name.value as? String ?? ""
        XCTAssertTrue(cleared.isEmpty || cleared == "Required", "The name field did not clear: \(cleared)")
        let recent = app.descendants(matching: .any).matching(NSPredicate(format: "label BEGINSWITH %@", "Coffee beans")).firstMatch
        XCTAssertTrue(recent.exists, "The new expense is not in Recent")
    }

    @MainActor
    func testFormShowsFieldErrors() {
        let app = launch(["-JuneTab", "map"])
        openBudget(app)
        let add = element(app, "form-submit-add_expense")
        scrollTo(add, in: app)
        // Empty required fields are caught on the phone.
        add.tap()
        XCTAssertTrue(app.staticTexts["Required"].firstMatch.waitForExistence(timeout: 5), "No message on an empty form")

        // A value the server turns down (an amount of zero) puts its message on that field.
        let name = element(app, "field-name")
        focus(name, in: app)
        name.typeText("Tea")
        let amount = element(app, "field-amount")
        focus(amount, in: app)
        amount.typeText("0")
        closeKeyboard(app)
        scrollTo(add, in: app)
        add.tap()
        XCTAssertTrue(app.staticTexts["Enter an amount"].waitForExistence(timeout: 10), "No message from the server on the amount")
    }

    @MainActor
    func testTappingARowRunsItsAction() {
        let app = launch(["-JuneTab", "map", "-JuneApp", "app_plants"])
        let fern = app.buttons.containing(NSPredicate(format: "label CONTAINS %@", "Fern")).firstMatch
        XCTAssertTrue(fern.waitForExistence(timeout: 15), "The Plants app did not open")
        XCTAssertTrue(fern.label.contains("Today"), "The fern should be due: \(fern.label)")
        fern.tap()
        let notice = element(app, "app-notice")
        XCTAssertTrue(notice.waitForExistence(timeout: 10))
        XCTAssertTrue(notice.label.contains("Watered the fern"), "Message: \(notice.label)")
        XCTAssertTrue(app.buttons.containing(NSPredicate(format: "label CONTAINS %@ AND label CONTAINS %@", "Fern", "In 3 days")).firstMatch
            .waitForExistence(timeout: 5), "The fern is not marked as watered")
    }

    @MainActor
    func testDestructiveButtonAsksFirst() {
        let app = launch(["-JuneTab", "map"])
        openBudget(app)
        let clear = app.buttons["Clear Expenses"].firstMatch
        scrollTo(clear, in: app)
        clear.tap()
        let question = app.alerts["Clear Expenses?"]
        XCTAssertTrue(question.waitForExistence(timeout: 5), "No question before clearing")
        question.buttons["Cancel"].tap()
        XCTAssertTrue(element(app, "stat-Entries").label.contains("16"), "Nothing should change when you cancel")

        clear.tap()
        XCTAssertTrue(question.waitForExistence(timeout: 5))
        question.buttons["Clear Expenses"].tap()
        let notice = element(app, "app-notice")
        XCTAssertTrue(notice.waitForExistence(timeout: 10))
        XCTAssertTrue(notice.label.contains("Cleared 16 expenses"), "Message: \(notice.label)")
        XCTAssertTrue(element(app, "stat-Entries").label.contains("0"))
    }

    @MainActor
    func testDeletingAnAppAsksFirst() {
        let app = launch(["-JuneTab", "map"])
        openBudget(app)
        element(app, "app-menu").tap()
        app.buttons["Delete app"].firstMatch.tap()
        let question = app.alerts["Delete app?"]
        XCTAssertTrue(question.waitForExistence(timeout: 5), "No question before deleting")
        question.buttons["Cancel"].tap()
        XCTAssertTrue(element(app, "stat-Spent").exists, "Cancel should keep the app")

        element(app, "app-menu").tap()
        app.buttons["Delete app"].firstMatch.tap()
        XCTAssertTrue(question.waitForExistence(timeout: 5))
        question.buttons["Delete"].tap()
        // Back on the list, without Budget.
        XCTAssertTrue(element(app, "app-app_plants").waitForExistence(timeout: 10), "The list did not come back")
        XCTAssertFalse(element(app, "app-app_budget").exists, "Budget is still listed")
    }

    @MainActor
    func testKeepingASuggestedApp() {
        let app = launch(["-JuneTab", "map"])
        let apps = app.buttons["Apps"].firstMatch
        XCTAssertTrue(apps.waitForExistence(timeout: 15), "No Apps entry on Map")
        apps.tap()
        // June's offer is listed apart from the kept apps, with why she made it.
        // The header is drawn in capitals, so match it without regard to case.
        let header = app.staticTexts.matching(NSPredicate(format: "label ==[c] %@", "Suggested")).firstMatch
        XCTAssertTrue(header.waitForExistence(timeout: 10), "No Suggested section")
        let offer = element(app, "app-app_coffee")
        XCTAssertTrue(offer.exists)
        XCTAssertTrue(offer.label.contains("You buy coffee most mornings"), "Offer: \(offer.label)")
        offer.tap()

        let keep = element(app, "app-keep")
        if !keep.waitForExistence(timeout: 10) { print("KEEPTREE", app.debugDescription) }
        XCTAssertTrue(keep.exists, "No Keep button on a suggested app")
        XCTAssertTrue(element(app, "app-notnow").exists)
        // Until it is kept, its buttons do nothing.
        let add = app.buttons["Add a Coffee"].firstMatch
        XCTAssertTrue(add.exists && !add.isEnabled, "The buttons should be off")

        keep.tap()
        let notice = element(app, "app-notice")
        XCTAssertTrue(notice.waitForExistence(timeout: 15), "No message after keeping")
        XCTAssertTrue(notice.label.contains("Kept Coffee spending"), "Message: \(notice.label)")
        XCTAssertFalse(element(app, "app-keep").exists, "The bar should go once it is kept")
        XCTAssertTrue(app.buttons["Add a Coffee"].firstMatch.isEnabled, "The buttons should work now")
        add.tap()
        XCTAssertTrue(app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "Added $4.50 for coffee")).firstMatch
            .waitForExistence(timeout: 10) || element(app, "app-notice").label.contains("Added $4.50"))
    }

    @MainActor
    func testLinksOpenAppsAndOneApp() {
        let list = launch(["-JuneTab", "today", "-JunePairLink", "june://apps"])
        XCTAssertTrue(element(list, "app-app_budget").waitForExistence(timeout: 15), "june://apps did not open the list")
        list.terminate()

        let one = launch(["-JuneTab", "today", "-JunePairLink", "june://apps/app_plants"])
        XCTAssertTrue(one.staticTexts["Watering"].waitForExistence(timeout: 15), "june://apps/app_plants did not open the app")
    }
}
