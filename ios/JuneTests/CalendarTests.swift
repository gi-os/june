import Foundation
import Testing
@testable import June

/// A server that hands out a queue of phone tasks and keeps what the phone reported.
private final class CalendarFakeServer: PhoneTaskServer, @unchecked Sendable {
    private let lock = NSLock()
    private var queue: [PhoneTask]
    private var log: [(id: String, report: PhoneTaskReport)] = []
    private var retired: [String] = []

    init(_ tasks: [PhoneTask]) { queue = tasks }
    var retiredKeys: [String] { lock.withLock { retired } }
    func retireCalendarEvents(keys: [String]) async { lock.withLock { retired += keys } }
    var reports: [(id: String, report: PhoneTaskReport)] { lock.withLock { log } }
    func phoneTasks() async throws -> [PhoneTask] { lock.withLock { queue } }
    func reportPhoneTask(id: String, report: PhoneTaskReport) async throws {
        lock.withLock { log.append((id, report)); queue.removeAll { $0.id == id } }
    }
}

private func decode(_ json: String) throws -> [PhoneTask] {
    try JuneCoding.makeDecoder().decode(LossyList<PhoneTask>.self, from: Data(json.utf8)).elements
}

private func eventTask(_ id: String, _ kind: PhoneTask.Kind, _ event: PhoneTask.Event) -> PhoneTask {
    PhoneTask(id: id, kind: kind, createdAt: nil, event: event)
}

private func lunch(_ extra: (inout PhoneTask.Event) -> Void = { _ in }) -> PhoneTask.Event {
    var e = PhoneTask.Event(title: "Lunch with Avery", startsAt: "2026-12-04T12:30:00-05:00", endsAt: "2026-12-04T13:30:00-05:00",
                            calendar: "Home", location: "Fig & Olive", alerts: [15])
    extra(&e)
    return e
}

private func runner(_ calendar: MemoryCalendarStore, reminders: MemoryReminderStore = MemoryReminderStore(lists: ["Reminders"])) -> PhoneTaskRunner {
    PhoneTaskRunner(reminders: reminders, ledger: PhoneTaskLedger(), calendar: calendar)
}

struct CalendarTaskDecodingTests {
    @Test func readsEveryCalendarKindAndItsFields() throws {
        let tasks = try decode("""
        [ { "id": "ptk_1", "kind": "event_add", "created_at": "2026-12-03T08:00:00-05:00",
            "event": { "title": "Lunch with Avery", "starts_at": "2026-12-04T12:30:00-05:00", "ends_at": "2026-12-04T13:30:00-05:00",
                       "calendar": "Home", "location": "Fig & Olive", "notes": "Bring the book", "url": "https://example.com/menu",
                       "alerts": [15, 60] } },
          { "id": "ptk_2", "kind": "event_change", "event": { "external_id": "ABC-1", "location": "The park" } },
          { "id": "ptk_3", "kind": "event_remove", "event": { "external_id": "ABC-1" } },
          { "id": "ptk_4", "kind": "event_teleport", "event": {} },
          { "id": "ptk_5", "kind": "reminder_add", "reminder": { "title": "Milk" } } ]
        """)
        #expect(tasks.map(\.kind) == [.eventAdd, .eventChange, .eventRemove, .unknown, .reminderAdd])
        let add = try #require(tasks[0].event)
        #expect(add.title == "Lunch with Avery" && add.alerts == [15, 60] && add.calendar == "Home" && add.url == "https://example.com/menu")
        #expect(tasks[1].event?.externalId == "ABC-1" && tasks[1].event?.title == nil)
        #expect(tasks[0].kind.isCalendar && !tasks[4].kind.isCalendar)
    }

