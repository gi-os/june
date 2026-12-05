import XCTest

/// The idea map on sample data: it zooms, a search goes to a page, a tap on a page shows its card, and Open opens the page.
final class IdeaMapUITests: XCTestCase {
    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor
    private func launch(_ arguments: [String] = []) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES", "-JuneTab", "map"] + arguments
        app.launch()
        return app
    }

    @MainActor
    private func element(_ app: XCUIApplication, _ id: String) -> XCUIElement {
        app.descendants(matching: .any)[id].firstMatch
    }

    /// The idea map, behind the switch when the launch didn't already go there.
    @MainActor
    private func ideaMap(_ app: XCUIApplication, file: StaticString = #filePath, line: UInt = #line) -> XCUIElement {
        let map = element(app, "idea-map")
        if !map.waitForExistence(timeout: 5) {
            let board = app.segmentedControls.buttons["Board"].firstMatch
            XCTAssertTrue(board.waitForExistence(timeout: 15), "No Board switch", file: file, line: line)
            board.tap()
        }
        XCTAssertTrue(map.waitForExistence(timeout: 15), "No idea map", file: file, line: line)
        // The pages arrive a moment after the map, and then drift into place.
        let ready = NSPredicate(format: "value CONTAINS 'zoom' AND NOT (value BEGINSWITH '0 pages')")
        XCTAssertEqual(XCTWaiter().wait(for: [XCTNSPredicateExpectation(predicate: ready, object: map)], timeout: 20), .completed,
                       "The idea map stayed empty", file: file, line: line)
        Thread.sleep(forTimeInterval: 1.2)
        return map
    }

    /// A toolbar button. On an iPad the tabs take the top bar's room and the screen's buttons sit behind More.
    @MainActor
    private func toolbar(_ app: XCUIApplication, _ label: String, file: StaticString = #filePath, line: UInt = #line) -> XCUIElement {
        let button = app.buttons[label].firstMatch
        if !button.waitForExistence(timeout: 3) {
            let more = app.buttons["More"].firstMatch
            if more.exists { more.tap() }
        }
        XCTAssertTrue(button.waitForExistence(timeout: 10), "No \(label) button", file: file, line: line)
        return button
    }

    /// The card's text is one element: "Mac mini, Wi-Fi drops overnight, home lab · 3 links".
    @MainActor
    private func words(_ app: XCUIApplication, _ start: String) -> XCUIElement {
        app.staticTexts.matching(NSPredicate(format: "label BEGINSWITH %@", start)).firstMatch
    }

    /// "60 pages, 6 groups. Pages, zoom 75%" gives 75.
    @MainActor
    private func zoom(_ map: XCUIElement) -> Int {
        let value = map.value as? String ?? ""
        guard let range = value.range(of: #"zoom (\d+)%"#, options: .regularExpression) else { return -1 }
        return Int(value[range].filter(\.isNumber)) ?? -1
    }

    @MainActor
    private func level(_ map: XCUIElement) -> String {
        let value = map.value as? String ?? ""
        return ["Groups", "Pages", "Close up"].first { value.contains(". \($0),") } ?? value
    }

    @MainActor
    private func keep(_ name: String) {
        let shot = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        shot.name = name
        shot.lifetime = .keepAlways
        add(shot)
    }

    /// A pinch zooms in and out, through the three levels: groups, pages, close up.
    @MainActor
    func testPinchZoomsThroughTheLevels() {
        let app = launch()
        let map = ideaMap(app)
        XCTAssertTrue((map.value as? String ?? "").hasPrefix("60 pages, 6 groups"), "Not the sample map: \(map.value ?? "")")
        let start = zoom(map)
        XCTAssertEqual(level(map), "Pages", "The sample map should open with its pages showing")
        keep("idea-map-2-pages")

        map.pinch(withScale: 3, velocity: 3)
        Thread.sleep(forTimeInterval: 0.6)
        let near = zoom(map)
        XCTAssertGreaterThan(near, start, "Pinching out didn't zoom in")
        XCTAssertEqual(level(map), "Close up")
        keep("idea-map-3-close")

        map.pinch(withScale: 0.2, velocity: -3)
        Thread.sleep(forTimeInterval: 0.4)
        map.pinch(withScale: 0.2, velocity: -3)
        Thread.sleep(forTimeInterval: 0.6)
        XCTAssertLessThan(zoom(map), start, "Pinching in didn't zoom out")
        XCTAssertEqual(level(map), "Groups")
        keep("idea-map-1-groups")

        // Show everything brings the first view back.
        toolbar(app, "Show everything").tap()
        Thread.sleep(forTimeInterval: 0.8)
        XCTAssertEqual(zoom(map), start)
    }

    /// A search goes to the page and shows its card; Open opens the page.
    @MainActor
    func testSearchGoesToAPageAndOpenOpensIt() {
        let app = launch()
        _ = ideaMap(app)
        let field = app.textFields["Find anything"].firstMatch
        XCTAssertTrue(field.waitForExistence(timeout: 10), "No search field")
        field.tap()
        field.typeText("mac mini\n")
        let card = element(app, "idea-card")
        XCTAssertTrue(card.waitForExistence(timeout: 10), "The search showed no card")
        XCTAssertTrue(words(app, "Mac mini, Wi-Fi drops overnight, home lab · 3 links").exists,
                      "The card doesn't say the page, its line, its group and its links")
        keep("idea-map-card")
        app.buttons["Open page Mac mini"].firstMatch.tap()
        XCTAssertTrue(app.staticTexts["Facts"].waitForExistence(timeout: 15), "The page didn't open")
    }

    /// A tap on a page shows its card, a tap on empty paper puts it away. The launch puts the page at a known spot.
    @MainActor
    func testATapOnAPageShowsItsCard() {
        let app = launch(["-JuneIdea", "pg_gpu_box"])
        let map = ideaMap(app)
        let card = element(app, "idea-card")
        XCTAssertTrue(card.waitForExistence(timeout: 10), "The launch showed no card")
        XCTAssertTrue(words(app, "Model server,").exists, "The card is for another page")
        app.buttons["Close"].firstMatch.tap()
        XCTAssertTrue(card.waitForNonExistence(timeout: 5), "Close left the card")

        // The page sits in the middle of the room above where a card goes (130 points at the bottom).
        let node = map.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0))
            .withOffset(CGVector(dx: 0, dy: (map.frame.height - 130) / 2))
        node.tap()
        XCTAssertTrue(card.waitForExistence(timeout: 5), "A tap on the page showed no card")
        XCTAssertTrue(words(app, "Model server,").exists, "The card is for another page")

        // A drag moves the map and keeps the card.
        map.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.3)).press(forDuration: 0.05, thenDragTo:
            map.coordinate(withNormalizedOffset: CGVector(dx: 0.2, dy: 0.2)))
        XCTAssertTrue(card.exists, "A drag put the card away")
        // The top left corner is empty paper (List and Show everything are in the right one).
        map.coordinate(withNormalizedOffset: CGVector(dx: 0.04, dy: 0.02)).tap()
        XCTAssertTrue(card.waitForNonExistence(timeout: 5), "A tap on empty paper left the card")
    }

    /// The list has every page under its group, and a row opens the page.
    @MainActor
    func testTheListOpensAPage() {
        let app = launch()
        _ = ideaMap(app)
        toolbar(app, "List").tap()
        XCTAssertTrue(app.navigationBars["Pages"].waitForExistence(timeout: 10), "No list")
        XCTAssertTrue(app.staticTexts["home lab · 11 pages"].firstMatch.waitForExistence(timeout: 5), "No group heading")
        let row = app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Router,'")).firstMatch
        XCTAssertTrue(row.waitForExistence(timeout: 5), "The page with the most links is not at the top")
        row.tap()
        XCTAssertTrue(app.staticTexts["Facts"].waitForExistence(timeout: 15), "The page didn't open")
    }

    /// 500 pages: the map opens on its groups, a link to a group zooms into it, and a search still finds a page.
    @MainActor
    func testFiveHundredPages() {
        let app = launch(["-JuneIdeaCount", "500"])
        let map = ideaMap(app)
        XCTAssertTrue((map.value as? String ?? "").hasPrefix("500 pages"), "Not the large map: \(map.value ?? "")")
        XCTAssertEqual(level(map), "Groups")
        let far = zoom(map)
        keep("idea-map-500-groups")

        // Opening a link can start the app again, on its places: `ideaMap` goes back to the idea map then.
        app.open(URL(string: "june://map/board_gen_0")!)
        Thread.sleep(forTimeInterval: 1.5)
        _ = ideaMap(app)
        XCTAssertGreaterThan(zoom(map), far, "The link didn't zoom into the group")
        XCTAssertNotEqual(level(map), "Groups")
        keep("idea-map-500-group")

        let started = Date()
        map.pinch(withScale: 2, velocity: 2)
        map.pinch(withScale: 0.5, velocity: -2)
        XCTAssertLessThan(Date().timeIntervalSince(started), 20, "Zooming 500 pages is slow")

        let field = app.textFields["Find anything"].firstMatch
        field.tap()
        field.typeText("Quiet harbor 1\n")
        XCTAssertTrue(element(app, "idea-card").waitForExistence(timeout: 10), "The search showed no card")
        XCTAssertTrue(words(app, "Quiet harbor 1,").exists, "The card is for another page")
        keep("idea-map-500-page")
    }
}
