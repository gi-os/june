import XCTest

/// An app's background part and the nightly work are only listed in Jobs: no Pause, Run now or Delete, and a line that says where
/// they are looked after. A check-in keeps Pause.
final class JobsReadOnlyRowsUITests: XCTestCase {
    override func setUp() {
        continueAfterFailure = false
    }

    private func openJob(_ app: XCUIApplication, _ id: String) {
        let row = app.descendants(matching: .any)["job-\(id)"].firstMatch
        XCTAssertTrue(row.waitForExistence(timeout: 15), "No row for \(id)")
        row.tap()
    }

    @MainActor
    private func launchJobs() -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-useSampleData", "YES", "-JuneSkipDeviceAuth", "YES", "-JuneWelcomed", "YES",
                               "-JuneTab", "today", "-JuneNoGate", "YES", "-JuneOpenLink", "june://settings"]
        app.launch()
        let jobs = app.descendants(matching: .any)["openJobs"].firstMatch
        XCTAssertTrue(jobs.waitForExistence(timeout: 15), "No Jobs in Settings")
        jobs.tap()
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
