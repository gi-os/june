import Foundation

// What the app knows about the Reminders app, as plain values. The EventKit store and the in-memory
// store both speak these, so the phone tasks and the Reminders screen never touch EventKit directly.

enum ReminderPriority: String, LenientEnum, Sendable, CaseIterable {
    case none, low, medium, high
    static var fallback: ReminderPriority { .none }

    /// EventKit's number: 1 to 4 high, 5 medium, 6 to 9 low, 0 none.
    var eventKitValue: Int {
        switch self {
        case .none: 0
        case .high: 1
        case .medium: 5
        case .low: 9
        }
    }

    init(eventKitValue value: Int) {
        switch value {
        case 1...4: self = .high
        case 5: self = .medium
        case 6...9: self = .low
        default: self = .none
        }
    }
}

/// When a reminder is due: a day (no time), or a moment.
enum ReminderDue: Hashable, Sendable {
    case day(year: Int, month: Int, day: Int)
    case time(Date)

    /// Reads `2026-12-03` or `2026-12-03T09:00:00-05:00` (fractional seconds are fine too).
    static func parse(_ text: String) -> ReminderDue? {
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        let parts = text.split(separator: "-", omittingEmptySubsequences: false)
        if text.count == 10, parts.count == 3, let y = Int(parts[0]), let m = Int(parts[1]), let d = Int(parts[2]),
           (1...12).contains(m), (1...31).contains(d) {
            return .day(year: y, month: m, day: d)
        }
        let plain = ISO8601DateFormatter()
        if let date = plain.date(from: text) { return .time(date) }
        let fractional = ISO8601DateFormatter()
        fractional.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let date = fractional.date(from: text) { return .time(date) }
        return nil
    }

    /// The due date as EventKit wants it: year, month and day, plus hour and minute for a moment, in `calendar`'s
    /// time zone and with no time zone of its own (the time follows the phone, like Reminders' own).
    func components(in calendar: Calendar = .current) -> DateComponents {
        switch self {
        case .day(let year, let month, let day):
            // Year, month and day are always Gregorian, whatever calendar the phone uses.
            return DateComponents(calendar: Self.gregorian(like: calendar), year: year, month: month, day: day)
        case .time(let date):
            var parts = calendar.dateComponents([.year, .month, .day, .hour, .minute], from: date)
            parts.calendar = calendar
            return parts
        }
    }

    /// Back from EventKit's components. Components with an hour are a moment.
    init?(components: DateComponents, calendar: Calendar = .current) {
        let calendar = components.calendar ?? calendar
        guard let year = components.year, let month = components.month, let day = components.day else { return nil }
        if components.hour != nil {
            var parts = components
            parts.calendar = calendar
            guard let date = calendar.date(from: parts) else { return nil }
            self = .time(date)
        } else if calendar.identifier == .gregorian {
            self = .day(year: year, month: month, day: day)
        } else {
            // A day in another calendar (Buddhist, Hebrew, ...): keep the same day, stored as Gregorian.
            var parts = DateComponents(calendar: calendar, year: year, month: month, day: day)
            parts.era = components.era
            let gregorian = Self.gregorian(like: calendar)
            guard let date = calendar.date(from: parts) else { return nil }
            let g = gregorian.dateComponents([.year, .month, .day], from: date)
            guard let gy = g.year, let gm = g.month, let gd = g.day else { return nil }
            self = .day(year: gy, month: gm, day: gd)
        }
    }

    /// A Gregorian calendar in the same time zone as `calendar`. Day-only dates are stored in it.
    private static func gregorian(like calendar: Calendar) -> Calendar {
        var gregorian = Calendar(identifier: .gregorian)
        gregorian.timeZone = calendar.timeZone
        return gregorian
    }

    /// The first moment of the due day, or the moment itself.
    func date(in calendar: Calendar = .current) -> Date {
        switch self {
        case .day(let year, let month, let day):
            return Self.gregorian(like: calendar).date(from: DateComponents(year: year, month: month, day: day)) ?? .distantPast
        case .time(let date):
            return date
        }
    }

    var hasTime: Bool { if case .time = self { true } else { false } }
}

struct ReminderList: Identifiable, Hashable, Sendable {
    var id: String
    var title: String
}

/// One reminder from the Reminders app. `id` is EventKit's identifier, which June calls `external_id`.
struct ReminderItem: Identifiable, Hashable, Sendable {
    var id: String
    var title: String
    var listID: String
    var list: String
    var due: ReminderDue?
    var notes: String?
    var priority: ReminderPriority = .none
    var isCompleted = false
    /// When it was last changed, or made.
    var changedAt: Date = .now

