import XCTest

/// An app's background part and the nightly work are only listed in Jobs: no Pause, Run now or Delete, and a line that says where
/// they are looked after. A check-in keeps Pause.
final class JobsReadOnlyRowsUITests: XCTestCase {
    override func setUp() {
        continueAfterFailure = false
    }

    private func openJob(_ app: XCUIApplication, _ id: String) {
        let row = app.descendants(matching: .any)["job-\(id)"].firstMatch
        _ = row.waitForExistence(timeout: 10)
        // The list builds its rows as they scroll in, and the sheet may be half height.
        var swipes = 0
        while !(row.exists && row.isHittable) && swipes < 6 { app.swipeUp(); swipes += 1 }
        XCTAssertTrue(row.exists, "No row for \(id)")
        row.tap()
    }

    /// Settings > Jobs. Settings is a long list that builds its rows as they scroll in.
    @MainActor
    private func launchJobs() -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES",
                               "-JuneTab", "today", "-JuneNoGate", "YES"]
        app.launch()
        let gear = app.buttons["Settings"].firstMatch
        XCTAssertTrue(gear.waitForExistence(timeout: 15), "No Settings button on Today")
        gear.tap()
        XCTAssertTrue(app.navigationBars["Settings"].waitForExistence(timeout: 15), "Settings did not open")
        let jobs = app.descendants(matching: .any)["openJobs"].firstMatch
        // The sheet opens half height: pull it up so more rows are on screen.
        let grabber = app.buttons["Sheet Grabber"].firstMatch
        if !jobs.isHittable, grabber.exists {
            grabber.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
                .press(forDuration: 0.1, thenDragTo: app.windows.firstMatch.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.05)))
        }
        var swipes = 0
        while !jobs.isHittable && swipes < 10 { app.swipeUp(); swipes += 1 }
        XCTAssertTrue(jobs.waitForExistence(timeout: 5), "No Jobs in Settings")
        jobs.tap()
        XCTAssertTrue(app.navigationBars["Jobs"].waitForExistence(timeout: 10), "Jobs didn't open")
        return app
    }

    @MainActor
    func testAnAppRowAndTheNightlyRowHaveNoButtons() {
        let app = launchJobs()
        openJob(app, "job_library")
        XCTAssertTrue(app.descendants(matching: .any)["jobReadOnlyNote"].firstMatch.waitForExistence(timeout: 10), "No note on the app row")
        XCTAssertTrue(app.buttons["openJobApp"].exists, "No way to the app's page")
        for id in ["pauseJob", "runJob", "deleteJob"] { XCTAssertFalse(app.buttons[id].exists, "\(id) on an app row") }
        app.navigationBars.buttons.firstMatch.tap()
        XCTAssertTrue(app.navigationBars["Jobs"].waitForExistence(timeout: 10), "Did not go back to Jobs")
        openJob(app, "job_nightly")
        XCTAssertTrue(app.descendants(matching: .any)["jobReadOnlyNote"].firstMatch.waitForExistence(timeout: 10), "No note on the nightly row")
        for id in ["pauseJob", "runJob", "deleteJob", "openJobApp"] { XCTAssertFalse(app.buttons[id].exists, "\(id) on the nightly row") }
    }

    @MainActor
    func testACheckInKeepsPause() {
        let app = launchJobs()
        openJob(app, "job_checkin")
        XCTAssertTrue(app.buttons["pauseJob"].waitForExistence(timeout: 10), "No Pause on the check-in")
        XCTAssertFalse(app.buttons["deleteJob"].exists, "Delete on a check-in")
    }
}
