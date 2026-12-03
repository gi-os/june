import Foundation
import Observation

/// One line of a task's thread.
enum ThreadItem: Identifiable {
    case step(id: Int, text: String)
    case message(Message)
    case approval(id: String, title: String, command: String, explain: String)

    var id: String {
        switch self {
        case .step(let id, _): "step-\(id)"
        case .message(let m): "message-\(m.id)"
        case .approval(let id, _, _, _): "approval-\(id)"
        }
    }
}

struct TaskChange: Identifiable, Hashable {
    let id: Int
    var label: String
    var before: String
    var after: String
}

/// What the events of one task add up to.
struct TaskThread {
    var items: [ThreadItem] = []
    var changes: [TaskChange] = []
    var status: DeskTask.Status = .working
    /// What a task in `needs_you` waits for besides an approval (`browser`: for you, in June's browser), and until when.
    var waitingFor: String?
    var until: Date?
    /// Answers you gave in this app, by approval id.
    var answers: [String: ApprovalRequest.Decision] = [:]
    var failure: String?
    var counter = 0
}

/// Desk: your tasks, the agents that can run them and the thread of the one you opened.
@MainActor
@Observable
final class DeskStore {
    private(set) var tasks: [DeskTask] = []
    private(set) var agents: [Agent] = []
    private(set) var isLoading = false
    private(set) var threads: [String: TaskThread] = [:]
    /// Approval ids with a decision in flight.
    private(set) var deciding: Set<String> = []
    var errorMessage: String?

    @ObservationIgnored private unowned let app: AppStore
    /// Which reading of a task's stream is the current one. A reading that finds it is not the current one stops, so two
    /// of them at once (the page made anew while the first is still running) never add each line twice.
    @ObservationIgnored private var followTokens: [String: Int] = [:]
    init(app: AppStore) { self.app = app }

    func reset() {
        tasks = []; agents = []; threads = [:]; deciding = []; errorMessage = nil
        followTokens = followTokens.mapValues { $0 + 1 }   // a reading still running belongs to the old connection
    }

    private func client() throws -> any JuneAPI {
        guard let api = app.api else { throw JuneAPIError.notConfigured }
        return api
    }

    private func fail(_ error: Error) {
        if error.isCancellation { return }
        errorMessage = error.userMessage
    }

    func task(_ id: String) -> DeskTask? { tasks.first { $0.id == id } }
    func agent(_ id: String) -> Agent? { agents.first { $0.id == id } }
    func thread(_ id: String) -> TaskThread { threads[id] ?? TaskThread() }

    func load() async {
        isLoading = true
        defer { isLoading = false }
        do {
            let api = try client()
            async let t = api.tasks()
            async let a = api.agents()
            tasks = try await t.sorted { $0.updatedAt > $1.updatedAt }
            agents = try await a
            errorMessage = nil
        } catch { fail(error) }
    }

    @discardableResult
    func create(title: String, agentId: String, prompt: String) async -> DeskTask? {
        do {
            let created = try await client().createTask(CreateTaskRequest(title: title, agentId: agentId, prompt: prompt, images: nil))
            tasks.removeAll { $0.id == created.id }
            tasks.insert(created, at: 0)
            return created
        } catch { fail(error); return nil }
    }

    private func setStatus(_ id: String, _ status: DeskTask.Status, waitingFor: String? = nil, until: Date? = nil) {
        // What it waits for only holds while it needs you; the next status after you hand back has neither field.
        let waiting = status == .needsYou ? waitingFor : nil
        let stops = status == .needsYou ? until : nil
        if let i = tasks.firstIndex(where: { $0.id == id }) {
            tasks[i].status = status
            tasks[i].waitingFor = waiting
            tasks[i].until = stops
            tasks[i].updatedAt = .now
        }
        threads[id, default: TaskThread()].status = status
        threads[id, default: TaskThread()].waitingFor = waiting
        threads[id, default: TaskThread()].until = stops
    }

    /// Reads the task's stream from the start (the server replays it) until it ends, the view goes away, or another
    /// reading of the same task starts.
    func follow(_ id: String) async {
        let token = (followTokens[id] ?? 0) + 1
        followTokens[id] = token
        func current() -> Bool { followTokens[id] == token && !Task.isCancelled }
        let known = threads[id]?.answers ?? [:]
        threads[id] = TaskThread(answers: known)
        do {
            for try await event in try client().taskEvents(id: id) {
                guard current() else { return }
                apply(event, to: id)
            }
        } catch {
            if error.isCancellation || !current() { return }
            threads[id, default: TaskThread()].failure = "Could not load this task."
        }
    }

    func apply(_ event: TaskEvent, to id: String) {
        var t = threads[id] ?? TaskThread()
        t.counter += 1
        switch event {
        case .step(let text): t.items.append(.step(id: t.counter, text: text))
        case .message(let m): t.items.append(.message(m))
        case .approval(let aid, let title, let command, let explain):
            t.items.removeAll { if case .approval(let other, _, _, _) = $0 { return other == aid } else { return false } }
            t.items.append(.approval(id: aid, title: title, command: command, explain: explain))
        case .change(let label, let before, let after):
            t.changes.append(TaskChange(id: t.counter, label: label, before: before, after: after))
        case .status(let status, _, _): t.status = status
        }
        threads[id] = t
        if case .status(let status, let waitingFor, let until) = event { setStatus(id, status, waitingFor: waitingFor, until: until) }
    }

    func decide(taskId: String, approvalId: String, _ decision: ApprovalRequest.Decision) async {
        guard !deciding.contains(approvalId) else { return }
        deciding.insert(approvalId)
        defer { deciding.remove(approvalId) }
        // An approval asks for Face ID before it is sent. A denial doesn't.
        if decision == .approve {
            let result = await DeviceAuth.confirm("Approve this task step")
            guard result == .confirmed else { errorMessage = result.message; return }
        }
        do {
            try await client().decideApproval(taskId: taskId, approvalId: approvalId, decision: decision)
            threads[taskId, default: TaskThread()].answers[approvalId] = decision
            errorMessage = nil
        } catch { fail(error) }
    }
}
