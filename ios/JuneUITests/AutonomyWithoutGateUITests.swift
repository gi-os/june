import XCTest

/// A server that answers `/settings/autonomy` but has no `/gate` (a 0.7.0 server): Settings still opens Autonomy, with
/// nothing from the gate on it. `-JuneNoGate YES` makes the sample server answer the gate with 404.
final class AutonomyWithoutGateUITests: XCTestCase {

    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor
    private func launch() -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES",
                               "-JuneTab", "today", "-JuneNoGate", "YES"]
        app.launch()
        return app
    }

    @MainActor
    private func element(_ app: XCUIApplication, _ id: String) -> XCUIElement {
        app.descendants(matching: .any)[id].firstMatch
    }

    /// Opens Settings and the Autonomy row, which sits below the first screen of rows.
    @MainActor
    private func openAutonomy(_ app: XCUIApplication) {
        let gear = app.buttons["Settings"].firstMatch
        XCTAssertTrue(gear.waitForExistence(timeout: 15), "No Settings button on Today")
        gear.tap()
        let row = element(app, "openAutonomy")
        for _ in 0..<8 where !row.waitForExistence(timeout: 2) { app.swipeUp() }
        XCTAssertTrue(row.exists, "No Autonomy row in Settings")
        XCTAssertFalse(element(app, "openGate").exists, "A gate row with no gate")
        row.tap()
        XCTAssertTrue(app.navigationBars["What June may do on her own"].waitForExistence(timeout: 10), "Autonomy didn't open")
    }

    /// A group's menu button, by its exact name. If it is not there, the failure carries the screen's tree, which shows
    /// what the picker's label really is.
    @MainActor
    private func picker(_ app: XCUIApplication, _ label: String) -> XCUIElement {
        let button = app.buttons[label].firstMatch
        let popUp = app.popUpButtons[label].firstMatch
        let deadline = Date().addingTimeInterval(10)
        while Date() < deadline {
            if button.exists { return button }
            if popUp.exists { return popUp }
            Thread.sleep(forTimeInterval: 0.5)
        }
        // What the screen has under that name, by element type, and the row itself.
        let named = app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", label)).allElementsBoundByIndex
            .map { "type \($0.elementType.rawValue) label '\($0.label)' value '\(String(describing: $0.value))' id '\($0.identifier)'" }
        let row = String(element(app, "autonomy-memory").debugDescription.prefix(3000))
        XCTFail("No picker named \(label). Elements with that name: \(named). The row: \(row)")
        return button
    }

    @MainActor
    func testSettingsOpensAutonomyWithNoGate() {
        let app = launch()
        openAutonomy(app)
        // The groups loaded from the server.
        XCTAssertTrue(element(app, "autonomy-memory").waitForExistence(timeout: 10), "No groups")
        // Nothing here needs the gate.
        XCTAssertFalse(app.buttons["Pause June"].exists)
        XCTAssertFalse(element(app, "gateError").exists)
    }

    @MainActor
    func testAStricterChoiceAppliesAndALooserOneAsksForASignature() {
        let app = launch()
        openAutonomy(app)
        let memory = picker(app, "Remember things")
        XCTAssertEqual(memory.value as? String, "Just do it")
        // Stricter: at once, no sheet.
        memory.tap()
        app.buttons["Ask me"].firstMatch.tap()
        let changed = NSPredicate(format: "value == %@", "Ask me")
        expectation(for: changed, evaluatedWith: memory)
        waitForExpectations(timeout: 10)
        XCTAssertFalse(element(app, "proposal.decision").exists, "A stricter choice asked for a signature")

        // Looser: comes back as a proposal to sign.
        let calendar = picker(app, "Calendar")
        XCTAssertEqual(calendar.value as? String, "Ask me")
        calendar.tap()
        app.buttons["Just do it"].firstMatch.tap()
        XCTAssertTrue(element(app, "proposal.decision").waitForExistence(timeout: 15), "A looser choice didn't open a proposal")
        XCTAssertTrue(app.buttons["Approve"].exists, "No Approve on the proposal")
    }
}

/// A link that arrives while the first-time Setup sheet is up waits behind it, and opens when Setup is closed.
final class LinkBehindSheetUITests: XCTestCase {
    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor
    func testAutonomyLinkOpensAfterSetupIsClosed() {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES",
                               "-JuneTab", "today", "-JuneNoGate", "YES", "-JuneSetup", "YES",
                               "-JuneOpenLink", "june://settings/autonomy"]
        app.launch()
        let notNow = app.buttons["setupNotNow"]
        XCTAssertTrue(notNow.waitForExistence(timeout: 15), "Setup didn't show first")
        XCTAssertFalse(app.navigationBars["On her own"].exists, "The link opened over Setup")
        notNow.tap()
        XCTAssertTrue(app.navigationBars["On her own"].waitForExistence(timeout: 15), "The link was dropped behind Setup")
        XCTAssertTrue(app.descendants(matching: .any)["autonomy-memory"].firstMatch.waitForExistence(timeout: 10), "No groups")
    }
}
