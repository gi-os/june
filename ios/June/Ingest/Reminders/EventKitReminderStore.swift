import Foundation
import EventKit

/// The Reminders app, through EventKit. One `EKEventStore` for everything that reads or writes reminders
/// (the `/ingest` reader, phone tasks and the Reminders screen). It needs full access: June reads and writes.
/// The store is an actor, and EventKit objects never leave it: callers get plain `ReminderItem` values.
actor EventKitReminderStore: ReminderStore {
    static let shared = EventKitReminderStore()

    private let store = EKEventStore()

    func access() async -> ReminderAccess {
        switch EKEventStore.authorizationStatus(for: .reminder) {
        case .fullAccess: .granted
        case .notDetermined: .notAsked
        default: .denied
        }
    }

    func requestAccess() async -> Bool {
        (try? await store.requestFullAccessToReminders()) ?? false
    }

    private func needAccess() throws {
        guard EKEventStore.authorizationStatus(for: .reminder) == .fullAccess else { throw ReminderStoreError.denied }
    }

    // MARK: Reading

    func lists() async throws -> [ReminderList] {
        try needAccess()
        return store.calendars(for: .reminder).map { ReminderList(id: $0.calendarIdentifier, title: $0.title) }
    }

    func allReminders() async throws -> [ReminderItem] {
        try needAccess()
        return await fetch(store.predicateForReminders(in: nil))
    }

    func openReminders() async throws -> [ReminderItem] {
        try needAccess()
        return await fetch(store.predicateForIncompleteReminders(withDueDateStarting: nil, ending: nil, calendars: nil))
    }

    func reminder(id: String) async throws -> ReminderItem? {
        try needAccess()
        return (store.calendarItem(withIdentifier: ReminderID.normalize(id)) as? EKReminder).map(Self.item)
    }

    private func fetch(_ predicate: NSPredicate) async -> [ReminderItem] {
        await withCheckedContinuation { (continuation: CheckedContinuation<[ReminderItem], Never>) in
            store.fetchReminders(matching: predicate) { reminders in
                continuation.resume(returning: (reminders ?? []).map(Self.item))
            }
        }
    }

    nonisolated private static func item(_ reminder: EKReminder) -> ReminderItem {
        ReminderItem(id: reminder.calendarItemIdentifier,
                     title: reminder.title ?? "",
                     listID: reminder.calendar?.calendarIdentifier ?? "",
                     list: reminder.calendar?.title ?? "",
                     due: reminder.dueDateComponents.flatMap { ReminderDue(components: $0) },
                     notes: reminder.notes,
                     priority: ReminderPriority(eventKitValue: reminder.priority),
                     isCompleted: reminder.isCompleted,
                     changedAt: reminder.lastModifiedDate ?? reminder.creationDate ?? .now)
    }

    // MARK: Writing

    func add(_ new: NewReminder) async throws -> ReminderItem {
        try needAccess()
        let list = try list(named: new.list)
        let reminder = EKReminder(eventStore: store)
        reminder.calendar = list
        reminder.title = new.title
        reminder.notes = new.notes
        reminder.priority = new.priority.eventKitValue
        if let due = new.due {
            reminder.dueDateComponents = due.components()
            // A reminder with a time rings at it; one with only a day shows on that day.
            if case .time(let date) = due { reminder.addAlarm(EKAlarm(absoluteDate: date)) }
        }
        do { try store.save(reminder, commit: true) } catch { throw ReminderStoreError.failed(error.localizedDescription) }
        return Self.item(reminder)
    }

    func complete(id: String) async throws -> ReminderItem? {
        try needAccess()
        guard let reminder = store.calendarItem(withIdentifier: ReminderID.normalize(id)) as? EKReminder else { return nil }
        if !reminder.isCompleted {
            reminder.isCompleted = true
            do { try store.save(reminder, commit: true) } catch { throw ReminderStoreError.failed(error.localizedDescription) }
        }
        return Self.item(reminder)
    }

    func remove(id: String) async throws -> Bool {
        try needAccess()
        guard let reminder = store.calendarItem(withIdentifier: ReminderID.normalize(id)) as? EKReminder else { return false }
        do { try store.remove(reminder, commit: true) } catch { throw ReminderStoreError.failed(error.localizedDescription) }
        return true
    }

    // MARK: Lists

    /// The list called `name` (any capitalization), made when there is none. Without a name, the default list.
    private func list(named name: String?) throws -> EKCalendar {
        let calendars = store.calendars(for: .reminder)
        let wanted = name?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        if wanted.isEmpty {
            if let standard = store.defaultCalendarForNewReminders(), standard.allowsContentModifications { return standard }
            if let any = calendars.first(where: \.allowsContentModifications) { return any }
            return try makeList("Reminders")
        }
        let matches = calendars.filter { $0.title.compare(wanted, options: [.caseInsensitive, .diacriticInsensitive]) == .orderedSame }
        if let open = matches.first(where: \.allowsContentModifications) { return open }
        if !matches.isEmpty { throw ReminderStoreError.readOnly(wanted) }
        return try makeList(wanted)
    }

    /// A new list in the same account as the default one.
    private func makeList(_ title: String) throws -> EKCalendar {
        let list = EKCalendar(for: .reminder, eventStore: store)
        list.title = title
        guard let source = store.defaultCalendarForNewReminders()?.source
                ?? store.sources.first(where: { $0.sourceType == .calDAV })
                ?? store.sources.first(where: { $0.sourceType == .local }) else { throw ReminderStoreError.noList }
        list.source = source
        do { try store.saveCalendar(list, commit: true) } catch { throw ReminderStoreError.failed(error.localizedDescription) }
        return list
    }
}
