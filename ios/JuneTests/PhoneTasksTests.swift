import Foundation
import Testing
@testable import June

/// A server that hands out a queue of phone tasks and keeps what the phone reported.
private final class FakeServer: PhoneTaskServer, @unchecked Sendable {
    struct Failure: Error {}
    private let lock = NSLock()
    private var queue: [PhoneTask]
    private var log: [(id: String, report: PhoneTaskReport)] = []
    private var failReports: Bool

    init(_ tasks: [PhoneTask], failReports: Bool = false) { queue = tasks; self.failReports = failReports }

    var reports: [(id: String, report: PhoneTaskReport)] { lock.withLock { log } }
    func setFailReports(_ value: Bool) { lock.withLock { failReports = value } }

    func phoneTasks() async throws -> [PhoneTask] { lock.withLock { queue } }

    /// Like the real server: a report that gets through takes the task off the queue.
    func reportPhoneTask(id: String, report: PhoneTaskReport) async throws {
        try lock.withLock {
            if failReports { throw Failure() }
            log.append((id, report))
            queue.removeAll { $0.id == id }
        }
    }
}

private actor Counter {
    private var count = 0
    func next() -> Int { count += 1; return count }
}

private func decode(_ json: String) throws -> [PhoneTask] {
    try JuneCoding.makeDecoder().decode(LossyList<PhoneTask>.self, from: Data(json.utf8)).elements
}

private func add(_ id: String, _ reminder: PhoneTask.Reminder) -> PhoneTask {
    PhoneTask(id: id, kind: .reminderAdd, createdAt: nil, reminder: reminder)
}

private func task(_ id: String, _ kind: PhoneTask.Kind, externalId: String) -> PhoneTask {
    PhoneTask(id: id, kind: kind, createdAt: nil, reminder: .init(externalId: externalId))
}

private func runner(_ store: MemoryReminderStore, ledger: PhoneTaskLedger = PhoneTaskLedger()) -> PhoneTaskRunner {
    PhoneTaskRunner(reminders: store, ledger: ledger)
}

/// New York in winter is UTC-5, so `2026-12-03T09:00:00-05:00` is 9 o'clock on the wall.
private var newYork: Calendar {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = TimeZone(identifier: "America/New_York")!
    calendar.locale = Locale(identifier: "en_US")
    return calendar
}

struct PhoneTaskDecodingTests {
    @Test func readsEveryKindWithItsFields() throws {
        let tasks = try decode("""
        [
          { "id": "ptk_1", "kind": "reminder_add", "created_at": "2026-12-02T08:00:00-05:00",
            "reminder": { "title": "Buy milk", "list": "Groceries", "due": "2026-12-03T09:00:00-05:00",
                          "notes": "Oat", "priority": "high" } },
          { "id": "ptk_2", "kind": "reminder_done", "created_at": "2026-12-02T08:01:00-05:00",
            "reminder": { "title": "Call", "external_id": "ABC-123" } },
          { "id": "ptk_3", "kind": "reminder_remove", "created_at": "2026-12-02T08:02:00-05:00",
            "reminder": { "title": "Call", "external_id": "DEF-456" } }
        ]
        """)
        #expect(tasks.map(\.kind) == [.reminderAdd, .reminderDone, .reminderRemove])
        let first = try #require(tasks.first?.reminder)
        #expect(first.title == "Buy milk" && first.list == "Groceries" && first.notes == "Oat")
        #expect(first.due == "2026-12-03T09:00:00-05:00" && first.priority == .high)
        #expect(tasks[1].reminder?.externalId == "ABC-123")
        #expect(tasks[0].createdAt != nil)
    }