    /// The `/ingest` item for this reminder, the same shape the reader sends. `due` in `data` says `at` is a real due date.
    func ingestItem(calendar: Calendar = .current) -> IngestItem {
        let dueDate = due?.date(in: calendar)
        var data: [String: JSONValue] = ["done": .bool(isCompleted)]
        if dueDate != nil { data["due"] = .bool(true) }
        return IngestItem(id: ReminderID.ingestID(id), kind: .reminder, at: dueDate ?? changedAt, title: title, text: notes,
                          place: nil, people: nil, imageId: nil, data: data)
    }
}

/// What `reminder_add` asks for.
struct NewReminder: Hashable, Sendable {
    var title: String
    var list: String?
    var due: ReminderDue?
    var notes: String?
    var priority: ReminderPriority = .none
}

enum ReminderAccess: Equatable, Sendable {
    case granted
    /// Not asked yet: asking shows the system prompt.
    case notAsked
    /// Refused or restricted: only Settings can change it.
    case denied
}

enum ReminderStoreError: LocalizedError, Equatable {
    case denied
    case readOnly(String)
    case noList
    case failed(String)

    var errorDescription: String? {
        switch self {
        case .denied: "Reminders access is off."
        case .readOnly(let list): "The \(list) list cannot be changed."
        case .noList: "Could not find a list for the reminder."
        case .failed(let text): text
        }
    }
}

/// Reminders go by EventKit's identifier. `/ingest` sends them as `reminder:<identifier>`, and the server may hand either back.
enum ReminderID {
    private static let prefix = "reminder:"

    static func normalize(_ id: String) -> String {
        let trimmed = id.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.hasPrefix(prefix) ? String(trimmed.dropFirst(prefix.count)) : trimmed
    }

    static func ingestID(_ id: String) -> String { prefix + normalize(id) }
}

// MARK: Today, Scheduled and the lists

enum ReminderFilter: Hashable, Sendable {
    case today, scheduled
    case list(String)
}

extension Array where Element == ReminderItem {
    /// The open reminders a filter shows. Today is what is due today or overdue, Scheduled is everything with a due date,
    /// and a list is its own reminders. Reminders with a due date come first, soonest first, then the rest in the order given.
    func shown(for filter: ReminderFilter, now: Date = .now, calendar: Calendar = .current) -> [ReminderItem] {
        let startOfTomorrow = calendar.date(byAdding: .day, value: 1, to: calendar.startOfDay(for: now)) ?? now
        let open = enumerated().filter { !$0.element.isCompleted }
        let kept: [(offset: Int, element: ReminderItem)]
        switch filter {
        case .today:
            kept = open.filter { item in item.element.due.map { $0.date(in: calendar) < startOfTomorrow } ?? false }
        case .scheduled:
            kept = open.filter { $0.element.due != nil }
        case .list(let id):
            kept = open.filter { $0.element.listID == id }
        }
        return kept.sorted { a, b in
            switch (a.element.due, b.element.due) {
            case (let x?, let y?):
                let (dx, dy) = (x.date(in: calendar), y.date(in: calendar))
                return dx == dy ? a.offset < b.offset : dx < dy
            case (nil, _?): return false
            case (_?, nil): return true
            case (nil, nil): return a.offset < b.offset
            }
        }.map(\.element)
    }
}

/// "Today, 9:00 AM", "Tomorrow", "Mon, Dec 7".
enum ReminderDueText {
    static func text(_ due: ReminderDue, now: Date = .now, calendar: Calendar = .current) -> String {
        let locale = calendar.locale ?? .autoupdatingCurrent
        let date = due.date(in: calendar)
        let day: String
        if calendar.isDate(date, inSameDayAs: now) {
            day = "Today"
        } else if let tomorrow = calendar.date(byAdding: .day, value: 1, to: now), calendar.isDate(date, inSameDayAs: tomorrow) {
            day = "Tomorrow"
        } else if let yesterday = calendar.date(byAdding: .day, value: -1, to: now), calendar.isDate(date, inSameDayAs: yesterday) {
            day = "Yesterday"
        } else {
            day = date.formatted(Date.FormatStyle(timeZone: calendar.timeZone).locale(locale).weekday(.abbreviated).month(.abbreviated).day())
        }
        guard due.hasTime else { return day }
        let time = date.formatted(Date.FormatStyle(timeZone: calendar.timeZone).locale(locale).hour().minute())
        return "\(day), \(time)"
    }

    /// True when the reminder is due before now (a day counts from its start).
    static func isOverdue(_ due: ReminderDue, now: Date = .now, calendar: Calendar = .current) -> Bool {
        switch due {
        case .day: due.date(in: calendar) < calendar.startOfDay(for: now)
        case .time(let date): date < now
        }
    }
}
