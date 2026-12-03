import Foundation

/// Invented reminders for sample mode. The two with a card on Today; the rest are in `MemoryReminderStore.sample()`.
enum MockReminders {
    static let dentistID = "sample_rem_dentist"
    static let waterID = "sample_rem_water"

    /// The Today cards for reminders that are due: a `reminder` card with the reminder as its source and a Done button.
    static func cards(created: Date) -> [Card] {
        func card(_ id: String, _ title: String, _ externalID: String, _ due: String) -> Card {
            Card(id: "card_reminder_\(id)", kind: .reminder, tag: "Reminder", pebble: .ochre, title: title, body: due,
                 actions: [Action(id: "act_reminder_done_\(id)", label: "Done", kind: .server, target: "")],
                 sources: [SourceRef(kind: .task, id: externalID, title: title, at: nil)], createdAt: created)
        }
        return [card("dentist", "Call the dentist back", dentistID, "Due today at 10:00 AM"),
                card("water", "Pay the water bill", waterID, "Due today")]
    }
}

/// The sample server's queue of phone tasks, in memory. It starts with two reminders for June to add, and a tap on
/// Done on a reminder card queues a `reminder_done`, as the real server does.
final class MockPhoneState: @unchecked Sendable {
    static let shared = MockPhoneState()
    private let lock = NSLock()
    private var pending: [PhoneTask] = MockPhoneState.seed()
    private var reports: [String: PhoneTaskReport] = [:]
    private var counter = 0

    private static func seed() -> [PhoneTask] {
        let tomorrow = DayKey.key(DayKey.calendar.date(byAdding: .day, value: 1, to: .now) ?? .now)
        return [
            PhoneTask(id: "ptk_sample_milk", kind: .reminderAdd, createdAt: .now.addingTimeInterval(-120),
                      reminder: .init(title: "Oat milk", list: "Groceries")),
            PhoneTask(id: "ptk_sample_card", kind: .reminderAdd, createdAt: .now.addingTimeInterval(-60),
                      reminder: .init(title: "Buy a birthday card", list: "Reminders", due: tomorrow,
                                      notes: "For Sam", priority: .medium)),
            // June adds lunch to the calendar: the phone does it with EventKit (sample mode: the sample calendar).
            PhoneTask(id: "ptk_sample_lunch", kind: .eventAdd, createdAt: .now.addingTimeInterval(-30),
                      event: .init(title: "Lunch with Avery", startsAt: "\(tomorrow)T12:30:00-05:00",
                                   endsAt: "\(tomorrow)T13:30:00-05:00", calendar: "Home", location: "Fig & Olive", alerts: [15]))
        ]
    }

    func tasks() -> [PhoneTask] { lock.withLock { pending } }

    func report(_ id: String, _ report: PhoneTaskReport) {
        lock.withLock {
            pending.removeAll { $0.id == id }
            reports[id] = report
        }
    }

    func queueDone(externalID: String) {
        lock.withLock {
            counter += 1
            pending.append(PhoneTask(id: "ptk_sample_done_\(counter)", kind: .reminderDone, createdAt: .now,
                                     reminder: .init(externalId: externalID)))
        }
    }

    /// What the phone reported for a task, for the tests.
    func reported(_ id: String) -> PhoneTaskReport? { lock.withLock { reports[id] } }
}

extension MockJuneAPI {
    func phoneTasks() async throws -> [PhoneTask] {
        try? await Task.sleep(nanoseconds: 60_000_000)
        return MockPhoneState.shared.tasks()
    }

    func reportPhoneTask(id: String, report: PhoneTaskReport) async throws {
        MockPhoneState.shared.report(id, report)
    }
}
