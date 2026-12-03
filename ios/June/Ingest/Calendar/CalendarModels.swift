import Foundation

// June adds to the phone's calendar the way she adds to Reminders: a phone task, done with EventKit, then reported
// (contract 0.11, "Calendar on the phone").

/// An event the phone has, as plain values (EventKit objects never leave `EventKitCalendarStore`).
struct CalendarEvent: Identifiable, Hashable, Sendable {
    var id: String
    var title: String
    var start: Date
    var end: Date
    var allDay: Bool
    var calendar: String
    var location: String?
    var notes: String?
    var url: String?
    /// Minutes before the start.
    var alerts: [Int]
    /// Someone else is on it. June never changes or removes such an event.
    var hasGuests: Bool
    /// The calendar it is in can be changed.
    var calendarWritable: Bool
    /// Part of a repeating series, or one occurrence moved out of it. Its identifier is shared, so a task must name the
    /// occurrence by its start. A one-off event has one identifier and no such need.
    var recurring = false
}

/// What `event_add` asks for.
struct NewEvent: Equatable, Sendable {
    var title: String
    var start: Date
    var end: Date
    var allDay: Bool = false
    var calendar: String?
    var location: String?
    var notes: String?
    var url: String?
    var alerts: [Int] = []
}

/// What `event_change` asks for: only the fields that change.
struct EventChange: Equatable, Sendable {
    var title: String?
    var start: Date?
    var end: Date?
    var allDay: Bool?
    var calendar: String?
    var location: String?
    var notes: String?
    var url: String?
    var alerts: [Int]?

    var isEmpty: Bool {
        title == nil && start == nil && end == nil && allDay == nil && calendar == nil && location == nil && notes == nil
            && url == nil && alerts == nil
    }
}

/// Why a calendar write didn't go. `report` is what the task's `error` says: the contract's own codes for the two it
/// names, and plain words for the rest.
enum CalendarStoreError: LocalizedError, Equatable, Sendable {
    case denied
    /// The named calendar doesn't exist. June never makes one.
    case noCalendar
    /// The calendar can't be changed, or someone else is on the event.
    case readOnly
    case notFound
    case failed(String)

    var errorDescription: String? { report }

    var report: String {
        switch self {
        case .denied: "Calendar access is off."
        case .noCalendar: "no_calendar"
        case .readOnly: "read_only"
        case .notFound: "Could not find that event."
        case .failed(let text): text
        }
    }
}

/// Events go by EventKit's identifier. `/ingest` sends them as `event:<identifier>:<start>`, the start being one
/// occurrence's start as seconds since 1970, since the occurrences of a repeating event share an identifier. The server
/// may hand back either form.
enum EventID {
    /// An identifier, and the start of the occurrence it names when it came from `/ingest`.
    struct Parsed: Equatable, Sendable {
        var id: String
        var occurrence: Date?
    }

    static func parse(_ raw: String) -> Parsed {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard trimmed.hasPrefix("event:") else { return Parsed(id: trimmed, occurrence: nil) }
        let rest = trimmed.dropFirst("event:".count)
        if let colon = rest.lastIndex(of: ":"), let seconds = Double(rest[rest.index(after: colon)...]) {
            return Parsed(id: String(rest[..<colon]), occurrence: Date(timeIntervalSince1970: seconds))
        }
        return Parsed(id: String(rest), occurrence: nil)
    }

    /// The id `/ingest` gives an occurrence: the identifier and its start, to the second as the reader writes it.
    static func ingestKey(id: String, start: Date) -> String { "event:\(id):\(start.timeIntervalSince1970)" }

    /// Just the identifier.
    static func normalize(_ id: String) -> String { parse(id).id }

    /// Whether `start` is the occurrence a task named, to the second.
    static func matches(_ occurrence: Date?, start: Date) -> Bool {
        occurrence.map { abs($0.timeIntervalSince(start)) < 1 } ?? true
    }
}

extension PhoneTask {
    /// The event a calendar task is about (contract 0.11).
    struct Event: Codable, Hashable, Sendable {
        var title: String?
        /// `2026-12-03T09:00:00-05:00`, or a day (`2026-12-03`), which is that day's local midnight.
        var startsAt: String?
        var endsAt: String?
        /// An all-day event starts and ends at local midnight: `endsAt` is the midnight after the last day.
        var allDay: Bool?
        /// A calendar by name. Without one, the default calendar.
        var calendar: String?
        var location: String?
        var notes: String?
        var url: String?
        /// Minutes before the start.
        var alerts: [Int]?
        /// The event's identifier, for `event_change` and `event_remove`.
        var externalId: String?
    }
}

extension PhoneTask.Event {
    /// A new event, or nil with the reason when something it needs is missing or can't be read.
    func newEvent() -> Result<NewEvent, CalendarStoreError> {
        guard let title = title?.trimmingCharacters(in: .whitespacesAndNewlines), !title.isEmpty else {
            return .failure(.failed("The event has no title."))
        }
        guard let start = startsAt.flatMap({ ReminderDue.parse($0)?.date() }) else {
            return .failure(.failed("Could not read the start time."))
        }
        guard let end = endsAt.flatMap({ ReminderDue.parse($0)?.date() }), end > start else {
            return .failure(.failed("Could not read the end time."))
        }
        return .success(NewEvent(title: title, start: start, end: end, allDay: allDay ?? false, calendar: calendar,
                                 location: location, notes: notes, url: url, alerts: alerts ?? []))
    }

    /// Only the fields that came, for `event_change`.
    func change() -> Result<EventChange, CalendarStoreError> {
        var out = EventChange()
        if let title { out.title = title }
        if let startsAt {
            guard let date = ReminderDue.parse(startsAt)?.date() else { return .failure(.failed("Could not read the start time.")) }
            out.start = date
        }
        if let endsAt {
            guard let date = ReminderDue.parse(endsAt)?.date() else { return .failure(.failed("Could not read the end time.")) }
            out.end = date
        }
        out.allDay = allDay
        out.calendar = calendar; out.location = location; out.notes = notes; out.url = url; out.alerts = alerts
        return .success(out)
    }
}
