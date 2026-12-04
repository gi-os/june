import Foundation
import UIKit
import BackgroundTasks

/// What one run of the phone tasks did.
struct PhoneTaskOutcome: Equatable, Sendable {
    var done = 0
    var failed = 0
    /// Left for later: no Reminders access yet and nobody to ask.
    var skipped = 0
    /// True when a reminder was added, completed or removed, so screens showing reminders should read them again.
    var changedReminders = false
    /// True when an event was added, changed or removed.
    var changedEvents = false

    mutating func add(_ other: PhoneTaskOutcome) {
        done += other.done; failed += other.failed; skipped += other.skipped
        changedReminders = changedReminders || other.changedReminders
        changedEvents = changedEvents || other.changedEvents
    }
}

/// What the phone did with each task, kept so a task the server hands out again (the report didn't get through) is
/// reported again as it was and never done twice. It also remembers which reminders June added: `reminder_remove`
/// only removes those.
final class PhoneTaskLedger: @unchecked Sendable {
    struct Entry: Codable, Equatable, Sendable {
        var kind: PhoneTask.Kind
        var report: PhoneTaskReport
        var at: Date
    }

    private let lock = NSLock()
    private var entries: [String: Entry] = [:]
    /// Reminders June added and has not removed. Kept apart from `entries`, which forgets old reports.
    private var owned: Set<String> = []
    private let key: String?
    private let limit = 300

    /// A ledger kept in memory only (sample mode and tests), or saved under `key` in UserDefaults.
    init(key: String? = nil) {
        self.key = key
        if let key, let data = UserDefaults.standard.data(forKey: key),
           let saved = try? JuneCoding.makeDecoder().decode([String: Entry].self, from: data) {
            entries = saved
        }
        if let key, let data = UserDefaults.standard.data(forKey: key + ".owned"),
           let saved = try? JuneCoding.makeDecoder().decode(Set<String>.self, from: data) {
            owned = saved   // what was saved is the truth, even when it is empty
        } else {
            // A ledger saved before ownership was kept apart: replay its adds and removes in the order they happened.
            for entry in entries.values.sorted(by: { $0.at < $1.at }) where entry.report.status == .done {
                guard let id = entry.report.externalId.map(ReminderID.normalize) else { continue }
                if entry.kind == .reminderAdd { owned.insert(id) } else if entry.kind == .reminderRemove { owned.remove(id) }
            }
        }
    }

    func entry(for taskID: String) -> Entry? { lock.withLock { entries[taskID] } }

    func record(_ taskID: String, kind: PhoneTask.Kind, report: PhoneTaskReport, at: Date = .now) {
        lock.withLock {
            entries[taskID] = Entry(kind: kind, report: report, at: at)
            if report.status == .done, let id = report.externalId.map(ReminderID.normalize) {
                if kind == .reminderAdd { owned.insert(id) } else if kind == .reminderRemove { owned.remove(id) }
            }
            if entries.count > limit {
                let oldest = entries.sorted { $0.value.at < $1.value.at }.prefix(entries.count - limit).map(\.key)
                for id in oldest { entries[id] = nil }
            }
            save()
        }
    }

    /// True when a task of ours added this reminder.
    func juneAdded(_ reminderID: String) -> Bool {
        let id = ReminderID.normalize(reminderID)
        return lock.withLock { owned.contains(id) }
    }

    private func save() {
        guard let key else { return }
        if let data = try? JuneCoding.makeEncoder().encode(entries) { UserDefaults.standard.set(data, forKey: key) }
        if let data = try? JuneCoding.makeEncoder().encode(owned) { UserDefaults.standard.set(data, forKey: key + ".owned") }
    }
}