    @Test func aTaskWithAnEventTheAppCannotReadStillComesThrough() throws {
        let tasks = try decode(#"[ { "id": "ptk_1", "kind": "event_add", "event": { "title": 5 } }, { "id": "ptk_2", "kind": "event_add", "event": { "title": "ok" } } ]"#)
        #expect(tasks.map(\.id) == ["ptk_2"])      // the unreadable one is dropped, the other is kept
    }

    @Test func eventIdsGoBackAndForth() {
        #expect(EventID.normalize("ABC-123") == "ABC-123")
        #expect(EventID.normalize("event:ABC-123:1796306400.0") == "ABC-123")
        #expect(EventID.normalize("event:ABC-123") == "ABC-123")
        #expect(EventID.normalize("  event:ABC-123:1796306400  ") == "ABC-123")
    }

    @Test func anIngestIdKeepsTheOccurrenceItNames() {
        let parsed = EventID.parse("event:ABC-123:1796306400.0")
        #expect(parsed.id == "ABC-123" && parsed.occurrence == Date(timeIntervalSince1970: 1_796_306_400))
        #expect(EventID.parse("ABC-123").occurrence == nil && EventID.parse("event:ABC-123").occurrence == nil)
        #expect(EventID.matches(nil, start: .now))
        #expect(EventID.matches(Date(timeIntervalSince1970: 100), start: Date(timeIntervalSince1970: 100.4)))
        #expect(!EventID.matches(Date(timeIntervalSince1970: 100), start: Date(timeIntervalSince1970: 100 + 7 * 86_400)))
    }

    @Test func aNewEventNeedsATitleAndTimesThatReadAndOrder() {
        func result(_ edit: (inout PhoneTask.Event) -> Void) -> Result<NewEvent, CalendarStoreError> { lunch(edit).newEvent() }
        guard case .success(let new) = result({ _ in }) else { Issue.record("a good event should read"); return }
        #expect(new.title == "Lunch with Avery" && new.alerts == [15] && !new.allDay && new.end.timeIntervalSince(new.start) == 3600)
        #expect(result { $0.title = "  " } == .failure(.failed("The event has no title.")))
        #expect(result { $0.startsAt = "soon" } == .failure(.failed("Could not read the start time.")))
        #expect(result { $0.endsAt = nil } == .failure(.failed("Could not read the end time.")))
        #expect(result { $0.endsAt = $0.startsAt } == .failure(.failed("Could not read the end time.")))     // ends when it starts
    }

    @Test func aDayIsLocalMidnightForAnAllDayEvent() {
        let result = lunch { $0.startsAt = "2026-12-24"; $0.endsAt = "2026-12-26"; $0.allDay = true }.newEvent()
        guard case .success(let new) = result else { Issue.record("an all-day event should read"); return }
        #expect(new.allDay)
        #expect(Calendar.current.component(.hour, from: new.start) == 0 && Calendar.current.component(.hour, from: new.end) == 0)
        #expect(Calendar.current.dateComponents([.day], from: new.start, to: new.end).day == 2)
    }

    @Test func theErrorsAreTheContractsWords() {
        #expect(CalendarStoreError.noCalendar.report == "no_calendar" && CalendarStoreError.readOnly.report == "read_only")
        #expect(CalendarStoreError.denied.report == "Calendar access is off.")
    }
}

struct CalendarWriteTests {
    @Test func addsToTheNamedCalendarWithItsAlertsAndNoGuests() async throws {
        let calendar = MemoryCalendarStore(calendars: [.init(title: "Home"), .init(title: "Work")])
        let server = CalendarFakeServer([eventTask("ptk_1", .eventAdd, lunch { $0.calendar = "work" })])
        let outcome = await runner(calendar).run(server: server)
        #expect(outcome.done == 1 && outcome.changedEvents && !outcome.changedReminders)
        let reported = try #require(server.reports.first?.report)
        #expect(reported.status == .done)
        let madeID = try #require(reported.externalId)
        let event = try #require(try await calendar.event(id: madeID))
        #expect(event.calendar == "Work" && event.title == "Lunch with Avery" && event.alerts == [15] && event.location == "Fig & Olive")
        #expect(!event.hasGuests)
    }

    @Test func withoutACalendarItUsesTheDefault() async throws {
        let calendar = MemoryCalendarStore(calendars: [.init(title: "Home")])
        let server = CalendarFakeServer([eventTask("ptk_1", .eventAdd, lunch { $0.calendar = nil })])
        _ = await runner(calendar).run(server: server)
        #expect(try await calendar.allEvents().first?.calendar == "Home")
    }

