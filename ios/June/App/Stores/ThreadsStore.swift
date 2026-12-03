import Foundation
import Observation

/// Side threads: the list, and starting one from a message or a card (contract 0.11, Threads).
@MainActor
@Observable
final class ThreadsStore {
    private(set) var threads: [ChatThread] = []
    private(set) var archived: [ChatThread] = []
    /// Nil until the first answer. False on a server older than 0.11: threads, queue and steer hide.
    private(set) var available: Bool?
    private(set) var isLoading = false
    private(set) var starting: Set<String> = []
    var errorMessage: String?
    /// The thread showing as a sheet.
    var open: ChatThread?

    /// The chat state of each thread opened, kept while the connection stays, so a message still waiting keeps its
    /// "Take back" when the sheet is closed and opened again.
    private var chats: [String: ThreadChatStore] = [:]

    /// The chat for a thread: the one already open or sending, or a new one.
    func chat(for id: String) -> ThreadChatStore {
        if let known = chats[id] { return known }
        let made = ThreadChatStore(threadID: id, resolver: resolveAPI)
        made.onConsent = { [weak self] consent in self?.app?.pendingConsent = consent }
        chats[id] = made
        return made
    }

    /// Threads this phone started or learned of, by what they started from, so a card or message says "Open thread".
    private(set) var byOrigin: [String: String] = [:]

    @ObservationIgnored private let resolveAPI: @MainActor () -> (any JuneAPI)?
    // Held strongly: the app doesn't hold this store, and a store that outlives its app (a test) must not read a dead one.
    @ObservationIgnored private var app: AppStore?
    @ObservationIgnored private var generation = 0
    init(app: AppStore) { self.app = app; resolveAPI = { app.api } }
    init(api: any JuneAPI) { resolveAPI = { api } }

    func reset() {
        threads = []; archived = []; available = nil; starting = []; errorMessage = nil; open = nil; byOrigin = [:]; chats = [:]
        generation += 1
        app?.chatQueueing = false
    }

    private func client() throws -> any JuneAPI {
        guard let api = resolveAPI() else { throw JuneAPIError.notConfigured }
        return api
    }

    private func remember(_ list: [ChatThread]) {
        for t in list { byOrigin["\(t.from.kind.rawValue):\(t.from.id)"] = t.id }
    }

    static func originKey(_ kind: ChatThread.From.Kind, _ id: String) -> String { "\(kind.rawValue):\(id)" }

    /// The id of the thread already started from this message or card, if this phone knows of one.
    func existing(_ kind: ChatThread.From.Kind, _ id: String) -> String? { byOrigin[Self.originKey(kind, id)] }

    func load() async {
        guard resolveAPI() != nil else { return }      // nothing to ask yet (no server, or not paired)
        let mine = generation
        isLoading = true
        defer { isLoading = false }
        do {
            let list = try await client().threads(archived: false)
            guard mine == generation else { return }
            threads = list
            remember(list)
            available = true
            // A server that has threads also has the queue: the chat lets messages wait.
            app?.chatQueueing = true
            errorMessage = nil
        } catch {
            guard mine == generation, !error.isCancellation else { return }
            if case JuneAPIError.server(let status, _, _) = error, status == 404 { available = false; return }
            errorMessage = error.userMessage
        }
    }

    func loadArchived() async {
        let mine = generation
        do {
            // The server's archived list may hold active threads too: only the archived ones belong in this section.
            let list = try await client().threads(archived: true).filter { $0.archived == true }
            guard mine == generation else { return }
            archived = list
            remember(list)
        } catch { if !error.isCancellation { errorMessage = error.userMessage } }
    }

    /// Opens the thread for a message or a card, making it the first time. One message or card has one thread.
    func start(_ kind: ChatThread.From.Kind, id: String, title: String?) async {
        let key = Self.originKey(kind, id)
        guard !starting.contains(key) else { return }
        starting.insert(key)
        defer { starting.remove(key) }
        do {
            let made = try await client().createThread(from: .init(kind: kind, id: id, title: title))
            remember([made])
            if !threads.contains(where: { $0.id == made.id }) { threads.insert(made, at: 0) }
            errorMessage = nil
            open = made
        } catch { if !error.isCancellation { errorMessage = error.userMessage } }
    }

    func show(_ thread: ChatThread) { open = thread }

    func rename(_ thread: ChatThread, to title: String) async {
        let trimmed = title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        await patch(thread, title: trimmed, archived: nil)
    }

    func archive(_ thread: ChatThread, _ on: Bool) async { await patch(thread, title: nil, archived: on) }

    private func patch(_ thread: ChatThread, title: String?, archived want: Bool?) async {
        do {
            let updated = try await client().patchThread(id: thread.id, title: title, archived: want)
            if let want {
                if want { threads.removeAll { $0.id == thread.id }; archived.insert(updated, at: 0) }
                else { archived.removeAll { $0.id == thread.id }; threads.insert(updated, at: 0) }
            } else if let i = threads.firstIndex(where: { $0.id == thread.id }) {
                threads[i] = updated
            }
            if open?.id == thread.id { open = updated }
            errorMessage = nil
        } catch { if !error.isCancellation { errorMessage = error.userMessage } }
    }
}