/// Does the tasks the server queued for this phone, one at a time, and reports each. A second call while one is
/// running joins it, and the running one reads the queue once more before it ends, so nothing waits for the next trigger.
actor PhoneTaskRunner {
    private let reminders: any ReminderStore
    private let calendar: any CalendarStore
    private let ledger: PhoneTaskLedger
    private var running: Task<PhoneTaskOutcome, Never>?
    private var again = false
    /// Ingest ids of calendar items a task just moved or removed: the server's schedule still holds them under the old key.
    private var retired: [String] = []

    init(reminders: any ReminderStore, ledger: PhoneTaskLedger, calendar: any CalendarStore = MemoryCalendarStore()) {
        self.reminders = reminders
        self.calendar = calendar
        self.ledger = ledger
    }

    /// `canAskForAccess` is true while the app is on screen, where the system's Reminders prompt can show.
    /// `stillCurrent` says whether `server` is still the one the phone is paired with. It is checked before each batch
    /// and each task, so a run stops as soon as the user switches servers.
    func run(server: any PhoneTaskServer, canAskForAccess: Bool = true,
             stillCurrent: @escaping @Sendable () async -> Bool = { true }) async -> PhoneTaskOutcome {
        if let running {
            again = true
            return await running.value
        }
        let work = Task { await self.drain(server: server, canAskForAccess: canAskForAccess, stillCurrent: stillCurrent) }
        running = work
        let outcome = await work.value
        running = nil
        return outcome
    }

    private func drain(server: any PhoneTaskServer, canAskForAccess: Bool,
                       stillCurrent: @escaping @Sendable () async -> Bool) async -> PhoneTaskOutcome {
        var total = PhoneTaskOutcome()
        repeat {
            again = false
            guard await stillCurrent() else { break }
            total.add(await pass(server: server, canAskForAccess: canAskForAccess, stillCurrent: stillCurrent))
        } while again
        return total
    }

    private func pass(server: any PhoneTaskServer, canAskForAccess: Bool,
                      stillCurrent: @escaping @Sendable () async -> Bool) async -> PhoneTaskOutcome {
        var outcome = PhoneTaskOutcome()
        // Older servers have no such route, and a server without the Reminders source has nothing for us.
        guard let tasks = try? await server.phoneTasks(), !tasks.isEmpty, await stillCurrent() else { return outcome }

        // Reminders and the calendar are two permissions: each is looked at once, when a task of its kind comes.
        var remindersAccess: ReminderAccess?
        var calendarAccess: ReminderAccess?

        for task in tasks {
            // The user switched servers meanwhile: nothing more from the old one touches Reminders.
            guard await stillCurrent() else { break }
            guard task.kind != .unknown else { continue }   // a kind this app doesn't know: left for a newer one
            if let known = ledger.entry(for: task.id) {
                // Done before, and the server still has it: only the report is missing.
                _ = try? await server.reportPhoneTask(id: task.id, report: known.report)
                count(known.report, into: &outcome, changed: false)
                continue
            }
            let access: ReminderAccess
            if task.kind.isCalendar {
                if calendarAccess == nil {
                    var found = await calendar.access()
                    if found == .notAsked, canAskForAccess, await calendar.requestAccess() { found = .granted }
                    calendarAccess = found
                }
                access = calendarAccess ?? .denied
            } else {
                if remindersAccess == nil {
                    var found = await reminders.access()
                    if found == .notAsked, canAskForAccess, await reminders.requestAccess() { found = .granted }
                    remindersAccess = found
                }
                access = remindersAccess ?? .denied
            }
            let report: PhoneTaskReport
            switch access {
            case .granted:
                report = await perform(task)
            case .denied:
                report = PhoneTaskReport(status: .failed, error: task.kind.isCalendar ? CalendarStoreError.denied.report
                                                                                      : ReminderStoreError.denied.userMessage)
            case .notAsked:
                outcome.skipped += 1
                continue
            }
            ledger.record(task.id, kind: task.kind, report: report)
            _ = try? await server.reportPhoneTask(id: task.id, report: report)
            if !retired.isEmpty {
                let keys = retired
                retired = []
                await server.retireCalendarEvents(keys: keys)
            }
            count(report, into: &outcome, changed: task.kind != .unknown, calendar: task.kind.isCalendar)
        }
        return outcome
    }

    private func count(_ report: PhoneTaskReport, into outcome: inout PhoneTaskOutcome, changed: Bool, calendar: Bool = false) {
        if report.status == .done {
            outcome.done += 1
            if calendar { outcome.changedEvents = outcome.changedEvents || changed }
            else { outcome.changedReminders = outcome.changedReminders || changed }
        } else {
            outcome.failed += 1
        }
    }

    private func fail(_ text: String) -> PhoneTaskReport { PhoneTaskReport(status: .failed, error: text) }

    private func perform(_ task: PhoneTask) async -> PhoneTaskReport {
        do {
            switch task.kind {
            case .reminderAdd: return try await add(task.reminder)
            case .reminderDone: return try await done(task.reminder)
            case .reminderRemove: return try await remove(task.reminder)
            case .eventAdd: return try await addEvent(task.event)
            case .eventChange: return try await changeEvent(task.event)
            case .eventRemove: return try await removeEvent(task.event)
            case .unknown: return fail("This phone cannot do that yet.")
            }
        } catch let error as CalendarStoreError {
            return fail(error.report)
        } catch {
            return fail(error.userMessage)
        }
    }

    // MARK: Calendar (contract 0.11)

    private func addEvent(_ event: PhoneTask.Event?) async throws -> PhoneTaskReport {
        guard let event else { return fail("The task has no event.") }
        switch event.newEvent() {
        case .failure(let reason): return fail(reason.report)
        case .success(let new):
            let made = try await calendar.add(new)       // nobody is invited
            return PhoneTaskReport(status: .done, externalId: made.id)
        }
    }

    private func changeEvent(_ event: PhoneTask.Event?) async throws -> PhoneTaskReport {
        guard let id = event?.externalId, !id.isEmpty, let event else { return fail("The task has no event.") }
        switch event.change() {
        case .failure(let reason): return fail(reason.report)
        case .success(let change):
            if change.isEmpty {
                guard let current = try await calendar.event(id: id) else { return fail(CalendarStoreError.notFound.report) }
                return PhoneTaskReport(status: .done, externalId: current.id)
            }
            let before = try await calendar.event(id: id)
            guard let updated = try await calendar.change(id: id, change) else { return fail(CalendarStoreError.notFound.report) }
            // The ingest id has the start in it: a move gives the event a new one, and the old one has to go.
            if let before, before.start != updated.start { retired.append(EventID.ingestKey(id: before.id, start: before.start)) }
            return PhoneTaskReport(status: .done, externalId: updated.id)
        }
    }

    private func removeEvent(_ event: PhoneTask.Event?) async throws -> PhoneTaskReport {
        guard let id = event?.externalId, !id.isEmpty else { return fail("The task has no event.") }
        let before = try await calendar.event(id: id)
        if try await calendar.remove(id: id), let before { retired.append(EventID.ingestKey(id: before.id, start: before.start)) }   // already gone is fine
        return PhoneTaskReport(status: .done, externalId: EventID.normalize(id))
    }

    private func add(_ reminder: PhoneTask.Reminder?) async throws -> PhoneTaskReport {
        guard let title = reminder?.title?.trimmingCharacters(in: .whitespacesAndNewlines), !title.isEmpty else {
            return fail("The reminder has no title.")
        }
        var due: ReminderDue?
        if let text = reminder?.due, !text.isEmpty {
            guard let parsed = ReminderDue.parse(text) else { return fail("Could not read the due date.") }
            due = parsed
        }
        let item = try await reminders.add(NewReminder(title: title, list: reminder?.list, due: due, notes: reminder?.notes,
                                                       priority: reminder?.priority ?? .none))
        return PhoneTaskReport(status: .done, externalId: item.id)
    }

    private func done(_ reminder: PhoneTask.Reminder?) async throws -> PhoneTaskReport {
        guard let id = reminder?.externalId, !id.isEmpty else { return fail("The task has no reminder.") }
        guard let item = try await reminders.complete(id: id) else { return fail("Could not find that reminder.") }
        return PhoneTaskReport(status: .done, externalId: item.id)
    }

    private func remove(_ reminder: PhoneTask.Reminder?) async throws -> PhoneTaskReport {
        guard let id = reminder?.externalId, !id.isEmpty else { return fail("The task has no reminder.") }
        // June never removes your own reminders, whatever the server says.
        guard ledger.juneAdded(id) else { return fail("June did not add that reminder.") }
        _ = try await reminders.remove(id: id)   // already gone is fine
        return PhoneTaskReport(status: .done, externalId: ReminderID.normalize(id))
    }
}

