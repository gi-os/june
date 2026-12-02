import XCTest

/// Learned in sample mode: the night's bot check shows under its note, and only for nights that have one.
final class LearnedUITests: XCTestCase {

    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor
    func testANightShowsHowOftenJuneSoundedLikeABot() {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES", "-JuneTab", "learned"]
        app.launch()

        // The latest night with changes (Nov 29) opens first.
        let voice = app.staticTexts["nightVoice"]
        XCTAssertTrue(voice.waitForExistence(timeout: 15), "No bot check on Nov 29")
        XCTAssertEqual(voice.label, "Sounded like a bot 3 of 120 times · 3 rewritten · 1 of 20 on the test set")

        app.buttons["Night of Nov 28"].tap()
        XCTAssertTrue(voice.waitForExistence(timeout: 5))
        XCTAssertEqual(voice.label, "Never sounded like a bot · 86 checked")

        app.buttons["Night of Nov 27"].tap()
        let gone = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: voice)
        XCTAssertEqual(XCTWaiter.wait(for: [gone], timeout: 5), .completed, "Nov 27 has no bot check")
    }
}
