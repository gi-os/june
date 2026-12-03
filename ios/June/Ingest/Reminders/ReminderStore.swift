import Foundation

/// The phone's Reminders, behind one small protocol: EventKit on the phone, memory in sample mode and in tests.
/// Ids are EventKit's identifiers; `complete` and `remove` also take them as `reminder:<identifier>`.
protocol ReminderStore: Sendable {
    /// What June may do now. Never shows the system prompt.
    func access() async -> ReminderAccess
    /// Shows the system prompt the first time. True when June may read and write.
    func requestAccess() async -> Bool
    func lists() async throws -> [ReminderList]
    /// Every reminder, finished ones too (what `/ingest` reads).
    func allReminders() async throws -> [ReminderItem]
    /// The reminders that are not done yet (what the Reminders screen shows).
    func openReminders() async throws -> [ReminderItem]
    func reminder(id: String) async throws -> ReminderItem?
    /// Adds it to the named list, which is made when it is missing. Without a list, the default list.
    func add(_ new: NewReminder) async throws -> ReminderItem
    /// Marks it done. Nil when there is no such reminder. Done already is fine.
    func complete(id: String) async throws -> ReminderItem?
    /// Deletes it. False when it was already gone.
    func remove(id: String) async throws -> Bool
}

enum ReminderBackends {
    /// The store for sample mode, kept for the whole run so the phone tasks and the Reminders screen see the same reminders.
    static let sample = MemoryReminderStore.sample()

    static func current(sample useSample: Bool) -> any ReminderStore {
        useSample ? sample : EventKitReminderStore.shared
    }
}

/// Reminders kept in memory. Sample mode uses it with invented reminders, and tests use it empty.
actor MemoryReminderStore: ReminderStore {
    private var allLists: [ReminderList] = []
    private var items: [ReminderItem] = []
    private var accessState: ReminderAccess
    private var next = 1
    private let now: @Sendable () -> Date

    init(lists: [String] = [], items: [ReminderItem] = [], access: ReminderAccess = .granted,
         now: @escaping @Sendable () -> Date = { .now }) {
        self.allLists = lists.map { ReminderList(id: Self.listID($0), title: $0) }
        self.items = items
        self.accessState = access
        self.now = now
    }

    private static func listID(_ title: String) -> String { "list_" + title.lowercased().replacingOccurrences(of: " ", with: "_") }

    /// Test hook: what the system would say.
    func setAccess(_ access: ReminderAccess) { accessState = access }

    func access() async -> ReminderAccess { accessState }

    func requestAccess() async -> Bool {
        if accessState == .notAsked { accessState = .granted }
        return accessState == .granted
    }

    func lists() async throws -> [ReminderList] {
        try needAccess()
        return allLists
    }

    func allReminders() async throws -> [ReminderItem] { try needAccess(); return items }

    func openReminders() async throws -> [ReminderItem] { try needAccess(); return items.filter { !$0.isCompleted } }

    func reminder(id: String) async throws -> ReminderItem? {
        try needAccess()
        let id = ReminderID.normalize(id)
        return items.first { $0.id == id }
    }

    func add(_ new: NewReminder) async throws -> ReminderItem {
        try needAccess()
        let list = resolveList(new.list)
        let item = ReminderItem(id: "mem_\(next)", title: new.title, listID: list.id, list: list.title, due: new.due,
                                notes: new.notes, priority: new.priority, isCompleted: false, changedAt: now())
        next += 1
        items.append(item)
        return item
    }

    func complete(id: String) async throws -> ReminderItem? {
        try needAccess()
        let id = ReminderID.normalize(id)
        guard let i = items.firstIndex(where: { $0.id == id }) else { return nil }
        if !items[i].isCompleted {
            items[i].isCompleted = true
            items[i].changedAt = now()
        }
        return items[i]
    }

    func remove(id: String) async throws -> Bool {
        try needAccess()
        let id = ReminderID.normalize(id)
        guard let i = items.firstIndex(where: { $0.id == id }) else { return false }
        items.remove(at: i)
        return true
    }

    private func needAccess() throws {
        guard accessState == .granted else { throw ReminderStoreError.denied }
    }

    private func resolveList(_ name: String?) -> ReminderList {
        let wanted = name?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        if wanted.isEmpty {
            if let first = allLists.first { return first }
            return makeList("Reminders")
        }
        if let found = allLists.first(where: { $0.title.compare(wanted, options: [.caseInsensitive, .diacriticInsensitive]) == .orderedSame }) {
            return found
        }
        return makeList(wanted)
    }

    private func makeList(_ title: String) -> ReminderList {
        let list = ReminderList(id: Self.listID(title), title: title)
        allLists.append(list)
        return list
    }

    // MARK: Sample data

    /// Invented reminders for sample mode. Two are due today and have a card on Today (see `MockJuneAPI`).
    static func sample(now: Date = .now, calendar: Calendar = .current) -> MemoryReminderStore {
        func day(_ offset: Int) -> ReminderDue {
            let date = calendar.date(byAdding: .day, value: offset, to: now) ?? now
            // Day-only dates are Gregorian, whatever calendar the phone uses.
            var gregorian = Calendar(identifier: .gregorian)
            gregorian.timeZone = calendar.timeZone
            let c = gregorian.dateComponents([.year, .month, .day], from: date)
            return .day(year: c.year ?? 2026, month: c.month ?? 1, day: c.day ?? 1)
        }
        func time(_ offset: Int, _ hour: Int, _ minute: Int = 0) -> ReminderDue {
            let date = calendar.date(byAdding: .day, value: offset, to: now) ?? now
            return .time(calendar.date(bySettingHour: hour, minute: minute, second: 0, of: date) ?? date)
        }
        func item(_ id: String, _ title: String, _ list: String, due: ReminderDue? = nil, notes: String? = nil) -> ReminderItem {
            ReminderItem(id: id, title: title, listID: listID(list), list: list, due: due, notes: notes, changedAt: now)
        }
        return MemoryReminderStore(
            lists: ["Reminders", "Groceries", "Home"],
            items: [
                item(MockReminders.dentistID, "Call the dentist back", "Reminders", due: time(0, 10)),
                item("sample_rem_tickets", "Book train tickets", "Reminders", due: day(3)),
                item("sample_rem_passport", "Renew passport", "Reminders"),
                item("sample_rem_eggs", "Eggs", "Groceries"),
                item("sample_rem_coffee", "Coffee beans", "Groceries"),
                item(MockReminders.waterID, "Pay the water bill", "Home", due: day(0)),
                item("sample_rem_plants", "Water the plants", "Home", due: time(1, 8))
            ])
    }
}
