import Foundation
import EventKit

/// The phone's calendar, through EventKit. It needs full access: June reads (for `/ingest`) and writes. The store is an
/// actor, and EventKit objects never leave it: callers get plain `CalendarEvent` values.
actor EventKitCalendarStore: CalendarStore {
    static let shared = EventKitCalendarStore()

    private let store = EKEventStore()

    func access() async -> ReminderAccess {
        switch EKEventStore.authorizationStatus(for: .event) {
        case .fullAccess: .granted
        case .notDetermined: .notAsked
        default: .denied
        }
    }

    func requestAccess() async -> Bool {
        (try? await store.requestFullAccessToEvents()) ?? false
    }

    private func needAccess() throws {
        guard EKEventStore.authorizationStatus(for: .event) == .fullAccess else { throw CalendarStoreError.denied }
    }

    // MARK: Reading

    /// The event a task names. A plain identifier is the event itself. One with an occurrence's start (from `/ingest`)
    /// is found among the events that start then, and matched by both: the occurrences of a repeating event share an
    /// identifier, and a task never lands on another occurrence.
    private func find(_ raw: String) -> EKEvent? {
        let wanted = EventID.parse(raw)
        guard let start = wanted.occurrence else { return store.calendarItem(withIdentifier: wanted.id) as? EKEvent }
        let predicate = store.predicateForEvents(withStart: start.addingTimeInterval(-1), end: start.addingTimeInterval(1), calendars: nil)
        if let exact = store.events(matching: predicate).first(where: {
            $0.calendarItemIdentifier == wanted.id && EventID.matches(start, start: $0.startDate)
        }) { return exact }
        // A one-off event moved since `/ingest` saw it keeps its identifier: the identifier alone names it. A repeating
        // series (or an occurrence moved out of one) shares its identifier, so it never falls back to another occurrence.
        guard let event = store.calendarItem(withIdentifier: wanted.id) as? EKEvent,
              !event.hasRecurrenceRules, !event.isDetached else { return nil }
        return event
    }

    func event(id: String) async throws -> CalendarEvent? {
        try needAccess()
        return find(id).map(Self.value)
    }

    nonisolated private static func value(_ event: EKEvent) -> CalendarEvent {
        let others = (event.attendees ?? []).contains { !$0.isCurrentUser }
        let alerts = (event.alarms ?? []).compactMap { alarm -> Int? in
            alarm.absoluteDate == nil ? Int((-alarm.relativeOffset / 60).rounded()) : nil
        }
        return CalendarEvent(id: event.calendarItemIdentifier, title: event.title ?? "", start: event.startDate,
                             end: event.isAllDay ? event.endDate.addingTimeInterval(1) : event.endDate,
                             allDay: event.isAllDay, calendar: event.calendar?.title ?? "",
                             location: event.location, notes: event.notes, url: event.url?.absoluteString,
                             alerts: alerts, hasGuests: others, calendarWritable: event.calendar?.allowsContentModifications ?? false,
                             recurring: event.hasRecurrenceRules || event.isDetached)
    }

    // MARK: Writing

    func add(_ new: NewEvent) async throws -> CalendarEvent {
        try needAccess()
        let calendar = try calendar(named: new.calendar)
        let event = EKEvent(eventStore: store)
        event.calendar = calendar
        apply(title: new.title, start: new.start, end: new.end, allDay: new.allDay, to: event)
        event.location = new.location
        event.notes = new.notes
        event.url = new.url.flatMap(URL.init(string:))
        event.alarms = new.alerts.map { EKAlarm(relativeOffset: -Double($0) * 60) }
        do { try store.save(event, span: .thisEvent, commit: true) } catch { throw CalendarStoreError.failed(error.localizedDescription) }
        return Self.value(event)
    }

    func change(id: String, _ change: EventChange) async throws -> CalendarEvent? {
        try needAccess()
        guard let event = find(id) else { return nil }
        // Someone else's event, or one in a calendar that can't be changed, is left alone.
        guard !(event.attendees ?? []).contains(where: { !$0.isCurrentUser }),
              event.calendar?.allowsContentModifications == true else { throw CalendarStoreError.readOnly }
        if let name = change.calendar { event.calendar = try calendar(named: name) }
        let current = Self.value(event)
        apply(title: change.title ?? current.title, start: change.start ?? current.start, end: change.end ?? current.end,
              allDay: change.allDay ?? current.allDay, to: event)
        if let location = change.location { event.location = location.isEmpty ? nil : location }
        if let notes = change.notes { event.notes = notes.isEmpty ? nil : notes }
        if let url = change.url { event.url = url.isEmpty ? nil : URL(string: url) }
        if let alerts = change.alerts { event.alarms = alerts.map { EKAlarm(relativeOffset: -Double($0) * 60) } }
        do { try store.save(event, span: .thisEvent, commit: true) } catch { throw CalendarStoreError.failed(error.localizedDescription) }
        return Self.value(event)
    }

    func remove(id: String) async throws -> Bool {
        try needAccess()
        guard let event = find(id) else { return false }
        guard !(event.attendees ?? []).contains(where: { !$0.isCurrentUser }),
              event.calendar?.allowsContentModifications == true else { throw CalendarStoreError.readOnly }
        do { try store.remove(event, span: .thisEvent, commit: true) } catch { throw CalendarStoreError.failed(error.localizedDescription) }
        return true
    }

    /// An all-day event ends at the last moment of its last day in EventKit, while the contract's `ends_at` is the midnight after.
    private func apply(title: String, start: Date, end: Date, allDay: Bool, to event: EKEvent) {
        event.title = title
        event.isAllDay = allDay
        event.startDate = start
        event.endDate = allDay ? max(start, end.addingTimeInterval(-1)) : end
    }

    // MARK: Calendars

    /// The calendar called `name` (any capitalization). Without a name, the default calendar. June never makes one.
    private func calendar(named name: String?) throws -> EKCalendar {
        let calendars = store.calendars(for: .event)
        let wanted = name?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        if wanted.isEmpty {
            if let standard = store.defaultCalendarForNewEvents, standard.allowsContentModifications { return standard }
            if let any = calendars.first(where: \.allowsContentModifications) { return any }
            throw CalendarStoreError.readOnly
        }
        let matches = calendars.filter { $0.title.compare(wanted, options: [.caseInsensitive, .diacriticInsensitive]) == .orderedSame }
        if let open = matches.first(where: \.allowsContentModifications) { return open }
        throw matches.isEmpty ? CalendarStoreError.noCalendar : CalendarStoreError.readOnly
    }
}
