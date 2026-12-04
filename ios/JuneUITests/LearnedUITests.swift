import XCTest

/// Learned in sample mode: the night's bot check shows under its note, and only for nights that have one.
final class LearnedUITests: XCTestCase {

    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor
    func testWritingStyleCanBeHiddenAndFixed() {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES", "-JuneTab", "learned"]
        app.launch()

        let score = app.staticTexts["nightDraftEditScore"]
        XCTAssertTrue(score.waitForExistence(timeout: 15))
        XCTAssertEqual(score.label, "You changed about 12% of each draft · 3 drafts approved")
        app.buttons["Night of Nov 28"].tap()
        XCTAssertFalse(score.exists)
        app.buttons["How you write"].tap()
        XCTAssertTrue(app.staticTexts["Draft edits · Nov 29"].waitForExistence(timeout: 10))

        let text = "Lead with the point and keep the rest short."
        let hide = app.buttons["Hide: \(text)"]
        XCTAssertTrue(hide.waitForExistence(timeout: 5))
        hide.tap()
        XCTAssertTrue(app.staticTexts["Hidden"].waitForExistence(timeout: 5))
        XCTAssertFalse(hide.isEnabled)

        app.buttons["Fix: \(text)"].tap()
        let alert = app.alerts["Fix writing style"]
        XCTAssertTrue(alert.waitForExistence(timeout: 5))
        XCTAssertTrue(alert.staticTexts["Write a replacement for \"\(text)\"."].exists)
        let field = alert.textFields.firstMatch
        field.tap()
        field.typeText("Start with the answer.")
        alert.buttons["Save"].tap()
        XCTAssertTrue(app.staticTexts["Start with the answer."].waitForExistence(timeout: 5))
        XCTAssertTrue(app.staticTexts["Fixed"].exists)
    }

    @MainActor
    func testANightShowsHowOftenJuneSoundedLikeABot() {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES", "-JuneTab", "learned"]
        app.launch()

        // The latest night with changes (Nov 29) opens first.
        let voice = app.staticTexts["nightVoice"]
        XCTAssertTrue(voice.waitForExistence(timeout: 15), "No bot check on Nov 29")
        XCTAssertEqual(voice.label, "3 of 120 things June wrote sounded like a bot, and she rewrote 3 · 1 of 20 test answers did")

        app.buttons["Night of Nov 28"].tap()
        XCTAssertTrue(voice.waitForExistence(timeout: 5))
        XCTAssertEqual(voice.label, "Never sounded like a bot · 86 checked")

        app.buttons["Night of Nov 27"].tap()
        let gone = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: voice)
        XCTAssertEqual(XCTWaiter.wait(for: [gone], timeout: 5), .completed, "Nov 27 has no bot check")
    }

    /// At the largest text size the line about the changes has the whole width with "How you write" under it, instead of the two
    /// squeezing each other (issue 689).
    @MainActor
    func testAtTheLargestSizeTheButtonIsUnderTheLineAboutTheChanges() {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES", "-JuneTab", "learned",
                               "-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL"]
        app.launch()
        let button = app.buttons["How you write"]
        XCTAssertTrue(button.waitForExistence(timeout: 15), "No How you write")
        let line = app.staticTexts.matching(NSPredicate(format: "label ENDSWITH 'changes' OR label ENDSWITH 'change'")).firstMatch
        XCTAssertTrue(line.waitForExistence(timeout: 5), "No line about the changes")
        XCTAssertLessThanOrEqual(line.frame.maxY, button.frame.minY + 1, "The button is beside the line, not under it")
        XCTAssertGreaterThan(line.frame.width, app.windows.firstMatch.frame.width / 2, "The line is squeezed to \(line.frame.width) pt")
    }
}
