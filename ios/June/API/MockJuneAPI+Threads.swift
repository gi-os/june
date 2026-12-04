import Foundation

/// Sample threads, queue and steer (contract 0.11). One lane per thread: June answers one message at a time, the rest
/// wait in order, and a steer note reaches the reply in progress.
final class MockThreadsState: @unchecked Sendable {
    static let shared = MockThreadsState()
    private let lock = NSLock()
    private func locked<T>(_ body: () throws -> T) rethrows -> T { lock.lock(); defer { lock.unlock() }; return try body() }

    struct Waiting: Sendable { var id: String; var text: String; var at: Date }

    private var threads: [ChatThread] = []
    private var messages: [String: [Message]] = [:]
    private var working: [String: String] = [:]          // lane -> the message being answered
    private var waiting: [String: [Waiting]] = [:]       // lane -> messages waiting, in order
    private var notes: [String: [Steer]] = [:]           // lane -> steer notes not read yet
    private var counter = 0

    init() {
        seed()
        // `-JuneBusy YES` (Debug builds only, for UI tests and screenshots): June is mid-answer in the chat and in the sample
        // thread and never finishes, so a message sent meanwhile waits in line.
        if LaunchFlags.bool("JuneBusy") { locked { working["main"] = "msg_busy_main"; working["thr_sample"] = "msg_busy_thread" } }
    }

    func reset() {
        locked {
            threads = []; messages = [:]; working = [:]; waiting = [:]; notes = [:]; counter = 0
        }
        seed()
    }

    /// One thread that started from a message in the sample chat, so the list and the "replies" line aren't empty.
    private func seed() {
        locked {
            let at = MockJuneAPI.at("2026-11-24", 9, 5)
            threads = [ChatThread(id: "thr_sample", title: "About: Model server setup",
                                  from: .init(kind: .message, id: "msg_3", title: "Last Tuesday. SSH was off"),
                                  createdAt: at, updatedAt: at.addingTimeInterval(120), count: 2)]
            messages["thr_sample"] = [
                Message(id: "msg_t1", role: .you, text: "Which address did it have?", createdAt: at,
                        memory: [], tools: [], skills: [], model: nil),
                Message(id: "msg_t2", role: .june, text: "It moved to the one ending in .42. I saved it on the model server page.",
                        createdAt: at.addingTimeInterval(60), memory: [], tools: [], skills: [], model: "local-model"),
            ]
        }
    }

    // MARK: Threads

    /// Like the real server: asking for archived ones also returns the active ones, so the app has to tell them apart.
    func list(archived: Bool) -> [ChatThread] {
        locked { threads.filter { archived || ($0.archived ?? false) == false }.sorted { ($0.updatedAt ?? .distantPast) > ($1.updatedAt ?? .distantPast) } }
    }

    func thread(_ id: String) -> ChatThread? { locked { threads.first { $0.id == id } } }

    /// The thread for a message or card, made once.
    func thread(for from: ChatThread.From, title: String?) -> ChatThread? {
        locked {
            if let existing = threads.first(where: { $0.from.kind == from.kind && $0.from.id == from.id }) { return existing }
            guard let title else { return nil }
            counter += 1
            let made = ChatThread(id: "thr_new\(counter)", title: "About: \(title)", from: .init(kind: from.kind, id: from.id, title: title),
                                  createdAt: .now, updatedAt: .now, count: 0)
            threads.append(made)
            return made
        }
    }

    func patch(_ id: String, title: String?, archived: Bool?) -> ChatThread? {
        locked {
            guard let i = threads.firstIndex(where: { $0.id == id }) else { return nil }
            if let title { threads[i].title = title }
            if let archived { threads[i].archived = archived ? true : nil }
            return threads[i]
        }
    }

    func history(_ thread: String) -> [Message] { locked { messages[thread] ?? [] } }

    func links(forMessage id: String) -> [ThreadLink]? {
        let found = locked { threads.filter { $0.from.kind == .message && $0.from.id == id && $0.archived != true } }
        return found.isEmpty ? nil : found.map { ThreadLink(id: $0.id, title: $0.title, count: $0.count) }
    }

    func cardThreadID(_ cardID: String) -> String? { locked { threads.first { $0.from.kind == .card && $0.from.id == cardID }?.id } }

    func keep(_ message: Message, in thread: String) {
        locked {
            messages[thread, default: []].append(message)
            if let i = threads.firstIndex(where: { $0.id == thread }) {
                threads[i].count = (threads[i].count ?? 0) + 1
                threads[i].updatedAt = .now
                threads[i].archived = nil   // sending to one brings it back
            }
        }
    }

    // MARK: Lanes

    /// Takes a place in the lane. 0 means June starts on it now; 1 or more is its place in line.
    func enter(lane: String, id: String, text: String) -> Int {
        locked {
            if working[lane] == nil && (waiting[lane] ?? []).isEmpty { working[lane] = id; return 0 }
            waiting[lane, default: []].append(Waiting(id: id, text: text, at: .now))
            return waiting[lane]!.count
        }
    }

    /// True once it is this message's turn (June starts on it now). False if it was taken back.
    enum Turn { case now, wait, gone }
    func turn(lane: String, id: String) -> Turn {
        locked {
            if working[lane] == id { return .now }
            guard var line = waiting[lane], let i = line.firstIndex(where: { $0.id == id }) else { return .gone }
            if working[lane] == nil, i == 0 { line.remove(at: 0); waiting[lane] = line; working[lane] = id; return .now }
            return .wait
        }
    }

