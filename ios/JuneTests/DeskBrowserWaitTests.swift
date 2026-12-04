import Foundation
import Testing
@testable import June

/// Contract 0.13: a Desk task that waits for you in June's browser says so, and until when.
@MainActor
struct DeskBrowserWaitTests {
    private func decode<T: Decodable>(_ type: T.Type, _ json: String) throws -> T {
        try JuneCoding.makeDecoder().decode(type, from: Data(json.utf8))
    }

    private let parked = #"{"id":"task_0042","title":"Book a table for Friday","agent_id":"local","status":"needs_you","updated_at":"2026-12-03T21:10:00-05:00","waiting_for":"browser","until":"2026-12-04T08:00:00-05:00"}"#

    @Test func aTaskSaysWhatItWaitsForAndUntilWhen() throws {
        let task = try decode(DeskTask.self, parked)
        #expect(task.waitsInBrowser)
        #expect(task.waitingFor == "browser")
        #expect(task.until == ISO8601DateFormatter().date(from: "2026-12-04T08:00:00-05:00"))
    }

    @Test func anOlderServerOrALaterOneReadsAsAPlainNeedsYou() throws {
        let older = try decode(DeskTask.self, #"{"id":"t","title":"x","agent_id":"local","status":"needs_you","updated_at":"2026-12-03T21:10:00-05:00"}"#)
        #expect(!older.waitsInBrowser && older.waitingFor == nil && older.until == nil)
        let later = try decode(DeskTask.self, #"{"id":"t","title":"x","agent_id":"local","status":"needs_you","updated_at":"2026-12-03T21:10:00-05:00","waiting_for":"something_new"}"#)
        #expect(!later.waitsInBrowser)
        // It only waits while it needs you.
        let done = try decode(DeskTask.self, #"{"id":"t","title":"x","agent_id":"local","status":"done","updated_at":"2026-12-03T21:10:00-05:00","waiting_for":"browser"}"#)
        #expect(!done.waitsInBrowser)
    }

    @Test func theStatusEventCarriesItToo() throws {
        let decoder = JuneCoding.makeDecoder()
        let waiting = HTTPJuneAPI.taskEvent(name: "status", data: Data(#"{"status":"needs_you","waiting_for":"browser","until":"2026-12-04T08:00:00-05:00"}"#.utf8), decoder: decoder)
        guard case .status(let status, let waitingFor, let until)? = waiting else { Issue.record("not a status event"); return }
        #expect(status == .needsYou && waitingFor == "browser")
        #expect(until == ISO8601DateFormatter().date(from: "2026-12-04T08:00:00-05:00"))
        // After you hand back the next one is plain `working`.
        let working = HTTPJuneAPI.taskEvent(name: "status", data: Data(#"{"status":"working"}"#.utf8), decoder: decoder)
        guard case .status(let next, let nextFor, let nextUntil)? = working else { Issue.record("not a status event"); return }
        #expect(next == .working && nextFor == nil && nextUntil == nil)
    }

    @Test func theClockSaysWhenItStops() throws {
        let utc = TimeZone(identifier: "UTC")!, us = Locale(identifier: "en_US")
        let calendar = Calendar(identifier: .gregorian)
        let stops = try #require(ISO8601DateFormatter().date(from: "2026-12-04T13:00:00Z"))
        func clock(from now: String) throws -> String {
            let at = try #require(ISO8601DateFormatter().date(from: now))
            // Some systems put a narrow no-break space before AM and PM.
            return DeskTask.clock(stops, now: at, calendar: calendar, locale: us, timeZone: utc)
                .replacingOccurrences(of: "\u{202F}", with: " ").replacingOccurrences(of: "\u{00A0}", with: " ")
        }
        #expect(try clock(from: "2026-12-04T09:00:00Z") == "1:00 PM")        // later today
        #expect(try clock(from: "2026-12-03T20:00:00Z") == "Fri 1:00 PM")    // tomorrow
        #expect(try clock(from: "2026-11-30T20:00:00Z") == "Fri 1:00 PM")    // another day
    }

    @Test func aParkedTaskGoesOnWhenYouHandTheBrowserBack() async throws {
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        let desk = DeskStore(app: app)
        await desk.load()
        // The sample Desk has one parked in the browser.
        let before = try #require(desk.task("task_waiting"))
        #expect(before.waitsInBrowser)
        let until = try #require(before.until)

        desk.apply(.status(.needsYou, waitingFor: "browser", until: until), to: "task_waiting")
        #expect(desk.thread("task_waiting").waitingFor == "browser")
        #expect(desk.thread("task_waiting").until == until)
        #expect(desk.task("task_waiting")?.waitsInBrowser == true)

        // You hand it back: `working`, with neither field.
        desk.apply(.status(.working), to: "task_waiting")
        #expect(desk.thread("task_waiting").status == .working)
        #expect(desk.thread("task_waiting").waitingFor == nil && desk.thread("task_waiting").until == nil)
        #expect(desk.task("task_waiting")?.waitsInBrowser == false)
        #expect(desk.task("task_waiting")?.until == nil)
        withExtendedLifetime(app) {}
    }

    @Test func theSampleTaskPlaysAsParked() async throws {
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        let desk = DeskStore(app: app)
        await desk.load()
        await desk.follow("task_waiting")   // the sample replays what it did, then waits
        let thread = desk.thread("task_waiting")
        #expect(thread.status == .needsYou && thread.waitingFor == "browser" && thread.until != nil)
        #expect(thread.items.count == 2)
        withExtendedLifetime(app) {}
    }
}