    @Test func leavesOutWhatIsMissing() throws {
        let tasks = try decode(#"[{ "id": "ptk_1", "kind": "reminder_add", "created_at": "2026-12-02T08:00:00-05:00", "reminder": { "title": "Stretch" } }]"#)
        let reminder = try #require(tasks.first?.reminder)
        #expect(reminder.list == nil && reminder.due == nil && reminder.notes == nil && reminder.priority == nil)
    }

    @Test func aNewKindOrABrokenEntryDoesNotHideTheOthers() throws {
        let tasks = try decode("""
        [ { "id": "ptk_1", "kind": "reminder_snooze", "created_at": "2026-12-02T08:00:00-05:00" },
          { "kind": "reminder_add" },
          { "id": "ptk_2", "kind": "reminder_add", "created_at": "2026-12-02T08:00:00-05:00", "reminder": { "title": "Stretch" } } ]
        """)
        #expect(tasks.map(\.id) == ["ptk_1", "ptk_2"])
        #expect(tasks[0].kind == .unknown)
    }

    @Test func reportsGoOutInSnakeCase() throws {
        let data = try JuneCoding.makeEncoder().encode(PhoneTaskReport(status: .done, externalId: "ABC"))
        let text = String(decoding: data, as: UTF8.self)
        #expect(text.contains("\"external_id\":\"ABC\"") && text.contains("\"status\":\"done\"") && !text.contains("error"))
    }

    @Test func aSilentPushForTasks() {
        #expect(PhoneTasks.wants(["june": ["tasks": true], "aps": ["content-available": 1]]))
        #expect(!PhoneTasks.wants(["june": ["tasks": false]]))
        #expect(!PhoneTasks.wants(["june": ["card_id": "card_1"]]))
        #expect(!PhoneTasks.wants([:]))
    }
}

struct DueDateTests {
    @Test func readsADayAndAMoment() throws {
        #expect(ReminderDue.parse("2026-12-03") == .day(year: 2026, month: 12, day: 3))
        let moment = try #require(ReminderDue.parse("2026-12-03T09:00:00-05:00"))
        #expect(moment.hasTime)
        #expect(moment.date() == Date(timeIntervalSince1970: 1_796_306_400))   // 14:00 UTC
        #expect(ReminderDue.parse("2026-12-03T09:00:00.250-05:00")?.hasTime == true)
        #expect(ReminderDue.parse("tomorrow") == nil && ReminderDue.parse("2026-13-40") == nil)
    }

    @Test func aDayHasNoTimeForEventKit() {
        let parts = ReminderDue.day(year: 2026, month: 12, day: 3).components(in: newYork)
        #expect(parts.year == 2026 && parts.month == 12 && parts.day == 3)
        #expect(parts.hour == nil && parts.minute == nil)
    }

    @Test func aDayStaysTheSameDayOnAnotherCalendar() throws {
        var buddhist = Calendar(identifier: .buddhist)
        buddhist.timeZone = TimeZone(identifier: "America/New_York")!
        let day = ReminderDue.day(year: 2026, month: 12, day: 3)
        // Written as Gregorian numbers, and read back to the same day, so it is never "overdue" by 543 years.
        #expect(day.components(in: buddhist).year == 2026)
        #expect(day.date(in: buddhist) == day.date(in: newYork))
        // EventKit may hand over the day in the phone's own calendar (2569 is 2026).
        let theirs = DateComponents(calendar: buddhist, year: 2569, month: 12, day: 3)
        #expect(ReminderDue(components: theirs, calendar: buddhist) == day)
        let overdue = [ReminderItem(id: "a", title: "A", listID: "l", list: "L", due: day)]
        let before = try #require(newYork.date(from: DateComponents(year: 2026, month: 12, day: 2, hour: 12)))
        #expect(overdue.shown(for: .today, now: before, calendar: buddhist).isEmpty)
    }

    @Test func aMomentKeepsItsHourOnThePhonesClock() throws {
        let due = try #require(ReminderDue.parse("2026-12-03T09:00:00-05:00"))
        let parts = due.components(in: newYork)
        #expect(parts.hour == 9 && parts.minute == 0 && parts.day == 3)
        // In another time zone the same moment is another hour.
        var paris = newYork
        paris.timeZone = TimeZone(identifier: "Europe/Paris")!
        #expect(due.components(in: paris).hour == 15)
        // And EventKit's components come back as the same due date.
        #expect(ReminderDue(components: parts, calendar: newYork) == due)
    }

    @Test func prioritiesUseEventKitsNumbers() {
        #expect(ReminderPriority.high.eventKitValue == 1 && ReminderPriority.medium.eventKitValue == 5
                && ReminderPriority.low.eventKitValue == 9 && ReminderPriority.none.eventKitValue == 0)
        for p in ReminderPriority.allCases { #expect(ReminderPriority(eventKitValue: p.eventKitValue) == p) }
    }

