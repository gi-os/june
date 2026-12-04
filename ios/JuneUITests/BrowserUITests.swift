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
        XCTAssertEqual(app.staticTexts["browserNote"].label, "example.com is checking for a person")
        XCTAssertEqual(app.staticTexts["browserNoteDetail"].label, "Solve the check on example.com")
        XCTAssertEqual(app.buttons["browserHandBack"].label, "Let June continue")

        image.tap()
        XCTAssertTrue(state.waitForLabel("You have it", timeout: 5), "A tap didn't take the browser")
        XCTAssertEqual(app.staticTexts["browserNote"].label, "example.com is checking for a person", "What June asked should stay while you have it")
        XCTAssertEqual(app.buttons["browserHandBack"].label, "Let June continue", "The one button should not change its words")

        app.buttons["browserHandBack"].tap()
        XCTAssertTrue(app.staticTexts["browserBannerState"].waitForLabel("June is carrying on", timeout: 5), "No line that June goes on")
        XCTAssertTrue(state.waitForLabel("June is browsing", timeout: 5), "Hand back didn't give it back")
        XCTAssertFalse(app.buttons["browserHandBack"].exists, "Hand back should hide while June works")
    }

    /// A tap on June's notification, the person check, and giving the browser back: the whole hand-off, with no server.
    /// The notification is the one the server sends, read and routed as a real tap is (`-JuneNotificationTap`).
    @MainActor
    func testNotificationToTheLiveViewAndHandBack() {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES",
                               "-JuneTab", "today", "-serverURL", "", "-JuneNotificationTap", "browser"]
        app.launch()

        // One tap: the live view is up, with the page and what June needs.
        let image = app.images["browserFrame"].firstMatch
        XCTAssertTrue(image.waitForExistence(timeout: 20), "The notification didn't open the browser")
        let banner = app.staticTexts["browserBannerState"]
        XCTAssertTrue(banner.waitForLabel("June needs you", timeout: 10), "No banner")
        XCTAssertEqual(app.staticTexts["browserNote"].label, "example.com is checking for a person")
        XCTAssertEqual(app.staticTexts["browserSite"].label, "Site example.com", "Whose page it is should show")
        XCTAssertFalse(app.staticTexts["browserDone"].exists, "Nothing is done yet")
        let button = app.buttons["browserHandBack"]
        XCTAssertEqual(button.label, "Let June continue")

        // The box is small on a phone: a tap on it only lands if it lands where the finger is.
        let page = image.frame
        let scale = min(page.width / 1280, page.height / 800)
        let origin = CGPoint(x: (page.width - 1280 * scale) / 2, y: (page.height - 800 * scale) / 2)
        let box = CGVector(dx: (origin.x + 412 * scale) / page.width, dy: (origin.y + 420 * scale) / page.height)
        image.coordinate(withNormalizedOffset: box).tap()
        XCTAssertTrue(app.staticTexts["browserTitle"].waitForLabel("Checkout, verified", timeout: 5), "The tap didn't land on the box")
        XCTAssertTrue(banner.waitForLabel("You have it", timeout: 5))
        XCTAssertEqual(app.staticTexts["browserNote"].label, "example.com is checking for a person")
        XCTAssertEqual(app.staticTexts["browserSite"].label, "Site example.com", "The site stays while you have it")
        // The box is ticked: the server says the check is gone, and the banner says it looks done.
        XCTAssertTrue(app.staticTexts["browserDone"].waitForLabel("The check looks done", timeout: 5), "No word that it looks done")

        // Giving it back: the line says June goes on, and it goes by itself a few seconds later.
        button.tap()
        XCTAssertTrue(banner.waitForLabel("June is carrying on", timeout: 5), "No line that June goes on")
        XCTAssertFalse(app.buttons["browserHandBack"].exists)
        XCTAssertTrue(app.staticTexts["browserState"].waitForLabel("June is browsing", timeout: 5))
        XCTAssertTrue(banner.waitForNonExistence(timeout: 15), "The line should go by itself")
    }

    /// A slider check, with no server: press and hold on the handle, drag it across, let go.
    @MainActor
    func testHoldAndDragSlidesTheSlider() {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES",
                               "-JuneTab", "today", "-serverURL", "", "-JuneNotificationTap", "browser", "-JuneCheck", "slider"]
        app.launch()
        let image = app.images["browserFrame"].firstMatch
        XCTAssertTrue(image.waitForExistence(timeout: 20), "The notification didn't open the browser")
        XCTAssertEqual(app.staticTexts["browserHint"].label, "To slide something, press and hold, then drag.")

        // Page pixels to the screen: the page fits the element at one scale, centered.
        let page = image.frame
        let scale = min(page.width / 1280, page.height / 800)
        let origin = CGPoint(x: (page.width - 1280 * scale) / 2, y: (page.height - 800 * scale) / 2)
        func spot(_ x: CGFloat, _ y: CGFloat) -> XCUICoordinate {
            image.coordinate(withNormalizedOffset: CGVector(dx: (origin.x + x * scale) / page.width,
                                                            dy: (origin.y + y * scale) / page.height))
        }
        // The handle starts at the left end of the track (page pixels 384 to 448); the track ends at 904.
        spot(416, 424).press(forDuration: 0.7, thenDragTo: spot(890, 424))
        XCTAssertTrue(app.staticTexts["browserTitle"].waitForLabel("Checkout, verified", timeout: 10), "The handle didn't go across")
        XCTAssertTrue(app.staticTexts["browserDone"].waitForLabel("The check looks done", timeout: 5))
        XCTAssertTrue(app.staticTexts["browserBannerState"].waitForLabel("You have it", timeout: 5))
    }

    /// A finger resting on the paper beside the page presses nothing, as a tap there does nothing: the browser stays June's.
    @MainActor
    func testAHoldBesideThePagePressesNothing() {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES",
                               "-JuneTab", "today", "-serverURL", "", "-JuneNotificationTap", "browser", "-JuneCheck", "slider"]
        app.launch()
        let image = app.images["browserFrame"].firstMatch
        XCTAssertTrue(image.waitForExistence(timeout: 20), "The notification didn't open the browser")
        let state = app.staticTexts["browserBannerState"]
        XCTAssertTrue(state.waitForLabel("June needs you", timeout: 10))

        // The page fits the element at one scale, centered: on a phone held upright there is paper above and below it.
        let page = image.frame
        let scale = min(page.width / 1280, page.height / 800)
        let paper = (page.height - 800 * scale) / 2
        XCTAssertGreaterThan(paper, 40, "No paper beside the page to press on")
        image.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: (paper / 2) / page.height)).press(forDuration: 1.2)
        // A press on the page itself takes the browser (the slider test). Here nothing is pressed, so nothing is taken.
        Thread.sleep(forTimeInterval: 1.5)
        XCTAssertEqual(state.label, "June needs you", "A hold beside the page took the browser")
    }

    /// Turning the phone must not start the live view over: the connection, what June asked and the page stay.
    @MainActor
    func testTurningThePhoneKeepsWhereYouAre() {
        addTeardownBlock { XCUIDevice.shared.orientation = .portrait }
        XCUIDevice.shared.orientation = .portrait
        let app = launch()
        app.open(URL(string: "june://browser")!)
        let state = app.staticTexts["browserState"]
        XCTAssertTrue(state.waitForLabel("June needs you", timeout: 10))
        app.images["browserFrame"].firstMatch.tap()   // ticks the box, and takes the browser
        XCTAssertTrue(state.waitForLabel("You have it", timeout: 5))
        XCTAssertTrue(app.staticTexts["browserTitle"].waitForLabel("Checkout, verified", timeout: 5))

        XCUIDevice.shared.orientation = .landscapeLeft
        XCTAssertTrue(app.images["browserFrame"].firstMatch.waitForExistence(timeout: 10))
        Thread.sleep(forTimeInterval: 2)   // a restart needs a moment to show itself
        XCTAssertEqual(app.staticTexts["browserState"].label, "You have it", "Turning the phone started it over")
        XCTAssertEqual(app.staticTexts["browserTitle"].label, "Checkout, verified")
        XCTAssertEqual(app.staticTexts["browserNote"].label, "example.com is checking for a person")

        XCUIDevice.shared.orientation = .portrait
        XCTAssertTrue(app.images["browserFrame"].firstMatch.waitForExistence(timeout: 10))
        Thread.sleep(forTimeInterval: 2)
        XCTAssertEqual(app.staticTexts["browserState"].label, "You have it")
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

    /// Dragging down on the page scrolls the page; it must not take the sheet with it.
    @MainActor
    func testDraggingDownOnThePageKeepsTheSheetOpen() {
        let app = launch()
        app.open(URL(string: "june://browser")!)
        let image = app.images["browserFrame"].firstMatch
        XCTAssertTrue(image.waitForExistence(timeout: 10), "No browser image")
        let state = app.staticTexts["browserState"]
        XCTAssertTrue(state.waitForLabel("June needs you", timeout: 10))
        image.swipeDown()
        XCTAssertTrue(state.waitForLabel("You have it", timeout: 5), "A drag down didn't reach the page")
        XCTAssertTrue(app.images["browserFrame"].firstMatch.exists, "The drag closed the sheet")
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
        // The address steps aside while you type into the page, and comes back with its draft.
        let field = app.textFields["browserText"]
        field.tap()
        field.typeText("x")
        app.buttons["browserSend"].tap()
        XCTAssertTrue(address.waitForExistence(timeout: 5), "The address should come back")
        XCTAssertEqual(address.value as? String, draft)
    }

    /// A page with a password field, reached while June waits on a person check, gets a plain warning that goes when the
    /// page does.
    @MainActor
    func testAPasswordPageGetsAWarning() {
        let app = launch()
        app.open(URL(string: "june://browser")!)
        XCTAssertTrue(app.staticTexts["browserState"].waitForLabel("June needs you", timeout: 10))
        XCTAssertFalse(app.staticTexts["browserCaution"].exists, "No warning yet")
        let address = app.textFields["browserAddress"]
        address.tap()
        address.typeText("\n")   // goes to the sample's other page
        let warning = app.staticTexts["browserCaution"]
        XCTAssertTrue(warning.waitForExistence(timeout: 10), "No warning")
        XCTAssertEqual(warning.label, "A person check never needs your password.")
        app.buttons["browserBack"].tap()
        XCTAssertTrue(warning.waitForNonExistence(timeout: 10), "The warning should go with the page")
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