    func position(lane: String, id: String) -> Int? { locked { waiting[lane]?.firstIndex { $0.id == id }.map { $0 + 1 } } }

    func finish(lane: String, id: String) {
        locked {
            if working[lane] == id { working[lane] = nil }
            // Notes June never read become your next message, first in line (the contract's `sent`).
            notes[lane] = nil
        }
    }

    func queue(lane: String) -> ChatQueue {
        locked {
            ChatQueue(thread: lane, working: working[lane] != nil, replyTo: working[lane],
                      items: (waiting[lane] ?? []).enumerated().map {
                          .init(id: $0.element.id, text: $0.element.text, images: nil, createdAt: $0.element.at, position: $0.offset + 1)
                      })
        }
    }

    enum CancelResult { case taken, started, unknown }
    func cancel(id: String) -> CancelResult {
        locked {
            for lane in waiting.keys {
                if let i = waiting[lane]?.firstIndex(where: { $0.id == id }) { waiting[lane]?.remove(at: i); return .taken }
            }
            if working.values.contains(id) { return .started }
            return .unknown
        }
    }

    // MARK: Steer

    enum SteerResult { case added(Steer), notWorking, tooMany, tooLong }
    func addSteer(_ text: String, lane: String) -> SteerResult {
        locked {
            guard working[lane] != nil else { return .notWorking }
            guard text.count <= SteerLimits.longest else { return .tooLong }
            guard (notes[lane] ?? []).count < SteerLimits.mostWaiting else { return .tooMany }
            counter += 1
            let note = Steer(id: "stn_\(counter)", text: text, status: .waiting, at: .now)
            notes[lane, default: []].append(note)
            return .added(note)
        }
    }

    /// The notes June reads before her next step.
    func takeNotes(lane: String) -> [Steer] {
        locked {
            let taken = notes[lane] ?? []
            notes[lane] = []
            return taken.map { var n = $0; n.status = .read; return n }
        }
    }
}

extension MockJuneAPI {
    private static let threadNotFound = JuneAPIError.server(status: 404, code: "not_found", message: "Not found")
    private static func conflict(_ text: String) -> JuneAPIError { .server(status: 409, code: "conflict", message: text) }

    func threads(archived: Bool) async throws -> [ChatThread] {
        try? await Task.sleep(nanoseconds: 80_000_000)
        return MockThreadsState.shared.list(archived: archived)
    }

    func createThread(from: ChatThread.From) async throws -> ChatThread {
        try? await Task.sleep(nanoseconds: 100_000_000)
        var title: String?
        switch from.kind {
        case .card: title = MockState.shared.allCards().first { $0.id == from.id }?.title
        case .message:
            let main = try await chatMessages(before: nil, limit: 200, thread: nil)
            title = main.first { $0.id == from.id }?.text
                ?? MockThreadsState.shared.list(archived: false).flatMap { MockThreadsState.shared.history($0.id) }.first { $0.id == from.id }?.text
        }
        title = title ?? from.title                    // a photo with no words: the app's hint
        if let short = title, short.count > 40 { title = String(short.prefix(40)) + "…" }
        guard let made = MockThreadsState.shared.thread(for: from, title: title) else { throw Self.threadNotFound }
        return made
    }

    func patchThread(id: String, title: String?, archived: Bool?) async throws -> ChatThread {
        try? await Task.sleep(nanoseconds: 80_000_000)
        guard let t = MockThreadsState.shared.patch(id, title: title, archived: archived) else { throw Self.threadNotFound }
        return t
    }

    func chatQueue(thread: String?) async throws -> ChatQueue {
        try? await Task.sleep(nanoseconds: 60_000_000)
        return MockThreadsState.shared.queue(lane: thread ?? "main")
    }

    func cancelQueued(id: String) async throws {
        try? await Task.sleep(nanoseconds: 60_000_000)
        switch MockThreadsState.shared.cancel(id: id) {
        case .taken: return
        case .started: throw Self.conflict("June has started on it")
        case .unknown: throw Self.threadNotFound
        }
    }

    func steer(text: String, thread: String?) async throws -> Steer {
        try? await Task.sleep(nanoseconds: 80_000_000)
        switch MockThreadsState.shared.addSteer(text, lane: thread ?? "main") {
        case .added(let note): return note
        case .notWorking: throw Self.conflict("June isn't working on a reply there. Send a message instead")
        case .tooMany: throw Self.conflict("Too many notes are waiting")
        case .tooLong: throw JuneAPIError.server(status: 422, code: "invalid_request", message: "That note is too long")
        }
    }

    func steerTask(id: String, text: String) async throws -> Steer {
        try? await Task.sleep(nanoseconds: 80_000_000)
        return Steer(id: "stn_task_\(id)", text: text, status: .waiting, at: .now)
    }

    func replyStream(messageID: String) -> AsyncThrowingStream<ChatEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                // Answered already: the stored reply, then done. Otherwise wait for its turn and finish.
                let found = MockThreadsState.shared.list(archived: false).flatMap { MockThreadsState.shared.history($0.id) }
                if let index = found.firstIndex(where: { $0.id == messageID }), index + 1 < found.count, found[index + 1].role == .june {
                    continuation.yield(.done(found[index + 1]))
                }
                continuation.finish()
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }
}
