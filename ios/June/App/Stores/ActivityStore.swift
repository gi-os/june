import Foundation
import Observation

/// What June Did: the changes June made, newest first, with Undo.
@MainActor
@Observable
final class ActivityStore {
    private(set) var items: [Activity] = []
    /// True while older items are left on the server.
    private(set) var more = false
    private(set) var isLoading = false
    private(set) var isLoadingMore = false
    /// True once a load has finished, so the empty state doesn't flash while the first one runs.
    private(set) var hasLoaded = false
    /// Why the last load failed. Nil while the list shows fine.
    private(set) var loadError: String?
    /// Items with an undo in flight.
    private(set) var undoing: Set<String> = []
    /// A line under an item whose undo didn't work.
    private(set) var notices: [String: String] = [:]

    /// Run once an Undo has gone through. The app sets it to do the phone's tasks right away, so an undone reminder change
    /// reaches the Reminders app at once.
    @ObservationIgnored var afterUndo: (@MainActor () async -> Void)?

    static let pageSize = 50
    static let cantUndo = "This can no longer be undone."

    @ObservationIgnored private let resolveAPI: @MainActor () -> (any JuneAPI)?
    @ObservationIgnored private var generation = 0
    init(app: AppStore) { resolveAPI = { [unowned app] in app.api } }
    init(api: any JuneAPI) { resolveAPI = { api } }

    func reset() {
        items = []; more = false; isLoading = false; isLoadingMore = false; hasLoaded = false
        loadError = nil; undoing = []; notices = [:]
        generation += 1
    }

    /// The first page, again each time the page opens. A failure keeps what is shown.
    func load() async {
        guard let api = resolveAPI() else {
            loadError = JuneAPIError.notConfigured.localizedDescription
            hasLoaded = true
            return
        }
        generation += 1
        let mine = generation
        isLoading = true
        defer { if generation == mine { isLoading = false } }
        do {
            let page = try await api.activity(before: nil, limit: Self.pageSize)
            guard generation == mine else { return }
            items = page.items
            more = page.more ?? false
            loadError = nil
        } catch {
            guard generation == mine, !error.isCancellation else { return }
            loadError = error.userMessage
        }
        hasLoaded = true
    }

    /// Older items, after the last one on screen.
    func loadMore() async {
        guard more, !isLoadingMore, !isLoading, let last = items.last, let api = resolveAPI() else { return }
        let mine = generation
        isLoadingMore = true
        defer { if generation == mine { isLoadingMore = false } }
        do {
            let page = try await api.activity(before: last.id, limit: Self.pageSize)
            guard generation == mine else { return }
            let known = Set(items.map(\.id))
            items += page.items.filter { !known.contains($0.id) }
            more = page.more ?? false
            loadError = nil
        } catch {
            guard generation == mine, !error.isCancellation else { return }
            loadError = error.userMessage
        }
    }

    /// Undoes one change. The item comes back with `undone_at`; a 409 means it's too late.
    func undo(_ item: Activity) async {
        guard item.undo != nil, !item.isUndone, !undoing.contains(item.id), let api = resolveAPI() else { return }
        let mine = generation
        undoing.insert(item.id)
        notices[item.id] = nil
        defer { if generation == mine { undoing.remove(item.id) } }
        do {
            let updated = try await api.undoActivity(id: item.id)
            guard generation == mine else { return }
            replace(updated)
            await afterUndo?()
        } catch {
            guard generation == mine, !error.isCancellation else { return }
            if case JuneAPIError.server(let status, _, _) = error, status == 409 {
                // Too late. Drop the button, so it can't be tried again.
                if let index = items.firstIndex(where: { $0.id == item.id }) { items[index].undo = nil }
                notices[item.id] = Self.cantUndo
            } else {
                notices[item.id] = error.userMessage
            }
        }
    }

    private func replace(_ item: Activity) {
        guard let index = items.firstIndex(where: { $0.id == item.id }) else { return }
        items[index] = item
        // An undone item with no `undone_at` from an older server still shows as undone.
        if items[index].undoneAt == nil, items[index].undo == nil { items[index].undoneAt = .now }
    }
}

/// The items of one calendar day, newest first.
struct ActivityDay: Identifiable, Equatable {
    let start: Date
    let items: [Activity]
    var id: Date { start }

    /// Groups a newest-first list by the calendar day it happened on, keeping the order.
    static func group(_ items: [Activity], calendar: Calendar = .current) -> [ActivityDay] {
        var days: [ActivityDay] = []
        for item in items {
            let start = calendar.startOfDay(for: item.at)
            if let last = days.last, last.start == start {
                days[days.count - 1] = ActivityDay(start: start, items: last.items + [item])
            } else {
                days.append(ActivityDay(start: start, items: [item]))
            }
        }
        return days
    }

    func title(now: Date = .now, calendar: Calendar = .current) -> String {
        if calendar.isDate(start, inSameDayAs: now) { return "Today" }
        if let yesterday = calendar.date(byAdding: .day, value: -1, to: now), calendar.isDate(start, inSameDayAs: yesterday) {
            return "Yesterday"
        }
        let sameYear = calendar.component(.year, from: start) == calendar.component(.year, from: now)
        // The calendar's own time zone, so a day is named the way it was grouped.
        let style = Date.FormatStyle(locale: calendar.locale ?? .current, calendar: calendar, timeZone: calendar.timeZone)
            .weekday(.wide).month(.wide).day()
        return start.formatted(sameYear ? style : style.year())
    }
}
