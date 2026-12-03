import Foundation
#if canImport(ActivityKit) && !targetEnvironment(macCatalyst)
@preconcurrency import ActivityKit
#endif

/// Live Activities the app starts while it is open (contract 0.11): an order, or a Desk task that is working.
/// What to show is worked out here, away from ActivityKit, so it can be tested.
enum LivePlan {
    struct Plan: Equatable {
        /// The app's own id for the activity (what `PUT /live/{id}` names it).
        var id: String
        var attributes: JuneLiveAttributes
        var state: JuneLiveAttributes.ContentState
        var cardId: String?
        var taskId: String?
    }

    static func activityID(card id: String) -> String { "card_" + id }
    static func activityID(task id: String) -> String { "task_" + id }

    /// A card with an order view: "Order from <merchant>", the step names, and where it is now.
    static func plan(for card: Card) -> Plan? {
        guard case .order(let order)? = card.view, !order.steps.isEmpty else { return nil }
        // The card counts steps from 0; a Live Activity's `step` counts from 1 (which of `steps` is the current one).
        let index = min(max(order.step, 0), order.steps.count - 1)
        let finished = index == order.steps.count - 1
        return Plan(id: activityID(card: card.id),
                    attributes: JuneLiveAttributes(title: "Order from \(order.merchant)", steps: order.steps, link: "june://today"),
                    state: .init(status: finished ? .done : .working, step: index + 1),
                    cardId: card.id, taskId: nil)
    }

    /// A Desk task that is working or needs you. A finished one has no activity.
    static func plan(for task: DeskTask) -> Plan? {
        let status: JuneLiveAttributes.ContentState.Status
        switch task.status {
        case .working: status = .working
        case .needsYou: status = .needsYou
        case .done, .failed: return nil
        }
        return Plan(id: activityID(task: task.id), attributes: JuneLiveAttributes(title: task.title, steps: nil, link: "june://desk"),
                    state: .init(status: status), cardId: nil, taskId: task.id)
    }

    /// What has to happen to go from the activities now running to what the cards and tasks say.
    struct Changes: Equatable {
        var start: [Plan] = []
        var update: [Plan] = []
        /// Ids of activities whose card or task is gone or finished.
        var end: [String] = []
    }

    static func changes(running: [String: JuneLiveAttributes.ContentState], plans: [Plan]) -> Changes {
        var out = Changes()
        let wanted = Dictionary(plans.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
        for plan in plans {
            if let state = running[plan.id] {
                if state != plan.state { out.update.append(plan) }
            } else if !plan.state.isFinished {
                out.start.append(plan)       // never start one for something already done
            }
        }
        for (id, state) in running where wanted[id] == nil || (wanted[id]?.state.isFinished == true && !state.isFinished) {
            out.end.append(id)
        }
        // A plan that finished ends its activity after its last update.
        for plan in out.update where plan.state.isFinished { out.end.append(plan.id) }
        return out.sorted()
    }
}

private extension LivePlan.Changes {
    func sorted() -> LivePlan.Changes {
        LivePlan.Changes(start: start.sorted { $0.id < $1.id }, update: update.sorted { $0.id < $1.id }, end: Array(Set(end)).sorted())
    }
}

/// ActivityKit behind a small protocol, so the store is tested without the system.
@MainActor
protocol LiveActivityHost {
    func request(_ plan: LivePlan.Plan) async -> String?
    func update(id: String, _ state: JuneLiveAttributes.ContentState) async
    func end(id: String) async
    /// Update tokens, as hex, as ActivityKit makes them (it can make a new one while the activity runs).
    func tokens(id: String) -> AsyncStream<String>
}

/// Starts, updates and ends the app's Live Activities, and tells the server about them.
@MainActor
final class LiveActivityStore {
    private let host: any LiveActivityHost
    private let resolveAPI: @MainActor () -> (any JuneAPI)?
    private(set) var running: [String: JuneLiveAttributes.ContentState] = [:]
    private var watchers: [String: Task<Void, Never>] = [:]