    @Test func dueText() throws {
        let now = try #require(ISO8601DateFormatter().date(from: "2026-12-02T12:00:00-05:00"))
        let cal = newYork
        #expect(ReminderDueText.text(.day(year: 2026, month: 12, day: 2), now: now, calendar: cal) == "Today")
        #expect(ReminderDueText.text(.day(year: 2026, month: 12, day: 3), now: now, calendar: cal) == "Tomorrow")
        #expect(ReminderDueText.text(.day(year: 2026, month: 12, day: 1), now: now, calendar: cal) == "Yesterday")
        #expect(ReminderDueText.text(.day(year: 2026, month: 12, day: 7), now: now, calendar: cal) == "Mon, Dec 7")
        let nine = try #require(ReminderDue.parse("2026-12-03T09:00:00-05:00"))
        // iOS puts a narrow no-break space before AM and PM.
        #expect(ReminderDueText.text(nine, now: now, calendar: cal).replacingOccurrences(of: "\u{202F}", with: " ") == "Tomorrow, 9:00 AM")
        #expect(ReminderDueText.isOverdue(.day(year: 2026, month: 12, day: 1), now: now, calendar: cal))
        #expect(!ReminderDueText.isOverdue(.day(year: 2026, month: 12, day: 2), now: now, calendar: cal))
    }
}

struct ReminderAddTests {
    @Test func addsToTheNamedListWithDueNotesAndPriority() async throws {
        let store = MemoryReminderStore(lists: ["Reminders", "Groceries"])
        let server = FakeServer([add("ptk_1", .init(title: "Buy milk", list: "groceries", due: "2026-12-03T09:00:00-05:00",
                                                    notes: "Oat", priority: .high))])
        let outcome = await runner(store).run(server: server)

        #expect(outcome == PhoneTaskOutcome(done: 1, failed: 0, skipped: 0, changedReminders: true))
        let items = try await store.openReminders()
        let item = try #require(items.first)
        #expect(items.count == 1 && item.title == "Buy milk" && item.list == "Groceries")   // the list that was there, not a new one
        #expect(try await store.lists().count == 2)
        #expect(item.notes == "Oat" && item.priority == .high)
        #expect(item.due == ReminderDue.parse("2026-12-03T09:00:00-05:00"))
        #expect(server.reports.count == 1 && server.reports[0].id == "ptk_1")
        #expect(server.reports[0].report == PhoneTaskReport(status: .done, externalId: item.id))
    }

    @Test func makesTheListWhenItIsMissing() async throws {
        let store = MemoryReminderStore(lists: ["Reminders"])
        let server = FakeServer([add("ptk_1", .init(title: "Sunscreen", list: "Trip to Lisbon"))])
        _ = await runner(store).run(server: server)

        #expect(try await store.lists().map(\.title) == ["Reminders", "Trip to Lisbon"])
        #expect(try await store.openReminders().first?.list == "Trip to Lisbon")
        #expect(server.reports.first?.report.status == .done)
    }

    @Test func usesTheDefaultListWithoutOne() async throws {
        let store = MemoryReminderStore(lists: ["Reminders", "Groceries"])
        _ = await runner(store).run(server: FakeServer([add("ptk_1", .init(title: "Stretch"))]))
        #expect(try await store.openReminders().first?.list == "Reminders")

        let empty = MemoryReminderStore()
        _ = await runner(empty).run(server: FakeServer([add("ptk_2", .init(title: "Stretch", list: "  "))]))
        #expect(try await empty.openReminders().first?.list == "Reminders")   // made, since there was none
    }

    @Test func aDayDueIsAllDayAndAMomentHasATime() async throws {
        let store = MemoryReminderStore(lists: ["Reminders"])
        let server = FakeServer([add("ptk_1", .init(title: "Pay rent", due: "2026-12-03")),
                                 add("ptk_2", .init(title: "Call Sam", due: "2026-12-03T09:00:00-05:00"))])
        _ = await runner(store).run(server: server)
        let items = try await store.openReminders()
        #expect(items[0].due == .day(year: 2026, month: 12, day: 3))
        #expect(items[1].due?.hasTime == true)
    }

    @Test func aTaskWithoutATitleOrWithABadDateFailsWithAReason() async throws {
        let store = MemoryReminderStore(lists: ["Reminders"])
        let server = FakeServer([add("ptk_1", .init(title: "  ")), add("ptk_2", .init(title: "Call", due: "next week"))])
        let outcome = await runner(store).run(server: server)
        #expect(outcome.failed == 2 && !outcome.changedReminders)
        #expect(try await store.openReminders().isEmpty)
        #expect(server.reports.map(\.report.status) == [.failed, .failed])
        #expect(server.reports.allSatisfy { $0.report.error?.isEmpty == false })
    }
}

struct ReminderDoneTests {
    private func store() -> MemoryReminderStore {
        MemoryReminderStore(lists: ["Reminders"], items: [
            ReminderItem(id: "ABC-123", title: "Call the dentist", listID: "list_reminders", list: "Reminders"),
            ReminderItem(id: "DEF-456", title: "Renew passport", listID: "list_reminders", list: "Reminders")
        ])
    }

    @Test func marksTheReminderDoneAndLeavesTheOthers() async throws {
        let store = store()
        let server = FakeServer([task("ptk_1", .reminderDone, externalId: "ABC-123")])
        let outcome = await runner(store).run(server: server)
        #expect(outcome.done == 1 && outcome.changedReminders)
        #expect(try await store.reminder(id: "ABC-123")?.isCompleted == true)
        #expect(try await store.reminder(id: "DEF-456")?.isCompleted == false)
        #expect(server.reports.first?.report == PhoneTaskReport(status: .done, externalId: "ABC-123"))
    }

    @Test func takesTheIdTheWayIngestSendsIt() async throws {
        let store = store()
        let server = FakeServer([task("ptk_1", .reminderDone, externalId: "reminder:DEF-456")])
        _ = await runner(store).run(server: server)
        #expect(try await store.reminder(id: "DEF-456")?.isCompleted == true)
        #expect(server.reports.first?.report.externalId == "DEF-456")
    }

