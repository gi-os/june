import Foundation

/// The phone's calendar, behind one small protocol: EventKit on the phone, memory in sample mode and in tests.
protocol CalendarStore: Sendable {
    /// What June may do now. Never shows the system prompt.
    func access() async -> ReminderAccess
    /// Shows the system prompt the first time. True when June may read and write.
    func requestAccess() async -> Bool
    func event(id: String) async throws -> CalendarEvent?
    /// Adds it to the named calendar (which must exist) or the default one. Nobody is invited.
    func add(_ new: NewEvent) async throws -> CalendarEvent
    /// Changes the given fields. Nil when there is no such event.
    func change(id: String, _ change: EventChange) async throws -> CalendarEvent?
    /// Deletes it. False when it was already gone.
    func remove(id: String) async throws -> Bool
}

enum CalendarBackends {
    /// The store for sample mode, kept for the whole run.
    static let sample = MemoryCalendarStore.sample()
}

/// Events kept in memory. Sample mode uses it, and tests use it empty.
actor MemoryCalendarStore: CalendarStore {
    struct Calendar: Equatable, Sendable {
        var title: String
        var writable = true
    }

    private var calendars: [Calendar]
    private var events: [CalendarEvent]
    private var accessState: ReminderAccess
    private var next = 1

    init(calendars: [Calendar] = [Calendar(title: "Home")], events: [CalendarEvent] = [], access: ReminderAccess = .granted) {
        self.calendars = calendars
        self.events = events
        self.accessState = access
    }

    static func sample() -> MemoryCalendarStore {
        MemoryCalendarStore(calendars: [Calendar(title: "Home"), Calendar(title: "Work")])
    }

    func setAccess(_ access: ReminderAccess) { accessState = access }
    func allEvents() -> [CalendarEvent] { events }

    func access() async -> ReminderAccess { accessState }

    func requestAccess() async -> Bool {
        if accessState == .notAsked { accessState = .granted }
        return accessState == .granted
    }

    private func needAccess() throws { if accessState != .granted { throw CalendarStoreError.denied } }

    /// The event a task names. An id with an occurrence's start only finds that occurrence, never another.
    private func find(_ raw: String) -> Int? {
        let wanted = EventID.parse(raw)
        if let exact = events.firstIndex(where: { $0.id == wanted.id && EventID.matches(wanted.occurrence, start: $0.start) }) { return exact }
        // A one-off event that was moved since `/ingest` saw it keeps its identifier, and the old start no longer fits:
        // the identifier alone names it. A repeating series never falls back, since another occurrence shares it.
        return events.firstIndex { $0.id == wanted.id && !$0.recurring }
    }

    func event(id: String) async throws -> CalendarEvent? {
        try needAccess()
        return find(id).map { events[$0] }
    }

    /// The calendar called `name` (any capitalization). Without a name, the first one that can be changed.
    private func calendar(named name: String?) throws -> Calendar {
        let wanted = name?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        if wanted.isEmpty {
            guard let standard = calendars.first(where: \.writable) else { throw CalendarStoreError.readOnly }
            return standard
        }
        guard let match = calendars.first(where: { $0.title.compare(wanted, options: [.caseInsensitive, .diacriticInsensitive]) == .orderedSame })
        else { throw CalendarStoreError.noCalendar }       // June never makes a calendar
        guard match.writable else { throw CalendarStoreError.readOnly }
        return match
    }

    func add(_ new: NewEvent) async throws -> CalendarEvent {
        try needAccess()
        let calendar = try calendar(named: new.calendar)
        let event = CalendarEvent(id: "EVT-\(next)", title: new.title, start: new.start, end: new.end, allDay: new.allDay,
                                  calendar: calendar.title, location: new.location, notes: new.notes, url: new.url,
                                  alerts: new.alerts, hasGuests: false, calendarWritable: true)
        next += 1
        events.append(event)
        return event
    }

    func change(id: String, _ change: EventChange) async throws -> CalendarEvent? {
        try needAccess()
        guard let i = find(id) else { return nil }
        // Someone else's event, or one in a calendar that can't be changed, is left alone.
        guard !events[i].hasGuests, calendars.first(where: { $0.title == events[i].calendar })?.writable ?? true else {
            throw CalendarStoreError.readOnly
        }
        var event = events[i]
        if let target = change.calendar { event.calendar = try calendar(named: target).title }
        if let title = change.title { event.title = title }
        if let start = change.start { event.start = start }
        if let end = change.end { event.end = end }
        if let allDay = change.allDay { event.allDay = allDay }
        if let location = change.location { event.location = location.isEmpty ? nil : location }
        if let notes = change.notes { event.notes = notes.isEmpty ? nil : notes }
        if let url = change.url { event.url = url.isEmpty ? nil : url }
        if let alerts = change.alerts { event.alerts = alerts }
        guard event.end > event.start else { throw CalendarStoreError.failed("The event would end before it starts.") }
        events[i] = event
        return event
    }

    func remove(id: String) async throws -> Bool {
        try needAccess()
        guard let i = find(id) else { return false }
        guard !events[i].hasGuests, calendars.first(where: { $0.title == events[i].calendar })?.writable ?? true else {
            throw CalendarStoreError.readOnly
        }
        events.remove(at: i)
        return true
    }

    // MARK: Test setup

    /// An event of someone else's, or in a calendar June can't change, for the tests of what she refuses.
    func seed(_ event: CalendarEvent) { events.append(event) }
    func addCalendar(_ calendar: Calendar) { calendars.append(calendar) }
}
