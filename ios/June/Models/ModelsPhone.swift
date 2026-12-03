import Foundation

// Types from docs/api.md, "On the phone" (contract 0.9): what the server asks this phone to do.

/// One thing the server wants the phone to do. Today that is the Reminders app.
struct PhoneTask: Codable, Hashable, Identifiable, Sendable {
    enum Kind: String, LenientEnum, Sendable {
        case reminderAdd = "reminder_add", reminderDone = "reminder_done", reminderRemove = "reminder_remove"
        /// Calendar writes (contract 0.11): the phone adds, changes or removes an event with EventKit.
        case eventAdd = "event_add", eventChange = "event_change", eventRemove = "event_remove"
        case unknown
        static var fallback: Kind { .unknown }

        var isCalendar: Bool { self == .eventAdd || self == .eventChange || self == .eventRemove }
    }

    struct Reminder: Codable, Hashable, Sendable {
        var title: String?
        /// A Reminders list by name. Without it the default list is used.
        var list: String?
        /// `2026-12-03` (all day) or `2026-12-03T09:00:00-05:00`.
        var due: String?
        var notes: String?
        var priority: ReminderPriority?
        /// The reminder's identifier, for `reminder_done` and `reminder_remove`.
        var externalId: String?
    }

    var id: String
    var kind: Kind
    var createdAt: Date?
    var reminder: Reminder?
    /// For the calendar kinds.
    var event: Event?
}

/// `POST /phone/tasks/{id}`.
struct PhoneTaskReport: Codable, Hashable, Sendable {
    enum Status: String, LenientEnum, Sendable {
        case done, failed
        static var fallback: Status { .failed }
    }
    var status: Status
    /// The reminder's or event's identifier, for `reminder_add` and `event_add`.
    var externalId: String?
    /// What went wrong. For a calendar write the contract's own words: `no_calendar`, `read_only`.
    var error: String?
}

/// The two phone-task routes, so the runner can be tested without the whole API.
protocol PhoneTaskServer: Sendable {
    /// `GET /phone/tasks`: oldest first, waiting for this device.
    func phoneTasks() async throws -> [PhoneTask]
    /// `POST /phone/tasks/{id}`. Reporting the same task twice is a no-op on the server.
    func reportPhoneTask(id: String, report: PhoneTaskReport) async throws
    /// Tells the server these calendar items (the ids `/ingest` gave them) are gone from the phone, so its schedule drops
    /// them. Best effort: nothing says it failed. A server with no such route, or a fake, does nothing.
    func retireCalendarEvents(keys: [String]) async
}

extension PhoneTaskServer {
    func retireCalendarEvents(keys: [String]) async {}
}

/// Decodes a list and drops the entries it can't read, so one new kind of task can't hide the others.
struct LossyList<Element: Decodable & Sendable>: Decodable, Sendable {
    var elements: [Element]

    private struct Slot: Decodable {
        var value: Element?
        init(from decoder: Decoder) throws { value = try? Element(from: decoder) }
    }

    init(from decoder: Decoder) throws {
        var container = try decoder.unkeyedContainer()
        var out: [Element] = []
        while !container.isAtEnd {
            if let value = try container.decode(Slot.self).value { out.append(value) }
        }
        elements = out
    }
}