    @Test func aMissingReminderFailsWithAReason() async throws {
        let server = FakeServer([task("ptk_1", .reminderDone, externalId: "NOPE")])
        let outcome = await runner(store()).run(server: server)
        #expect(outcome.failed == 1 && !outcome.changedReminders)
        #expect(server.reports.first?.report.status == .failed)
        #expect(server.reports.first?.report.error == "Could not find that reminder.")
    }

    @Test func doneTwiceIsFine() async throws {
        let store = store()
        let ledger = PhoneTaskLedger()
        let first = FakeServer([task("ptk_1", .reminderDone, externalId: "ABC-123")])
        _ = await runner(store, ledger: ledger).run(server: first)
        // The same reminder again, as another task (done in Reminders already).
        let second = FakeServer([task("ptk_2", .reminderDone, externalId: "ABC-123")])
        _ = await runner(store, ledger: ledger).run(server: second)
        #expect(second.reports.first?.report.status == .done)
        #expect(try await store.reminder(id: "ABC-123")?.isCompleted == true)
    }
}

struct ReminderRemoveTests {
    @Test func removesWhatJuneAddedAndNothingElse() async throws {
        let store = MemoryReminderStore(lists: ["Reminders"], items: [
            ReminderItem(id: "MINE-1", title: "Your own reminder", listID: "list_reminders", list: "Reminders")])
        let ledger = PhoneTaskLedger()
        let added = FakeServer([add("ptk_1", .init(title: "June's reminder"))])
        _ = await runner(store, ledger: ledger).run(server: added)
        let juneID = try #require(added.reports.first?.report.externalId)

        let server = FakeServer([task("ptk_2", .reminderRemove, externalId: "MINE-1"),
                                 task("ptk_3", .reminderRemove, externalId: juneID)])
        let outcome = await runner(store, ledger: ledger).run(server: server)

        #expect(outcome.done == 1 && outcome.failed == 1)
        #expect(try await store.reminder(id: "MINE-1") != nil)            // yours stays
        #expect(try await store.reminder(id: juneID) == nil)               // hers goes
        #expect(server.reports[0].report.status == .failed)
        #expect(server.reports[0].report.error == "June did not add that reminder.")
        #expect(server.reports[1].report.status == .done)
    }

    @Test func removingWhatIsAlreadyGoneIsFine() async throws {
        let store = MemoryReminderStore(lists: ["Reminders"])
        let ledger = PhoneTaskLedger()
        let added = FakeServer([add("ptk_1", .init(title: "June's reminder"))])
        _ = await runner(store, ledger: ledger).run(server: added)
        let juneID = try #require(added.reports.first?.report.externalId)
        _ = try await store.remove(id: juneID)   // you deleted it in Reminders

        let server = FakeServer([task("ptk_2", .reminderRemove, externalId: juneID)])
        _ = await runner(store, ledger: ledger).run(server: server)
        #expect(server.reports.first?.report.status == .done)
    }

    @Test func juneNeverRemovesWhatItDidNotAddEvenAfterARestart() async throws {
        // A new ledger knows nothing: nothing is June's.
        let store = MemoryReminderStore(lists: ["Reminders"], items: [
            ReminderItem(id: "MINE-1", title: "Yours", listID: "list_reminders", list: "Reminders")])
        let server = FakeServer([task("ptk_1", .reminderRemove, externalId: "reminder:MINE-1")])
        _ = await runner(store).run(server: server)
        #expect(try await store.reminder(id: "MINE-1") != nil)
    }
}

struct SampleRemindersCalendarTests {
    @Test func theSampleWaterBillIsInTodayOnABuddhistCalendarPhone() async throws {
        var buddhist = Calendar(identifier: .buddhist)
        buddhist.timeZone = TimeZone(identifier: "America/New_York")!
        let now = try #require(newYork.date(from: DateComponents(year: 2026, month: 12, day: 3, hour: 12)))
        let store = MemoryReminderStore.sample(now: now, calendar: buddhist)
        let today = try await store.allReminders().shown(for: .today, now: now, calendar: buddhist)
        #expect(today.contains { $0.title == "Pay the water bill" })
    }
}

struct PhoneTaskOwnershipTests {
    private func done(_ id: String) -> PhoneTaskReport { PhoneTaskReport(status: .done, externalId: id) }

    @Test func whatJuneAddedStaysHersAfterManyNewerTasks() {
        let ledger = PhoneTaskLedger()
        ledger.record("ptk_old", kind: .reminderAdd, report: done("OLD-1"))
        for n in 0..<350 { ledger.record("ptk_\(n)", kind: .reminderDone, report: done("X-\(n)"), at: Date().addingTimeInterval(Double(n + 1))) }
        #expect(ledger.entry(for: "ptk_old") == nil)       // the report is forgotten
        #expect(ledger.juneAdded("OLD-1"))                 // the ownership is not
        #expect(!ledger.juneAdded("MINE-1"))
    }

