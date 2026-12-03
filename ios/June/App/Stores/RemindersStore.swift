import Foundation
import Observation

/// The Reminders screen: the open reminders on the phone, read from the Reminders app, and the checkboxes.
/// Ticking one marks it done in the Reminders app at once and sends the change to June with `/ingest`.
@MainActor
@Observable
final class RemindersStore {
    private(set) var lists: [ReminderList] = []
    private(set) var open: [ReminderItem] = []
    private(set) var access: ReminderAccess = .granted
    private(set) var isLoading = false
    private(set) var hasLoaded = false
    /// Ticked on this screen. They stay on it, checked, until the next read.
    private(set) var ticked: Set<String> = []
    var filter: ReminderFilter = .today
    var errorMessage: String?

    @ObservationIgnored private unowned let app: AppStore
    @ObservationIgnored private var inFlight: Set<String> = []
    @ObservationIgnored private var readAgain = false
    /// For tests: what time it is, and the store to use.
    @ObservationIgnored private let now: @Sendable () -> Date
    @ObservationIgnored private let backend: (@MainActor (AppStore) -> any ReminderStore)?

    init(app: AppStore, now: @escaping @Sendable () -> Date = { .now },
         backend: (@MainActor (AppStore) -> any ReminderStore)? = nil) {
        self.app = app
        self.now = now
        self.backend = backend
    }

    func reset() {
        lists = []; open = []; ticked = []; hasLoaded = false; errorMessage = nil; filter = .today
        access = .granted
    }

    private var store: any ReminderStore { backend?(app) ?? ReminderBackends.current(sample: app.useSampleData) }

    // MARK: Reading

    /// What a filter shows right now, without the ones ticked off (they stay on screen but don't count).
    func shown(_ filter: ReminderFilter) -> [ReminderItem] { open.shown(for: filter, now: now()) }

    func remaining(_ filter: ReminderFilter) -> Int { shown(filter).filter { !ticked.contains($0.id) }.count }

    /// Reads the lists and open reminders again. A list that went away puts the filter back on Today.
    /// A call while a read is running makes it read once more when it ends, so the newest change is never missed.
    func load() async {
        if isLoading { readAgain = true; return }
        isLoading = true
        defer { isLoading = false }
        repeat {
            readAgain = false
            await read()
        } while readAgain
    }

    private func read() async {
        let store = store
        let version = app.apiVersion
        access = await store.access()
        guard access == .granted else {
            lists = []; open = []; ticked = []; hasLoaded = true
            return
        }
        do {
            let loadedLists = try await store.lists()
            let loadedOpen = try await store.openReminders()
            guard version == app.apiVersion else { return }
            lists = loadedLists
            open = loadedOpen
            ticked = []
            errorMessage = nil
            if case .list(let id) = filter, !loadedLists.contains(where: { $0.id == id }) { filter = .today }
        } catch {
            if !error.isCancellation { errorMessage = "Could not load Reminders." }
        }
        hasLoaded = true
    }

    /// Asks for access (the system prompt shows the first time), then reads.
    func allowAccess() async {
        _ = await store.requestAccess()
        await load()
    }

    // MARK: Ticking

    func isTicked(_ item: ReminderItem) -> Bool { ticked.contains(item.id) }

    /// Marks the reminder done in the Reminders app, and tells June.
    func complete(_ item: ReminderItem) async {
        guard !ticked.contains(item.id), !inFlight.contains(item.id) else { return }
        inFlight.insert(item.id)
        defer { inFlight.remove(item.id) }
        do {
            guard let done = try await store.complete(id: item.id) else {
                // Deleted in the Reminders app meanwhile.
                open.removeAll { $0.id == item.id }
                return
            }
            ticked.insert(item.id)
            errorMessage = nil
            send(done)
        } catch {
            errorMessage = "Could not update Reminders."
        }
    }

    /// Sends the change with `/ingest`. If June isn't reading Reminders (or can't be reached), the next read catches up.
    private func send(_ item: ReminderItem) {
        guard let api = app.api else { return }
        let ingest = item.ingestItem()
        Task { _ = try? await api.ingest(source: .reminders, items: [ingest]) }
    }
}