    @Test func aCalendarThatDoesNotExistFailsAndNothingIsMade() async throws {
        let calendar = MemoryCalendarStore(calendars: [.init(title: "Home")])
        let server = CalendarFakeServer([eventTask("ptk_1", .eventAdd, lunch { $0.calendar = "Holidays" })])
        let outcome = await runner(calendar).run(server: server)
        #expect(outcome.failed == 1 && server.reports.first?.report.error == "no_calendar")
        #expect(await calendar.allEvents().isEmpty)
    }

    @Test func aCalendarThePhoneCannotChangeFailsReadOnly() async throws {
        let calendar = MemoryCalendarStore(calendars: [.init(title: "Birthdays", writable: false)])
        let server = CalendarFakeServer([eventTask("ptk_1", .eventAdd, lunch { $0.calendar = "Birthdays" })])
        _ = await runner(calendar).run(server: server)
        #expect(server.reports.first?.report.error == "read_only")
    }

    @Test func aBadEventFailsWithAReason() async throws {
        let calendar = MemoryCalendarStore()
        let server = CalendarFakeServer([eventTask("ptk_1", .eventAdd, lunch { $0.title = nil }),
                                         PhoneTask(id: "ptk_2", kind: .eventAdd, createdAt: nil, event: nil)])
        let outcome = await runner(calendar).run(server: server)
        #expect(outcome.failed == 2)
        #expect(server.reports.map { $0.report.error } == ["The event has no title.", "The task has no event."])
    }

    @Test func changesOnlyWhatChangedAndKeepsTheRest() async throws {
        let calendar = MemoryCalendarStore()
        let added = CalendarFakeServer([eventTask("ptk_1", .eventAdd, lunch())])
        _ = await runner(calendar).run(server: added)
        let id = try #require(added.reports.first?.report.externalId)
        let server = CalendarFakeServer([eventTask("ptk_2", .eventChange, .init(location: "The park", externalId: id))])
        let outcome = await runner(calendar).run(server: server)
        #expect(outcome.done == 1 && outcome.changedEvents)
        let event = try #require(try await calendar.event(id: id))
        #expect(event.location == "The park" && event.title == "Lunch with Avery" && event.alerts == [15])
    }

    @Test func movesAnEventToAnotherTime() async throws {
        let calendar = MemoryCalendarStore()
        let added = CalendarFakeServer([eventTask("ptk_1", .eventAdd, lunch())])
        _ = await runner(calendar).run(server: added)
        let id = try #require(added.reports.first?.report.externalId)
        let original = try #require(try await calendar.event(id: id))
        // The id the way /ingest sends it: the identifier and this event's start.
        let server = CalendarFakeServer([eventTask("ptk_2", .eventChange, .init(startsAt: "2026-12-04T13:00:00-05:00",
                                                                                 endsAt: "2026-12-04T14:00:00-05:00",
                                                                                 externalId: "event:\(id):\(original.start.timeIntervalSince1970)"))])
        _ = await runner(calendar).run(server: server)
        let event = try #require(try await calendar.event(id: id))
        #expect(event.end.timeIntervalSince(event.start) == 3600 && event.start == ReminderDue.parse("2026-12-04T13:00:00-05:00")?.date())
    }

    @Test func aChangeToAnEventThatIsGoneFails() async throws {
        let server = CalendarFakeServer([eventTask("ptk_1", .eventChange, .init(title: "New", externalId: "NOPE")),
                                         eventTask("ptk_2", .eventChange, .init(title: "New"))])
        _ = await runner(MemoryCalendarStore()).run(server: server)
        #expect(server.reports.map { $0.report.error } == ["Could not find that event.", "The task has no event."])
    }

