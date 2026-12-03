import XCTest

/// june://browser opens June's browser; in sample mode it plays a few pages and answers input.
final class BrowserUITests: XCTestCase {

    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor
    private func launch() -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES",
                               "-JuneTab", "today", "-serverURL", ""]
        app.launch()
        XCTAssertTrue(app.buttons["Days"].firstMatch.waitForExistence(timeout: 15), "No tabs")
        return app
    }

    @MainActor
    func testWatchTakeOverAndHandBack() {
        let app = launch()
        app.open(URL(string: "june://browser")!)

        let image = app.images["browserFrame"].firstMatch
        XCTAssertTrue(image.waitForExistence(timeout: 10), "No browser image")
        XCTAssertTrue(image.label.hasPrefix("June's browser"), "Image isn't labeled")

        let state = app.staticTexts["browserState"]
        XCTAssertTrue(state.waitForLabel("June needs you", timeout: 10), "June didn't ask for help")
        XCTAssertEqual(app.staticTexts["browserNote"].label, "Enter the code")
        XCTAssertEqual(app.buttons["browserHandBack"].label, "Let June continue")

        image.tap()
        XCTAssertTrue(state.waitForLabel("You have it", timeout: 5), "A tap didn't take the browser")
        XCTAssertFalse(app.staticTexts["browserNote"].exists, "The note should go once you have it")

        app.buttons["browserHandBack"].tap()
        XCTAssertTrue(state.waitForLabel("June is browsing", timeout: 5), "Hand back didn't give it back")
        XCTAssertFalse(app.buttons["browserHandBack"].exists, "Hand back should hide while June works")
    }

    @MainActor
    func testDraggingThePageScrollsThePageAndNotTheScreen() {
        let app = launch()
        app.open(URL(string: "june://browser")!)
        let image = app.images["browserFrame"].firstMatch
        XCTAssertTrue(image.waitForExistence(timeout: 10), "No browser image")
        let state = app.staticTexts["browserState"]
        XCTAssertTrue(state.waitForLabel("June needs you", timeout: 10))
        let before = image.frame
        image.swipeUp()
        XCTAssertTrue(state.waitForLabel("You have it", timeout: 5), "A drag didn't reach the page")
        XCTAssertEqual(image.frame.minY, before.minY, accuracy: 1, "The screen moved with the page")
    }

    @MainActor
    func testTypingGoesToThePage() {
        let app = launch()
        app.open(URL(string: "june://browser")!)
        let state = app.staticTexts["browserState"]
        XCTAssertTrue(state.waitForLabel("June needs you", timeout: 10))
        let field = app.textFields["browserText"]
        field.tap()
        field.typeText("123456")
        app.buttons["browserSend"].tap()
        XCTAssertTrue(state.waitForLabel("You have it", timeout: 5), "Typing didn't take the browser")
        XCTAssertEqual(field.value as? String, "Type into the page", "The field should clear after sending")
    }

    @MainActor
    func testBackUpdatesAnAddressThatWasFocused() {
        let app = launch()
        app.open(URL(string: "june://browser")!)
        XCTAssertTrue(app.staticTexts["browserState"].waitForLabel("June needs you", timeout: 10))
        let address = app.textFields["browserAddress"]
        address.tap()
        address.typeText("\n")
        let help = XCTNSPredicateExpectation(predicate: NSPredicate(format: "value == %@", "https://example.com/help"), object: address)
        XCTAssertEqual(XCTWaiter().wait(for: [help], timeout: 5), .completed)

        address.tap()
        app.buttons["browserBack"].tap()
        let orders = XCTNSPredicateExpectation(predicate: NSPredicate(format: "value == %@", "https://example.com/orders"), object: address)
        XCTAssertEqual(XCTWaiter().wait(for: [orders], timeout: 5), .completed)
    }

    @MainActor
    func testAddressDraftSurvivesSwitchingFieldsOnTheSamePage() throws {
        let app = launch()
        app.open(URL(string: "june://browser")!)
        XCTAssertTrue(app.staticTexts["browserState"].waitForLabel("June needs you", timeout: 10))
        let address = app.textFields["browserAddress"]
        address.tap()
        address.typeText("draft")
        let draft = try XCTUnwrap(address.value as? String)
        XCTAssertTrue(draft.contains("draft"))
        app.textFields["browserText"].tap()
        XCTAssertEqual(address.value as? String, draft)
    }

    @MainActor
    func testSettingsOpensIt() {
        let app = launch()
        app.buttons["Settings"].firstMatch.tap()
        let row = app.buttons["openBrowser"]
        // The row sits below the fold, and the list only builds it once it scrolls near.
        XCTAssertTrue(app.navigationBars["Settings"].waitForExistence(timeout: 10), "Settings didn't open")
        let list = app.collectionViews.firstMatch
        for _ in 0..<10 where !row.isHittable { list.swipeUp() }
        XCTAssertTrue(row.isHittable, "No browser row in Settings")
        row.tap()
        XCTAssertTrue(app.images["browserFrame"].firstMatch.waitForExistence(timeout: 10), "Settings didn't open the browser")
        XCTAssertTrue(app.staticTexts["browserState"].waitForLabel("June needs you", timeout: 10))
    }

    @MainActor
    func testAccessibility() throws {
        let app = launch()
        app.open(URL(string: "june://browser")!)
        XCTAssertTrue(app.staticTexts["browserState"].waitForLabel("June needs you", timeout: 10))
        try app.performAccessibilityAudit(for: [.sufficientElementDescription, .hitRegion, .trait, .elementDetection, .dynamicType]) { issue in
            // The system's own "Done" in a sheet's navigation bar reports partial Dynamic Type support on every screen.
            if issue.auditType == .dynamicType, issue.element?.label == "Done" { return true }
            print("A11Y-ISSUE | Browser | \(issue.auditType) | \(issue.compactDescription) | \(issue.element?.label ?? "") | \(issue.element?.frame ?? .zero)")
            return false
        }
    }
}

private extension XCUIElement {
    /// Waits until the element's label equals `text`.
    func waitForLabel(_ text: String, timeout: TimeInterval) -> Bool {
        let predicate = NSPredicate(format: "label == %@", text)
        let wait = XCTNSPredicateExpectation(predicate: predicate, object: self)
        return XCTWaiter().wait(for: [wait], timeout: timeout) == .completed
    }
}
