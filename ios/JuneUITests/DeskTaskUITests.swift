import XCTest

/// A Desk task on the right page shows each step, reply and change once (sample data, wide layout).
final class DeskTaskUITests: XCTestCase {

    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor
    func testTheSampleTaskShowsEachLineOnce() {
        checkTheSampleTask(opening: ["-JuneTab", "desk"], thenTap: nil)
    }

    /// The way a person gets there: start on Today, then pick Desk. Every tab keeps its own right page alive, so this
    /// is where a task was read by two pages at once.
    @MainActor
    func testTheSampleTaskShowsEachLineOnceAfterPickingDesk() {
        checkTheSampleTask(opening: ["-JuneTab", "today"], thenTap: "Desk")
    }

    @MainActor
    private func checkTheSampleTask(opening: [String], thenTap tab: String?) {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES",
                               "-JuneWide", "YES", "-serverURL", ""] + opening
        app.launch()
        XCTAssertTrue(app.buttons["Days"].firstMatch.waitForExistence(timeout: 15), "No tabs")
        if let tab { app.buttons[tab].firstMatch.tap() }

        let row = app.buttons.containing(NSPredicate(format: "label CONTAINS 'Sort the camera roll'")).firstMatch
        XCTAssertTrue(row.waitForExistence(timeout: 15), "No sample task on Desk")
        row.tap()

        let reply = app.staticTexts["Done. I moved 12 photos to your Ideas album."]
        XCTAssertTrue(reply.waitForExistence(timeout: 15), "The task's reply never showed")
        // The reply comes after every step, so everything the stream said has arrived.
        for text in ["Read your notes about the task", "Looked for what needs to change", "Moved the photos",
                     "Done. I moved 12 photos to your Ideas album.", "Ideas album, from 31 photos to 43 photos"] {
            XCTAssertEqual(places(of: text, in: app).count, 1, "\"\(text)\" shows \(places(of: text, in: app).count) times")
        }
    }

    /// Where on the screen something with this text is. A line and the element around it share one place, so a line
    /// shown twice is two places.
    @MainActor
    private func places(of text: String, in app: XCUIApplication) -> Set<Int> {
        let matches = app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", text))
        var found = Set<Int>()
        for element in matches.allElementsBoundByIndex where element.exists && !element.frame.isEmpty {
            found.insert(Int((element.frame.minY / 4).rounded()))
        }
        return found
    }
}