    @Test func aRemovalEndsTheOwnership() {
        let ledger = PhoneTaskLedger()
        ledger.record("ptk_1", kind: .reminderAdd, report: done("R-1"))
        ledger.record("ptk_2", kind: .reminderRemove, report: done("R-1"))
        #expect(!ledger.juneAdded("R-1"))
    }

    @Test func aRemovedReminderStaysUnownedAfterARestart() {
        let key = "test.ledger.\(UUID().uuidString)"
        defer { UserDefaults.standard.removeObject(forKey: key); UserDefaults.standard.removeObject(forKey: key + ".owned") }
        let first = PhoneTaskLedger(key: key)
        first.record("ptk_1", kind: .reminderAdd, report: done("R-1"), at: Date(timeIntervalSince1970: 100))
        first.record("ptk_2", kind: .reminderRemove, report: done("R-1"), at: Date(timeIntervalSince1970: 200))
        #expect(!PhoneTaskLedger(key: key).juneAdded("R-1"))   // the add report is still there, but so is the removal
        // The same when nothing was saved apart yet (a ledger from before ownership had its own key).
        UserDefaults.standard.removeObject(forKey: key + ".owned")
        #expect(!PhoneTaskLedger(key: key).juneAdded("R-1"))
    }

    @Test func ownershipSurvivesARestart() {
        let key = "test.ledger.\(UUID().uuidString)"
        defer { UserDefaults.standard.removeObject(forKey: key); UserDefaults.standard.removeObject(forKey: key + ".owned") }
        PhoneTaskLedger(key: key).record("ptk_1", kind: .reminderAdd, report: done("R-1"))
        #expect(PhoneTaskLedger(key: key).juneAdded("R-1"))
    }
}

struct PhoneTaskSafetyTests {
    @Test func aServerSwitchedAwayFromStopsTheRun() async throws {
        let store = MemoryReminderStore(lists: ["Reminders"])
        let server = FakeServer([add("ptk_1", .init(title: "One")), add("ptk_2", .init(title: "Two"))])
        let calls = Counter()
        // Three checks pass (batch, after the read, first task), then the user switches servers.
        let outcome = await runner(store).run(server: server, stillCurrent: { await calls.next() <= 3 })
        #expect(outcome.done == 1)
        #expect(server.reports.count == 1)
        #expect(try await store.allReminders().count == 1)
    }

    @Test func aServerAlreadySwitchedAwayFromTouchesNothing() async throws {
        let store = MemoryReminderStore(lists: ["Reminders"])
        let server = FakeServer([add("ptk_1", .init(title: "One"))])
        let outcome = await runner(store).run(server: server, stillCurrent: { false })
        #expect(outcome == PhoneTaskOutcome())
        #expect(try await store.allReminders().isEmpty)
    }

    @Test func theSameTaskTwiceAddsOneReminder() async throws {
        let store = MemoryReminderStore(lists: ["Reminders"])
        let ledger = PhoneTaskLedger()
        // The report doesn't get through the first time, so the server hands the task out again.
        let server = FakeServer([add("ptk_1", .init(title: "Buy milk"))], failReports: true)
        let phone = runner(store, ledger: ledger)

        _ = await phone.run(server: server)
        #expect(server.reports.isEmpty)
        server.setFailReports(false)
        let outcome = await phone.run(server: server)

        #expect(try await store.openReminders().count == 1)
        #expect(server.reports.count == 1)
        let id = try #require(try await store.openReminders().first?.id)
        #expect(server.reports[0].report == PhoneTaskReport(status: .done, externalId: id))
        #expect(outcome.done == 1 && !outcome.changedReminders)   // nothing new on the phone the second time
    }

    @Test func aLedgerKeptOnThePhoneRemembersAcrossRuns() async throws {
        let key = "PhoneTasksTests.ledger"
        defer { UserDefaults.standard.removeObject(forKey: key) }
        let store = MemoryReminderStore(lists: ["Reminders"])
        let server = FakeServer([add("ptk_1", .init(title: "Buy milk"))], failReports: true)
        _ = await runner(store, ledger: PhoneTaskLedger(key: key)).run(server: server)

        server.setFailReports(false)
        _ = await runner(store, ledger: PhoneTaskLedger(key: key)).run(server: server)   // a new launch
        #expect(try await store.openReminders().count == 1)
        #expect(server.reports.count == 1)
    }

