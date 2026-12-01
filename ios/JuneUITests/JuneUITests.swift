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
        app.launchArguments = ["-useSampleData", "YES"] + arguments
        app.launch()
        return app
    }

    @MainActor
    private func noErrors(_ app: XCUIApplication, file: StaticString = #filePath, line: UInt = #line) {
        let error = app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH 'Could not'")).firstMatch
        XCTAssertFalse(error.exists, "Error on screen: \(error.label)", file: file, line: line)
    }

    @MainActor
    func testEveryTabOpens() {
        let app = launch(["-JuneTab", "today"])
        let tabBar = app.tabBars.firstMatch
        XCTAssertTrue(tabBar.waitForExistence(timeout: 15), "No tab bar")
        for name in ["Days", "Chat", "Map", "Learned", "Today"] {
            let tab = tabBar.buttons[name]
            XCTAssertTrue(tab.waitForExistence(timeout: 5), "No \(name) tab")
            tab.tap()
            XCTAssertTrue(tab.isSelected, "\(name) didn't open")
            noErrors(app)
        }
    }

    @MainActor
    func testApproveAProposalWithACost() {
        let app = launch(["-JuneTab", "today", "-JuneProposal", "prop_latte"])
        let approve = app.buttons["Approve"]
        XCTAssertTrue(approve.waitForExistence(timeout: 15), "The proposal didn't open")
        approve.tap()

        // A proposal with a cost asks once more, showing the amount.
        let confirm = app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Confirm'")).firstMatch
        if !confirm.waitForExistence(timeout: 5) { print("UITREE-START\n\(app.debugDescription)\nUITREE-END") }
        XCTAssertTrue(confirm.exists, "No confirm step for a cost")
        confirm.tap()

        // Once decided, the Approve and Deny buttons go away and no error shows.
        let gone = NSPredicate(format: "exists == false")
        expectation(for: gone, evaluatedWith: app.buttons["Approve"])
        expectation(for: gone, evaluatedWith: app.buttons["Deny"])
        waitForExpectations(timeout: 15)
        XCTAssertFalse(app.staticTexts["Could not send that."].exists)
        XCTAssertFalse(app.staticTexts["Could not confirm it's you."].exists)
    }

    @MainActor
    func testDenyAProposal() {
        let app = launch(["-JuneTab", "today", "-JuneProposal", "prop_table"])
        let deny = app.buttons["Deny"]
        XCTAssertTrue(deny.waitForExistence(timeout: 15), "The proposal didn't open")
        deny.tap()
        XCTAssertTrue(app.staticTexts["You said no."].waitForExistence(timeout: 10), "Denying didn't stick")
        noErrors(app)
    }
}
