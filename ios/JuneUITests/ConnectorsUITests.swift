import XCTest

/// Connectors in sample mode (contract 0.9): June suggests apps to connect, one tap connects (the sample needs no
/// sign-in page), and More to Connect lists the rest.
final class ConnectorsUITests: XCTestCase {

    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor
    private func launch(_ extra: [String] = []) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES",
                               "-JuneTab", "today"] + extra
        app.launch()
        return app
    }

    /// Settings > Sources. Settings is a long list that builds its rows as they scroll in.
    @MainActor
    private func openSources(_ app: XCUIApplication) {
        let gear = app.buttons["Settings"].firstMatch
        XCTAssertTrue(gear.waitForExistence(timeout: 15), "No Settings button on Today")
        gear.tap()
        let sources = app.buttons["Sources"].firstMatch
        XCTAssertTrue(app.navigationBars["Settings"].waitForExistence(timeout: 15), "Settings did not open")
        // The sheet opens half height: pull it up so more rows are on screen.
        let grabber = app.buttons["Sheet Grabber"].firstMatch
        if !sources.isHittable, grabber.exists {
            grabber.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
                .press(forDuration: 0.1, thenDragTo: app.windows.firstMatch.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.05)))
        }
        var swipes = 0
        while !sources.isHittable && swipes < 10 { app.swipeUp(); swipes += 1 }
        XCTAssertTrue(sources.waitForExistence(timeout: 5), "No Sources in Settings")
        sources.tap()
        XCTAssertTrue(app.navigationBars["Sources"].waitForExistence(timeout: 10), "Sources didn't open")
    }

    @MainActor
    func testASuggestionConnectsAndMoreToConnectOpens() {
        let app = launch()
        openSources(app)

        // Suggested comes first, with why June thinks you could use it.
        XCTAssertTrue(app.staticTexts["SUGGESTED"].waitForExistence(timeout: 10), "No Suggested section")
        XCTAssertTrue(app.staticTexts["You get Notebook invites by mail"].exists, "No reason for Notebook")
        XCTAssertTrue(app.staticTexts["You asked about your task list twice"].exists, "No reason for Tasklist")
        let connect = app.buttons["Connect Notebook"]
        XCTAssertTrue(connect.exists, "No Connect for Notebook")
        XCTAssertFalse(app.buttons["Disconnect Notebook"].exists)

        // One tap, and it is connected.
        connect.tap()
        XCTAssertTrue(app.buttons["Disconnect Notebook"].waitForExistence(timeout: 10), "Notebook did not connect")
        XCTAssertFalse(app.buttons["Connect Notebook"].exists, "Connect stayed after connecting")
        XCTAssertFalse(app.staticTexts["You get Notebook invites by mail"].exists, "The suggestion stayed after connecting")
        XCTAssertTrue(app.staticTexts["CONNECTED"].exists, "No Connected section")
        XCTAssertTrue(app.buttons["Disconnect Cloud Drive"].exists, "The sample's connected connector is missing")
        XCTAssertTrue(app.buttons["Connect Tasklist"].exists, "The other suggestion went away")

        // More to Connect: everything the server knows, each with what it does.
        let more = app.buttons["moreToConnect"].firstMatch
        if !more.isHittable { app.swipeUp() }
        XCTAssertTrue(more.waitForExistence(timeout: 5), "No More to Connect")
        more.tap()
        XCTAssertTrue(app.navigationBars["More to connect"].waitForExistence(timeout: 10), "More to Connect didn't open")
        XCTAssertTrue(app.staticTexts["Read channels and draft replies"].waitForExistence(timeout: 5), "No line for what Team Chat does")
        XCTAssertTrue(app.staticTexts["Save and find articles"].exists)
        XCTAssertTrue(app.buttons["Connect Team Chat"].exists)
        XCTAssertTrue(app.buttons["Disconnect Notebook"].exists, "The list doesn't show Notebook as connected")

        app.buttons["Connect Reading List"].tap()
        XCTAssertTrue(app.buttons["Disconnect Reading List"].waitForExistence(timeout: 10), "Reading List did not connect from the list")
        app.buttons["Done"].firstMatch.tap()
        XCTAssertTrue(app.navigationBars["Sources"].waitForExistence(timeout: 5), "Done didn't go back to Sources")
        XCTAssertTrue(app.buttons["Disconnect Reading List"].waitForExistence(timeout: 5), "Sources doesn't show what the list connected")
    }

    @MainActor
    func testDisconnectAsksFirst() {
        let app = launch()
        openSources(app)
        let disconnect = app.buttons["Disconnect Cloud Drive"]
        XCTAssertTrue(disconnect.waitForExistence(timeout: 10), "No Disconnect for the connected sample")
        disconnect.tap()
        XCTAssertTrue(app.alerts["Disconnect Cloud Drive?"].waitForExistence(timeout: 5), "Disconnect didn't ask first")
        app.alerts.buttons["Cancel"].tap()
        XCTAssertTrue(app.buttons["Disconnect Cloud Drive"].exists, "Cancel disconnected it anyway")

        app.buttons["Disconnect Cloud Drive"].tap()
        XCTAssertTrue(app.alerts["Disconnect Cloud Drive?"].waitForExistence(timeout: 5))
        app.alerts.buttons["Disconnect"].tap()
        let gone = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: app.buttons["Disconnect Cloud Drive"])
        XCTAssertEqual(XCTWaiter.wait(for: [gone], timeout: 10), .completed, "It stayed connected")
    }

    @MainActor
    func testTheTodayCardConnects() {
        let app = launch()
        let title = app.staticTexts["Connect Notebook?"]
        XCTAssertTrue(title.waitForExistence(timeout: 15), "No suggestion on Today")
        for _ in 0..<6 where !title.isHittable { app.swipeUp() }
        let connect = app.buttons["Connect"].firstMatch
        XCTAssertTrue(connect.waitForExistence(timeout: 5), "No Connect on the card")
        XCTAssertTrue(app.buttons["Not now"].firstMatch.exists, "No Not now on the card")
        connect.tap()
        // The sample connects at once, and the card says so.
        XCTAssertTrue(app.staticTexts["Notebook is connected"].waitForExistence(timeout: 10), "The card didn't change")

        openSources(app)
        XCTAssertTrue(app.buttons["Disconnect Notebook"].waitForExistence(timeout: 10), "Notebook isn't connected in Sources")
    }

    /// Connecting is for a card's own button or Sources: `june://connect/<id>` from outside the app is dropped.
    @MainActor
    func testAConnectLinkFromOutsideDoesNothing() {
        let app = launch(["-JunePairLink", "june://connect/con_tasklist"])
        XCTAssertTrue(app.buttons["Settings"].firstMatch.waitForExistence(timeout: 15))
        openSources(app)
        XCTAssertTrue(app.buttons["Connect Tasklist"].waitForExistence(timeout: 10), "No Connect for Tasklist")
        XCTAssertFalse(app.buttons["Disconnect Tasklist"].waitForExistence(timeout: 5), "A link from outside connected Tasklist")
        XCTAssertTrue(app.buttons["Connect Notebook"].exists, "The link connected something else")
    }
}