extension Notification.Name {
    /// Posted when phone tasks changed the Reminders app, so open screens read it again.
    static let juneRemindersChanged = Notification.Name("JuneRemindersChanged")
}

/// The one way to run the phone tasks: when the app opens or comes to the front, after a Today card's server
/// action, in a background refresh, and on a silent push (`PhoneTasks.wants(userInfo)`).
enum PhoneTasks {
    /// For real use: EventKit, and a ledger kept on the phone.
    static let live = PhoneTaskRunner(reminders: EventKitReminderStore.shared, ledger: PhoneTaskLedger(key: "JunePhoneTaskLedger"),
                                      calendar: EventKitCalendarStore.shared)
    /// For sample mode: reminders in memory, so nothing touches the real Reminders app.
    static let sample = PhoneTaskRunner(reminders: ReminderBackends.sample, ledger: PhoneTaskLedger(), calendar: CalendarBackends.sample)

    @MainActor private static weak var app: AppStore?

    /// Called once at launch, so `run()` can find the connection in use.
    @MainActor static func attach(_ app: AppStore) { self.app = app }

    /// Reads the queue and does what is in it. Safe to call from anywhere, any number of times (a call during a run
    /// joins it). Does nothing without a connection. Shows the Reminders permission prompt only while the app is on screen.
    /// With a `deadline` it stops starting batches and tasks once the time is up (a task already under way finishes, and
    /// what it didn't reach stays queued on the server, since nothing is reported before it is done).
    @discardableResult
    static func run(until deadline: Date? = nil) async -> PhoneTaskOutcome {
        let setup = await MainActor.run { () -> (api: (any JuneAPI)?, sample: Bool, active: Bool, version: Int) in
            guard let app, app.useSampleData || app.isPaired else { return (nil, false, false, 0) }
            return (app.api, app.useSampleData, UIApplication.shared.applicationState == .active, app.apiVersion)
        }
        guard let api = setup.api else { return PhoneTaskOutcome() }
        let version = setup.version
        let current: @Sendable () async -> Bool = {
            if let deadline, Date() >= deadline { return false }
            return await MainActor.run { app?.apiVersion == version && app?.api != nil }
        }
        let outcome = await (setup.sample ? sample : live).run(server: api, canAskForAccess: setup.active, stillCurrent: current)
        if outcome.changedReminders {
            await MainActor.run { NotificationCenter.default.post(name: .juneRemindersChanged, object: nil) }
        }
        return outcome
    }

    /// True for a silent push that says the phone has tasks: `{"june": {"tasks": true}}`.
    static func wants(_ userInfo: [AnyHashable: Any]) -> Bool {
        (userInfo["june"] as? [String: Any])?["tasks"] as? Bool == true
    }

    // MARK: Background refresh

    /// The identifier listed under `BGTaskSchedulerPermittedIdentifiers` in project.yml.
    static var refreshIdentifier: String { (Bundle.main.bundleIdentifier ?? "io.github.gi-os.june") + ".tasks" }

    /// Asks iOS for a background refresh soon (it decides when). Sample mode and unpaired phones don't need one.
    @MainActor static func scheduleRefresh() {
        guard let app, !app.useSampleData, app.isPaired else { return }
        let request = BGAppRefreshTaskRequest(identifier: refreshIdentifier)
        request.earliestBeginDate = Date(timeIntervalSinceNow: 15 * 60)
        try? BGTaskScheduler.shared.submit(request)
    }
}