    init(host: any LiveActivityHost, resolveAPI: @escaping @MainActor () -> (any JuneAPI)?) {
        self.host = host; self.resolveAPI = resolveAPI
    }

    /// Looks at what is on Today and what the Desk is doing, and brings the activities in line.
    func sync(cards: [Card], tasks: [DeskTask]) async {
        let plans = cards.compactMap(LivePlan.plan(for:)) + tasks.compactMap(LivePlan.plan(for:))
        let changes = LivePlan.changes(running: running, plans: plans)
        for plan in changes.start {
            guard await host.request(plan) != nil else { continue }       // Live Activities off, or the system said no
            running[plan.id] = plan.state
            watch(plan)
        }
        for plan in changes.update {
            running[plan.id] = plan.state
            await host.update(id: plan.id, plan.state)
        }
        for id in changes.end { await finish(id) }
    }

    /// Ends everything, and tells the server (a new connection, or June going away).
    func endAll() async { for id in Array(running.keys) { await finish(id) } }

    private func finish(_ id: String) async {
        watchers[id]?.cancel()
        watchers[id] = nil
        guard running[id] != nil else { return }
        running[id] = nil
        await host.end(id: id)
        try? await resolveAPI()?.endLiveActivity(id: id)
    }

    /// Sends each update token the system makes to the server, so it can push updates to this activity.
    private func watch(_ plan: LivePlan.Plan) {
        watchers[plan.id]?.cancel()
        let id = plan.id, cardId = plan.cardId, taskId = plan.taskId
        let tokens = host.tokens(id: id)
        watchers[id] = Task { [weak self] in
            for await token in tokens {
                guard let self, !Task.isCancelled else { return }
                try? await self.resolveAPI()?.registerLiveActivity(id: id, token: token, cardId: cardId, taskId: taskId)
            }
        }
    }
}

/// What the app starts activities with: the system's on the iPhone, nothing on the Mac.
@MainActor
enum LiveActivityHosts {
    static func system() -> any LiveActivityHost {
        #if canImport(ActivityKit) && !targetEnvironment(macCatalyst)
        ActivityKitHost()
        #else
        NoLiveActivityHost()
        #endif
    }
}

/// The Mac has no Live Activities: nothing starts, nothing is registered with the server.
@MainActor
final class NoLiveActivityHost: LiveActivityHost {
    func request(_ plan: LivePlan.Plan) async -> String? { nil }
    func update(id: String, _ state: JuneLiveAttributes.ContentState) async {}
    func end(id: String) async {}
    func tokens(id: String) -> AsyncStream<String> { AsyncStream { $0.finish() } }
}

#if canImport(ActivityKit) && !targetEnvironment(macCatalyst)
/// The real thing.
@MainActor
final class ActivityKitHost: LiveActivityHost {
    private var activities: [String: ActivityKit.Activity<JuneLiveAttributes>] = [:]

    func request(_ plan: LivePlan.Plan) async -> String? {
        guard ActivityAuthorizationInfo().areActivitiesEnabled else { return nil }
        do {
            let activity = try ActivityKit.Activity.request(attributes: plan.attributes, content: .init(state: plan.state, staleDate: nil), pushType: .token)
            activities[plan.id] = activity
            return plan.id
        } catch { return nil }
    }

    func update(id: String, _ state: JuneLiveAttributes.ContentState) async {
        await activities[id]?.update(.init(state: state, staleDate: nil))
    }

    func end(id: String) async {
        await activities[id]?.end(nil, dismissalPolicy: .default)
        activities[id] = nil
    }

    func tokens(id: String) -> AsyncStream<String> {
        guard let activity = activities[id] else { return AsyncStream { $0.finish() } }
        return AsyncStream { continuation in
            let task = Task {
                for await data in activity.pushTokenUpdates { continuation.yield(PushRegistration.hex(data)) }
                continuation.finish()
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }
}
#endif
