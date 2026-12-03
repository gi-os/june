import Foundation

/// Sample notification settings and What June Did. Invented; edits and undos last until the app quits.
final class MockPushState: @unchecked Sendable {
    static let shared = MockPushState()
    private let lock = NSLock()

    private var settings = NotificationSettings(on: true, kinds: .init(), quiet: .standard, isPrivate: true)
    private var items: [Activity] = MockPushState.seedActivity()
    private var token: PushRegistration?
    private var delay: Duration = .zero

    /// Sample pages are short, so Show more has something to do.
    static let pageSize = 6

    private func locked<T>(_ body: () throws -> T) rethrows -> T { lock.lock(); defer { lock.unlock() }; return try body() }

    // MARK: Device

    /// Makes `PUT /devices/push` slow, for tests that switch servers while it runs.
    var registerDelay: Duration {
        get { locked { delay } }
        set { locked { delay = newValue } }
    }
    var registration: PushRegistration? { locked { token } }
    func register(_ registration: PushRegistration?) { locked { token = registration } }

    // MARK: Settings

    func currentSettings() -> NotificationSettings { locked { settings } }

    func update(_ patch: NotificationSettingsPatch) -> NotificationSettings {
        locked {
            if let on = patch.on { settings.on = on }
            if let kinds = patch.kinds { settings.kinds.apply(kinds) }
            if let isPrivate = patch.isPrivate { settings.isPrivate = isPrivate }
            switch patch.quiet {
            case .set(let quiet): settings.quiet = quiet
            case .clear: settings.quiet = nil
            case nil: break
            }
            return settings
        }
    }

    // MARK: Activity

    func page(before: String?, limit: Int) -> ActivityPage {
        locked {
            var start = 0
            if let before, let index = items.firstIndex(where: { $0.id == before }) { start = index + 1 }
            let count = min(max(limit, 1), Self.pageSize)
            let end = min(start + count, items.count)
            return ActivityPage(items: Array(items[start..<end]), more: end < items.count ? true : nil)
        }
    }

    /// Undoes an item. 409 when it can't be undone (it has no undo, or its time ran out); undoing twice changes nothing.
    func undo(_ id: String) throws -> Activity {
        try locked {
            guard let index = items.firstIndex(where: { $0.id == id }) else {
                throw JuneAPIError.server(status: 404, code: "not_found", message: "Not found")
            }
            if items[index].isUndone { return items[index] }
            guard let undo = items[index].undo, undo.until.map({ $0 > .now }) ?? true else {
                throw JuneAPIError.server(status: 409, code: "conflict", message: "This can't be undone anymore")
            }
            items[index].undoneAt = .now
            items[index].undo = nil
            return items[index]
        }
    }

    // MARK: Sample items

    private static func seedActivity() -> [Activity] {
        let calendar = DayKey.calendar
        func at(_ daysAgo: Int, _ hour: Int, _ minute: Int = 0) -> Date {
            let day = calendar.date(byAdding: .day, value: -daysAgo, to: calendar.startOfDay(for: .now)) ?? .now
            return calendar.date(bySettingHour: hour, minute: minute, second: 0, of: day) ?? day
        }
        return [
            Activity(id: "atv_filed", at: at(0, 7, 20), kind: .filed, title: "Filed 12 emails",
                     detail: "Receipts, travel and newsletters", why: "You asked me to keep your inbox tidy",
                     onHerOwn: true, undo: .init(label: "Put back")),
            Activity(id: "atv_budget", at: at(0, 6, 55), kind: .made, title: "Made the Budget app",
                     detail: "Spending by category, from your cards", why: "You connected your cards",
                     onHerOwn: true, link: "june://apps/app_budget", undo: .init(label: "Remove")),
            Activity(id: "atv_reminder", at: at(0, 6, 40), kind: .scheduled, title: "Set a reminder for Friday",
                     detail: "Pay the invoice", undo: .init(label: "Cancel")),
            Activity(id: "atv_sent", at: at(1, 18, 10), kind: .sent, title: "Sent the invoice reply",
                     detail: "To billing@example.com"),
            Activity(id: "atv_remembered", at: at(1, 12, 30), kind: .remembered, title: "Remembered that you run on weekday mornings",
                     why: "You mentioned it in chat", onHerOwn: true, undo: .init(label: "Forget")),
            Activity(id: "atv_undone", at: at(1, 9, 5), kind: .made, title: "Made a packing list",
                     detail: "For the trip on Friday", why: "You have a trip on your calendar", onHerOwn: true,
                     undoneAt: at(1, 9, 20)),
            // Its time to undo ran out: Undo answers 409, to try that message.
            Activity(id: "atv_expired", at: at(2, 20, 15), kind: .changed, title: "Moved 3 photos to Trips",
                     why: "They were taken on your last trip", onHerOwn: true,
                     undo: .init(label: "Put back", until: at(1, 20, 15))),
            Activity(id: "atv_connected", at: at(3, 10, 0), kind: .connected, title: "Connected Calendar",
                     undo: .init(label: "Disconnect")),
            Activity(id: "atv_ordered", at: at(4, 8, 5), kind: .bought, title: "Ordered a latte",
                     detail: "Corner Cafe, $6.75"),
            Activity(id: "atv_ran", at: at(5, 22, 0), kind: .ran, title: "Ran the weekly backup check",
                     detail: "All three backups are fresh", onHerOwn: true),
            Activity(id: "atv_removed", at: at(6, 9, 30), kind: .removed, title: "Removed 2 duplicate photos",
                     why: "They matched exactly", onHerOwn: true, undo: .init(label: "Put back")),
        ]
    }
}

extension MockJuneAPI {
    func registerPush(_ registration: PushRegistration) async throws {
        let wait = pushState.registerDelay
        if wait > .zero { try? await Task.sleep(for: wait) }
        pushState.register(registration)
    }
    func unregisterPush() async throws { pushState.register(nil) }

    func notificationSettings() async throws -> NotificationSettings {
        try? await Task.sleep(nanoseconds: 80_000_000)
        return pushState.currentSettings()
    }

    func patchNotificationSettings(_ patch: NotificationSettingsPatch) async throws -> NotificationSettings {
        try? await Task.sleep(nanoseconds: 80_000_000)
        return pushState.update(patch)
    }

    func activity(before: String?, limit: Int) async throws -> ActivityPage {
        try? await Task.sleep(nanoseconds: 120_000_000)
        return pushState.page(before: before, limit: limit)
    }

    func undoActivity(id: String) async throws -> Activity {
        try? await Task.sleep(nanoseconds: 200_000_000)
        return try pushState.undo(id)
    }
}
