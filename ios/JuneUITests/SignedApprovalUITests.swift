import XCTest

/// The proposal sheet with signed approvals (contract 0.10), against the sample server, which acts like a 0.10 server:
/// the phone sends its keys once, then every approval must be signed with the key the proposal's tier needs.
/// The simulator has no Secure Enclave, so a Debug build signs with test-only software keys.
final class SignedApprovalUITests: XCTestCase {

    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor
    private func launch(_ proposal: String, _ extra: [String] = []) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES",
                               "-JuneTab", "today", "-JuneProposal", proposal] + extra
        app.launch()
        return app
    }

    /// The full content, once it was fetched and its SHA-256 matched the intent.
    @MainActor
    private func content(_ app: XCUIApplication) -> XCUIElement {
        app.descendants(matching: .any)["proposal.content"].firstMatch
    }

    /// Text anywhere on screen. A card's rows read as one element ("Action, Run a command"), so this matches part of a label.
    @MainActor
    private func text(_ app: XCUIApplication, _ part: String) -> XCUIElement {
        app.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", part)).firstMatch
    }

    @MainActor
    func testTheWholeScriptShows() {
        let app = launch("prop_command")
        XCTAssertTrue(app.staticTexts["Deploy the garden site"].waitForExistence(timeout: 15), "The proposal didn't open")
        // The card comes from the intent, with the warning for a task that read outside text.
        XCTAssertTrue(text(app, "Run a command").exists, "No action from the intent")
        XCTAssertTrue(text(app, "~/projects/garden-site").exists, "No folder from the intent")
        XCTAssertTrue(text(app, "June read a web page").exists, "No warning after outside text")

        let full = content(app)
        XCTAssertTrue(full.waitForExistence(timeout: 10), "The content didn't load")
        // Every line, down to the last one of the script it runs.
        for line in ["$ ./scripts/deploy.sh --env preview", "set -e", "npm run build", "rsync -a dist/ preview.example.com:/srv/garden/"] {
            XCTAssertTrue(full.label.contains(line), "Missing from the content: \(line)")
        }
        XCTAssertTrue(app.buttons["Approve"].exists)
    }

    @MainActor
    func testAMismatchedDigestRefusesUntilLoadedAgain() {
        let app = launch("prop_changed")
        XCTAssertTrue(app.staticTexts["Add lunch with Avery"].waitForExistence(timeout: 15), "The proposal didn't open")
        // The content changed after the card loaded: its SHA-256 isn't the intent's, so nothing can be approved.
        let changed = text(app, "This changed while it loaded.")
        XCTAssertTrue(changed.waitForExistence(timeout: 10), "A mismatched digest wasn't caught")
        XCTAssertFalse(app.buttons["Approve"].exists, "Approve offered for content that doesn't match")
        XCTAssertFalse(content(app).exists, "Content shown that doesn't match the digest")
        XCTAssertTrue(app.buttons["Deny"].exists, "Deny needs no signature and should stay")

        // Loading it again gets the new revision, whose digest matches.
        app.buttons["Load again"].tap()
        XCTAssertTrue(content(app).waitForExistence(timeout: 10), "The new content didn't load")
        XCTAssertTrue(content(app).label.contains("Friday 13:00 to 14:00"), "Not the new content")
        XCTAssertTrue(app.buttons["Approve"].waitForExistence(timeout: 5), "No Approve after the content matched")
        XCTAssertFalse(changed.exists)
    }

    /// `-JuneDeviceCheck cancel` stands in for cancelling Face ID. Only the `auth` key asks for it.
    @MainActor
    func testAnAuthProposalAsksForTheDeviceCheck() {
        let app = launch("prop_email", ["-JuneDeviceCheck", "cancel"])
        XCTAssertTrue(content(app).waitForExistence(timeout: 15), "The message didn't load")
        XCTAssertTrue(content(app).label.contains("Could you confirm the account number is unchanged?"), "Not the whole message")
        XCTAssertTrue(text(app, "Send an email").exists, "No action from the intent")

        app.buttons["Approve"].tap()
        XCTAssertTrue(text(app, "Cancelled. Nothing was approved.").waitForExistence(timeout: 10),
                      "An auth proposal didn't ask for the device check")
        XCTAssertTrue(app.buttons["Approve"].exists, "It shouldn't be approved")
        XCTAssertFalse(app.staticTexts["Working on it"].exists)
    }

    @MainActor
    func testATapProposalSignsWithoutTheDeviceCheck() {
        let app = launch("prop_table", ["-JuneDeviceCheck", "cancel"])
        XCTAssertTrue(content(app).waitForExistence(timeout: 15), "The content didn't load")
        let approve = app.buttons["Approve"]
        XCTAssertTrue(approve.waitForExistence(timeout: 5))
        approve.tap()
        // The sample server checks the signature against the tap key the phone sent; a bad one would show an error.
        XCTAssertTrue(text(app, "Table booked").waitForExistence(timeout: 15), "The signed approval didn't go through")
        XCTAssertFalse(text(app, "Cancelled. Nothing was approved.").exists, "A tap proposal asked for the device check")
        XCTAssertFalse(text(app, "signature").exists)
    }

    @MainActor
    func testAnAuthProposalSignsAfterTheDeviceCheck() {
        let app = launch("prop_email")
        XCTAssertTrue(content(app).waitForExistence(timeout: 15), "The message didn't load")
        app.buttons["Approve"].tap()
        XCTAssertTrue(app.staticTexts["Sent"].waitForExistence(timeout: 15), "The signed approval didn't go through")
        XCTAssertFalse(text(app, "signature").exists)
    }
}