    @Test func neverChangesOrRemovesAnEventWithOtherPeopleOnItOrInACalendarItCannotChange() async throws {
        let calendar = MemoryCalendarStore(calendars: [.init(title: "Home"), .init(title: "Shared", writable: false)])
        let start = Date(timeIntervalSince1970: 1_796_400_000)
        await calendar.seed(CalendarEvent(id: "GUESTS", title: "Team call", start: start, end: start.addingTimeInterval(1800), allDay: false,
                                          calendar: "Home", location: nil, notes: nil, url: nil, alerts: [], hasGuests: true, calendarWritable: true))
        await calendar.seed(CalendarEvent(id: "SHARED", title: "Rota", start: start, end: start.addingTimeInterval(1800), allDay: false,
                                          calendar: "Shared", location: nil, notes: nil, url: nil, alerts: [], hasGuests: false, calendarWritable: false))
        let server = CalendarFakeServer([eventTask("ptk_1", .eventChange, .init(title: "Renamed", externalId: "GUESTS")),
                                         eventTask("ptk_2", .eventRemove, .init(externalId: "GUESTS")),
                                         eventTask("ptk_3", .eventRemove, .init(externalId: "SHARED"))])
        let outcome = await runner(calendar).run(server: server)
        #expect(outcome.failed == 3 && server.reports.allSatisfy { $0.report.error == "read_only" })
        #expect(await calendar.allEvents().map(\.title) == ["Team call", "Rota"])
    }

    @Test func aTaskNamingOneOccurrenceNeverLandsOnAnother() async throws {
        let calendar = MemoryCalendarStore()
        let start = Date(timeIntervalSince1970: 1_796_400_000)
        await calendar.seed(CalendarEvent(id: "SERIES", title: "Yoga", start: start, end: start.addingTimeInterval(3600), allDay: false,
                                          calendar: "Home", location: nil, notes: nil, url: nil, alerts: [], hasGuests: false, calendarWritable: true,
                                          recurring: true))     // a series: another occurrence shares its identifier
        let nextWeek = start.timeIntervalSince1970 + 7 * 86_400
        let server = CalendarFakeServer([
            eventTask("ptk_1", .eventChange, .init(title: "Renamed", externalId: "event:SERIES:\(nextWeek)")),     // another occurrence
            eventTask("ptk_2", .eventRemove, .init(externalId: "event:SERIES:\(nextWeek)")),
            eventTask("ptk_3", .eventChange, .init(title: "Yoga, new room", externalId: "event:SERIES:\(start.timeIntervalSince1970)")),
        ])
        _ = await runner(calendar).run(server: server)
        #expect(server.reports.first { $0.id == "ptk_1" }?.report.error == "Could not find that event.")
        #expect(server.reports.first { $0.id == "ptk_2" }?.report.status == .done)          // that occurrence isn't there: nothing to remove
        #expect(server.reports.first { $0.id == "ptk_3" }?.report.status == .done)
        #expect(await calendar.allEvents().map(\.title) == ["Yoga, new room"])               // the one named changed; nothing else was touched
    }

    @Test func aMovedOrRemovedEventRetiresItsOldIngestKeyOnly() async throws {
        let calendar = MemoryCalendarStore()
        let start = Date(timeIntervalSince1970: 1_796_400_000)
        func event(_ id: String) -> CalendarEvent {
            CalendarEvent(id: id, title: id, start: start, end: start.addingTimeInterval(3600), allDay: false, calendar: "Home", location: nil,
                          notes: nil, url: nil, alerts: [], hasGuests: false, calendarWritable: true)
        }
        await calendar.seed(event("MOVE")); await calendar.seed(event("RENAME")); await calendar.seed(event("GONE"))
        let server = CalendarFakeServer([
            eventTask("ptk_1", .eventChange, .init(startsAt: "2026-12-04T13:00:00-05:00", endsAt: "2026-12-04T14:00:00-05:00", externalId: "MOVE")),
            eventTask("ptk_2", .eventChange, .init(title: "Renamed", externalId: "RENAME")),        // same start: same key, nothing to retire
            eventTask("ptk_3", .eventRemove, .init(externalId: "GONE")),
            eventTask("ptk_4", .eventRemove, .init(externalId: "GONE")),                              // already gone: nothing to retire again
        ])
        _ = await runner(calendar).run(server: server)
        #expect(server.retiredKeys == [EventID.ingestKey(id: "MOVE", start: start), EventID.ingestKey(id: "GONE", start: start)])
    }