    @Test func twoRunsAtOnceDoTheTaskOnce() async throws {
        let store = MemoryReminderStore(lists: ["Reminders"])
        let server = FakeServer([add("ptk_1", .init(title: "Buy milk"))])
        let phone = runner(store)
        async let a = phone.run(server: server)
        async let b = phone.run(server: server)
        _ = await (a, b)
        #expect(try await store.openReminders().count == 1)
        #expect(server.reports.count == 1)
    }

    @Test func tasksRunOldestFirstAndOneFailureDoesNotStopTheRest() async throws {
        let store = MemoryReminderStore(lists: ["Reminders"])
        let server = FakeServer([task("ptk_1", .reminderDone, externalId: "NOPE"), add("ptk_2", .init(title: "Stretch"))])
        let outcome = await runner(store).run(server: server)
        #expect(outcome.failed == 1 && outcome.done == 1)
        #expect(server.reports.map(\.id) == ["ptk_1", "ptk_2"])
    }

    @Test func aKindItDoesNotKnowIsLeftForANewerApp() async throws {
        let store = MemoryReminderStore(lists: ["Reminders"])
        let server = FakeServer([PhoneTask(id: "ptk_1", kind: .unknown, createdAt: nil, reminder: nil)])
        let outcome = await runner(store).run(server: server)
        #expect(outcome == PhoneTaskOutcome())
        #expect(server.reports.isEmpty)
    }

    @Test func noAccessFailsTheTasksWithAReason() async throws {
        let store = MemoryReminderStore(lists: ["Reminders"], access: .denied)
        let server = FakeServer([add("ptk_1", .init(title: "Buy milk"))])
        let outcome = await runner(store).run(server: server)
        #expect(outcome.failed == 1 && !outcome.changedReminders)
        #expect(server.reports.first?.report == PhoneTaskReport(status: .failed, error: "Reminders access is off."))
    }

    @Test func accessNotAskedYetIsAskedForOnScreenAndLeftAloneInTheBackground() async throws {
        let store = MemoryReminderStore(lists: ["Reminders"], access: .notAsked)
        let server = FakeServer([add("ptk_1", .init(title: "Buy milk"))])

        let background = await runner(store).run(server: server, canAskForAccess: false)
        #expect(background.skipped == 1 && server.reports.isEmpty)
        #expect(await store.access() == .notAsked)

        let foreground = await runner(store).run(server: server, canAskForAccess: true)
        #expect(foreground.done == 1)
        #expect(await store.access() == .granted)
        #expect(try await store.openReminders().count == 1)
    }

    @Test func aServerWithoutTheRouteIsFine() async {
        struct Gone: PhoneTaskServer {
            func phoneTasks() async throws -> [PhoneTask] { throw JuneAPIError.server(status: 404, code: "not_found", message: "Not found") }
            func reportPhoneTask(id: String, report: PhoneTaskReport) async throws {}
        }
        let outcome = await runner(MemoryReminderStore()).run(server: Gone())
        #expect(outcome == PhoneTaskOutcome())
    }
}

struct ReminderFilterTests {
    private let now = ISO8601DateFormatter().date(from: "2026-12-02T12:00:00-05:00")!
    private func item(_ id: String, list: String = "Reminders", due: String? = nil, done: Bool = false) -> ReminderItem {
        ReminderItem(id: id, title: id, listID: "list_" + list.lowercased(), list: list,
                     due: due.flatMap(ReminderDue.parse), isCompleted: done)
    }

    private var items: [ReminderItem] {
        [item("none"),
         item("tomorrow", due: "2026-12-03"),
         item("overdue", due: "2026-12-01"),
         item("today-late", due: "2026-12-02T18:00:00-05:00"),
         item("today", list: "Home", due: "2026-12-02"),
         item("finished", due: "2026-12-02", done: true),
         item("groceries", list: "Groceries")]
    }

    @Test func todayHoldsWhatIsDueTodayOrOverdue() {
        let ids = items.shown(for: .today, now: now, calendar: newYork).map(\.id)
        #expect(ids == ["overdue", "today", "today-late"])
    }

    @Test func scheduledHoldsEverythingWithADueDateSoonestFirst() {
        let ids = items.shown(for: .scheduled, now: now, calendar: newYork).map(\.id)
        #expect(ids == ["overdue", "today", "today-late", "tomorrow"])
    }

    @Test func aListHoldsItsOwnOpenRemindersWithDueOnesFirst() {
        let ids = items.shown(for: .list("list_reminders"), now: now, calendar: newYork).map(\.id)
        #expect(ids == ["overdue", "today-late", "tomorrow", "none"])
        #expect(items.shown(for: .list("list_groceries"), now: now, calendar: newYork).map(\.id) == ["groceries"])
        #expect(items.shown(for: .list("list_nowhere"), now: now, calendar: newYork).isEmpty)
    }
}

struct ReminderIngestTests {
    @Test func aTickedReminderGoesToIngestAsDone() {
        let due = ReminderDue.day(year: 2026, month: 12, day: 2)
        let item = ReminderItem(id: "ABC-123", title: "Call the dentist", listID: "list_reminders", list: "Reminders",
                                due: due, notes: "Ask about Friday", isCompleted: true)
        let ingest = item.ingestItem(calendar: newYork)
        #expect(ingest.id == "reminder:ABC-123" && ingest.kind == .reminder)
        #expect(ingest.title == "Call the dentist" && ingest.text == "Ask about Friday")
        #expect(ingest.data?["done"] == .bool(true) && ingest.data?["due"] == .bool(true))
        #expect(ingest.at == due.date(in: newYork))
    }

    @Test func withoutADueDateItIsWhenItLastChanged() {
        let changed = Date(timeIntervalSince1970: 1_796_000_000)
        let item = ReminderItem(id: "X", title: "Stretch", listID: "l", list: "Reminders", changedAt: changed)
        let ingest = item.ingestItem()
        #expect(ingest.at == changed && ingest.data?["due"] == nil && ingest.data?["done"] == .bool(false))
    }

    @Test func theReaderKeepsOpenRemindersAndRecentFinishedOnes() async throws {
        let now = Date.now
        let store = MemoryReminderStore(lists: ["Reminders"], items: [
            ReminderItem(id: "open-old", title: "Open", listID: "l", list: "Reminders", changedAt: now.addingTimeInterval(-400 * 86_400)),
            ReminderItem(id: "done-old", title: "Old", listID: "l", list: "Reminders", isCompleted: true,
                         changedAt: now.addingTimeInterval(-200 * 86_400)),
            ReminderItem(id: "done-new", title: "New", listID: "l", list: "Reminders", isCompleted: true,
                         changedAt: now.addingTimeInterval(-5 * 86_400))])
        let ids = try await RemindersReader.items(from: store).map(\.id)
        #expect(ids == ["reminder:open-old", "reminder:done-new"])
    }

    @Test func idsGoBackAndForth() {
        #expect(ReminderID.ingestID("ABC") == "reminder:ABC" && ReminderID.ingestID("reminder:ABC") == "reminder:ABC")
        #expect(ReminderID.normalize(" reminder:ABC ") == "ABC" && ReminderID.normalize("ABC") == "ABC")
    }
}

@MainActor
struct RemindersScreenTests {
    /// The screen holds the app without owning it, so the test keeps the app alive.
    @MainActor private final class Fixture {
        let app: AppStore
        let screen: RemindersStore
        let store: MemoryReminderStore

        init(_ store: MemoryReminderStore) {
            let suite = "RemindersScreenTests"
            let defaults = UserDefaults(suiteName: suite)!
            defaults.removePersistentDomain(forName: suite)
            app = AppStore(defaults: defaults)
            screen = RemindersStore(app: app, backend: { _ in store })
            self.store = store
        }
    }

    private func sampleItems() -> [ReminderItem] {
        [ReminderItem(id: "A", title: "Call", listID: "list_reminders", list: "Reminders", due: .day(year: 2000, month: 1, day: 1)),
         ReminderItem(id: "B", title: "Plants", listID: "list_home", list: "Home")]
    }

    @Test func readsTheListsAndOpenReminders() async {
        let f = Fixture(MemoryReminderStore(lists: ["Reminders", "Home"], items: sampleItems()))
        await f.screen.load()
        #expect(f.screen.hasLoaded && f.screen.lists.map(\.title) == ["Reminders", "Home"])
        #expect(f.screen.open.count == 2)
        #expect(f.screen.remaining(.today) == 1)            // the one overdue
        #expect(f.screen.remaining(.list("list_home")) == 1)
    }

    @Test func tickingCompletesItAtOnceAndKeepsItOnScreenChecked() async throws {
        let f = Fixture(MemoryReminderStore(lists: ["Reminders", "Home"], items: sampleItems()))
        await f.screen.load()
        let call = try #require(f.screen.open.first { $0.id == "A" })

        await f.screen.complete(call)

        #expect(try await f.store.reminder(id: "A")?.isCompleted == true)
        #expect(f.screen.isTicked(call) && f.screen.errorMessage == nil)
        #expect(f.screen.remaining(.today) == 0)            // it no longer counts
        #expect(f.screen.shown(.today).map(\.id) == ["A"])  // but stays until the next read
        await f.screen.load()
        #expect(f.screen.open.map(\.id) == ["B"])
    }

    @Test func aReminderDeletedMeanwhileJustLeaves() async throws {
        let f = Fixture(MemoryReminderStore(lists: ["Reminders", "Home"], items: sampleItems()))
        await f.screen.load()
        let call = try #require(f.screen.open.first { $0.id == "A" })
        _ = try await f.store.remove(id: "A")
        await f.screen.complete(call)
        #expect(f.screen.open.map(\.id) == ["B"] && f.screen.errorMessage == nil)
    }