    @Test func theIngestKeyIsTheOneTheReaderWrites() {
        let start = Date(timeIntervalSince1970: 1_796_400_000)
        #expect(EventID.ingestKey(id: "ABC", start: start) == "event:ABC:1796400000.0")
        let parsed = EventID.parse(EventID.ingestKey(id: "ABC", start: start))
        #expect(parsed.id == "ABC" && parsed.occurrence == start)
    }

    @Test func aOneOffEventMovedSinceIngestIsStillFoundByItsIdentifier() async throws {
        let calendar = MemoryCalendarStore()
        let oldStart = Date(timeIntervalSince1970: 1_796_400_000)
        let movedStart = oldStart.addingTimeInterval(3600)
        await calendar.seed(CalendarEvent(id: "ONEOFF", title: "Dentist", start: movedStart, end: movedStart.addingTimeInterval(1800), allDay: false,
                                          calendar: "Home", location: nil, notes: nil, url: nil, alerts: [], hasGuests: false, calendarWritable: true))
        let server = CalendarFakeServer([eventTask("ptk_1", .eventRemove, .init(externalId: "event:ONEOFF:\(oldStart.timeIntervalSince1970)"))])
        _ = await runner(calendar).run(server: server)
        #expect(server.reports.first?.report.status == .done)
        #expect(await calendar.allEvents().isEmpty)                      // it really went
    }

    @Test func aMissingOccurrenceOfARepeatingSeriesIsNeverReplacedByAnother() async throws {
        let calendar = MemoryCalendarStore()
        let start = Date(timeIntervalSince1970: 1_796_400_000)
        await calendar.seed(CalendarEvent(id: "SERIES", title: "Yoga", start: start, end: start.addingTimeInterval(3600), allDay: false,
                                          calendar: "Home", location: nil, notes: nil, url: nil, alerts: [], hasGuests: false, calendarWritable: true,
                                          recurring: true))
        let server = CalendarFakeServer([eventTask("ptk_1", .eventRemove, .init(externalId: "event:SERIES:\(start.timeIntervalSince1970 + 7 * 86_400)")),
                                         eventTask("ptk_2", .eventChange, .init(title: "x", externalId: "event:SERIES:\(start.timeIntervalSince1970 + 7 * 86_400)"))])
        _ = await runner(calendar).run(server: server)
        #expect(await calendar.allEvents().map(\.title) == ["Yoga"])      // untouched
        #expect(server.reports.first { $0.id == "ptk_2" }?.report.error == "Could not find that event.")
    }

    @Test func aProposalForThePhoneIsRecognized() {
        func proposal(_ kind: Proposal.Kind) -> Proposal { Proposal(id: "p", kind: kind, title: "t", summary: "", details: [], canUndo: false) }
        #expect(ActionsStore.isForThePhone(proposal(.calendar)) && ActionsStore.isForThePhone(proposal(.reminder)))
        #expect(!ActionsStore.isForThePhone(proposal(.email)) && !ActionsStore.isForThePhone(proposal(.order)))
    }

    @Test func removesAnEventAndAnEventAlreadyGoneIsFine() async throws {
        let calendar = MemoryCalendarStore()
        let added = CalendarFakeServer([eventTask("ptk_1", .eventAdd, lunch())])
        _ = await runner(calendar).run(server: added)
        let id = try #require(added.reports.first?.report.externalId)
        let server = CalendarFakeServer([eventTask("ptk_2", .eventRemove, .init(externalId: id)),
                                         eventTask("ptk_3", .eventRemove, .init(externalId: id))])
        let outcome = await runner(calendar).run(server: server)
        #expect(outcome.done == 2 && outcome.changedEvents)
        #expect(await calendar.allEvents().isEmpty)
    }

    @Test func theSameTaskTwiceAddsOneEvent() async throws {
        let calendar = MemoryCalendarStore()
        let server = CalendarFakeServer([eventTask("ptk_1", .eventAdd, lunch())])
        let phone = runner(calendar)
        _ = await phone.run(server: server)
        // The report didn't get through, so the server hands it out again: reported as it was, never done twice.
        let again = CalendarFakeServer([eventTask("ptk_1", .eventAdd, lunch())])
        _ = await phone.run(server: again)
        #expect(await calendar.allEvents().count == 1)
        #expect(again.reports.first?.report.externalId == server.reports.first?.report.externalId)
    }
}

struct CalendarAccessTests {
    @Test func noAccessFailsTheTaskWithAReason() async throws {
        let calendar = MemoryCalendarStore(access: .denied)
        let server = CalendarFakeServer([eventTask("ptk_1", .eventAdd, lunch())])
        let outcome = await runner(calendar).run(server: server)
        #expect(outcome.failed == 1 && server.reports.first?.report.error == "Calendar access is off.")
    }

    @Test func accessNotAskedYetIsAskedForOnScreenAndLeftAloneInTheBackground() async throws {
        let calendar = MemoryCalendarStore(access: .notAsked)
        let server = CalendarFakeServer([eventTask("ptk_1", .eventAdd, lunch())])
        let background = await runner(calendar).run(server: server, canAskForAccess: false)
        let before = await calendar.access()
        #expect(background.skipped == 1 && server.reports.isEmpty && before == .notAsked)
        let onScreen = await runner(calendar).run(server: server, canAskForAccess: true)
        let after = await calendar.access()
        #expect(onScreen.done == 1 && after == .granted)
    }

    @Test func remindersAndTheCalendarAreTwoPermissions() async throws {
        let reminders = MemoryReminderStore(lists: ["Reminders"], access: .denied)
        let calendar = MemoryCalendarStore()
        let server = CalendarFakeServer([PhoneTask(id: "ptk_1", kind: .reminderAdd, createdAt: nil, reminder: .init(title: "Milk")),
                                         eventTask("ptk_2", .eventAdd, lunch())])
        let outcome = await runner(calendar, reminders: reminders).run(server: server)
        #expect(outcome.failed == 1 && outcome.done == 1)
        #expect(server.reports.first { $0.id == "ptk_1" }?.report.status == .failed)
        #expect(server.reports.first { $0.id == "ptk_2" }?.report.status == .done)
    }

    @Test func theSampleQueueAddsToTheSampleCalendar() async throws {
        let calendar = MemoryCalendarStore.sample()
        let tomorrow = DayKey.key(DayKey.calendar.date(byAdding: .day, value: 1, to: .now) ?? .now)
        let server = CalendarFakeServer([eventTask("ptk_s", .eventAdd, lunch {
            $0.startsAt = "\(tomorrow)T12:30:00-05:00"; $0.endsAt = "\(tomorrow)T13:30:00-05:00" })])
        _ = await runner(calendar).run(server: server)
        #expect(await calendar.allEvents().map(\.title) == ["Lunch with Avery"])
    }
}

/// What goes over the wire.
@Suite(.serialized)
struct CalendarWireTests {
    @Test func theAppAsksForBothKindsOfTask() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [CalendarStubProtocol.self]
        let client = try HTTPJuneAPI(serverAddress: "https://calendar-wire.example.com", token: "t", session: URLSession(configuration: config))
        CalendarStubProtocol.answer(#"[{"id":"ptk_1","kind":"event_add","event":{"title":"Lunch","starts_at":"2026-12-04T12:30:00-05:00","ends_at":"2026-12-04T13:30:00-05:00"}}]"#)
        let tasks = try await client.phoneTasks()
        #expect(tasks.first?.kind == .eventAdd && tasks.first?.event?.title == "Lunch")
        let seen = try #require(CalendarStubProtocol.seen())
        #expect(seen.path == "/v1/phone/tasks" && seen.query == "kinds=reminder,event")
    }
}

private final class CalendarStubProtocol: URLProtocol, @unchecked Sendable {
    struct Seen: Sendable { var path: String; var query: String? }
    private static let lock = NSLock()
    nonisolated(unsafe) private static var body = Data()
    nonisolated(unsafe) private static var request: Seen?
    static func answer(_ text: String) { lock.withLock { body = Data(text.utf8) } }
    static func seen() -> Seen? { lock.withLock { request } }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        guard let url = request.url else { return }
        let data = Self.lock.withLock { () -> Data in Self.request = Seen(path: url.path, query: url.query); return Self.body }
        let response = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: data)
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}