    @Test func noAccessShowsTheReasonInsteadOfLists() async {
        let f = Fixture(MemoryReminderStore(lists: ["Reminders"], items: sampleItems(), access: .denied))
        await f.screen.load()
        #expect(f.screen.access == .denied && f.screen.open.isEmpty && f.screen.hasLoaded)
    }

    @Test func allowingAccessAsksAndThenReads() async {
        let f = Fixture(MemoryReminderStore(lists: ["Reminders", "Home"], items: sampleItems(), access: .notAsked))
        await f.screen.load()
        #expect(f.screen.access == .notAsked)
        await f.screen.allowAccess()
        #expect(f.screen.access == .granted && f.screen.open.count == 2)
    }
}

@MainActor
struct SampleReminderCardTests {
    @Test func doneOnTheCardQueuesATaskThatTheSampleStoreDoes() async throws {
        let api = MockJuneAPI()
        let card = try #require(try await api.today().cards.first { $0.id == "card_reminder_water" })
        #expect(card.kind == .reminder && card.actions.first?.label == "Done" && card.actions.first?.kind == .server)
        let externalID = try #require(card.sources.first { $0.kind == .task }?.id)

        _ = try await api.cardAction(cardId: card.id, actionId: card.actions[0].id)
        #expect(try await api.today().cards.contains { $0.id == card.id } == false)

        let queued = try await api.phoneTasks().first { $0.kind == .reminderDone && $0.reminder?.externalId == externalID }
        #expect(queued != nil)

        let store = MemoryReminderStore.sample()
        _ = await runner(store).run(server: api)
        #expect(try await store.reminder(id: externalID)?.isCompleted == true)
        #expect(try await api.phoneTasks().isEmpty)
    }

    @Test func theSampleQueueAddsToTheSampleLists() async throws {
        let store = MemoryReminderStore.sample()
        let fake = FakeServer([add("ptk_a", .init(title: "Oat milk", list: "Groceries"))])
        _ = await runner(store).run(server: fake)
        let milk = try #require(try await store.openReminders().first { $0.title == "Oat milk" })
        #expect(milk.list == "Groceries")
        #expect(try await store.lists().map(\.title) == ["Reminders", "Groceries", "Home"])
    }
}

/// Reminders and Apps are both sheets on a phone, and the newest link wins whichever one is open.
@MainActor
struct RemindersLinkTests {
    private func makeApp() -> AppStore {
        let app = AppStore(defaults: UserDefaults(suiteName: "RemindersLinkTests-\(UUID().uuidString)")!)
        app.showWelcome = false
        return app
    }

    @Test func anAppsLinkOpensOverReminders() {
        let app = makeApp()
        #expect(!app.isWide)
        app.open(URL(string: "june://reminders")!)
        #expect(app.remindersRoute && app.detail == .reminders)
        app.open(URL(string: "june://apps/app_budget")!)
        #expect(!app.remindersRoute)
        #expect(app.appsRoute == AppsRoute(app: "app_budget"))
        #expect(app.detail == .apps(AppsRoute(app: "app_budget")))
    }

    @Test func aRemindersLinkOpensOverApps() {
        let app = makeApp()
        app.open(URL(string: "june://apps/app_budget")!)
        #expect(app.appsRoute == AppsRoute(app: "app_budget"))
        app.open(URL(string: "june://reminders")!)
        #expect(app.appsRoute == nil)
        #expect(app.remindersRoute && app.detail == .reminders)
    }

    @Test func closingRemindersShowsNothingBehindIt() {
        let app = makeApp()
        app.open(URL(string: "june://reminders")!)
        app.closeDetail()
        #expect(!app.remindersRoute && app.detail == nil)
    }
}

/// `june://reminders` is on the list of links the app follows, and takes nothing extra.
struct RemindersDeepLinkTests {
    private func parse(_ text: String, from origin: DeepLink.Origin = .server) -> DeepLink? {
        URL(string: text).flatMap { DeepLink.parse($0, from: origin) }
    }

    @Test func theRemindersLinkOpensTheScreen() {
        #expect(parse("june://reminders") == .reminders)
        #expect(parse("june://reminders", from: .outside) == .reminders)
    }

    @Test func extraPartsAreDropped() {
        #expect(parse("june://reminders/today") == nil)
        #expect(parse("june://reminders?list=Home") == nil)
        #expect(parse("june://reminders#x") == nil)
    }

    @Test func aLinkActionFollowsIt() async {
        let suite = "RemindersDeepLinkTests-\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        await MainActor.run {
            let app = AppStore(defaults: defaults)
            app.showWelcome = false
            app.perform(Action(id: "act_r", label: "Reminders", kind: .link, target: "june://reminders"))
            #expect(app.remindersRoute)
        }
    }
}
