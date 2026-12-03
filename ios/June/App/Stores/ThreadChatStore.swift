import Foundation
import Observation

/// One side thread open on screen: its messages, what waits, and steer notes (contract 0.11, Threads, queue and steer).
@MainActor
@Observable
final class ThreadChatStore {
    /// A message of yours that waits its turn, with its place in line.
    struct Waiting: Identifiable, Hashable, Sendable {
        var id: String
        var text: String
        var position: Int
    }

    let threadID: String
    private(set) var messages: [Message] = []
    private(set) var waiting: [Waiting] = []
    private(set) var steerNotes: [Steer] = []
    /// A reply is being written (or one of your messages is waiting for its turn).
    private(set) var working = false
    private(set) var isLoading = false
    var errorMessage: String?
    /// A cloud question (the server asks before a message goes to Claude). The screen shows the app's consent sheet.
    @ObservationIgnored var onConsent: (@MainActor (Consent) -> Void)?

    @ObservationIgnored private let resolveAPI: @MainActor () -> (any JuneAPI)?
    @ObservationIgnored private var streams = 0
    init(threadID: String, app: AppStore) { self.threadID = threadID; resolveAPI = { [unowned app] in app.api } }
    init(threadID: String, api: any JuneAPI) { self.threadID = threadID; resolveAPI = { api } }
    init(threadID: String, resolver: @escaping @MainActor () -> (any JuneAPI)?) { self.threadID = threadID; resolveAPI = resolver }

    private func client() throws -> any JuneAPI {
        guard let api = resolveAPI() else { throw JuneAPIError.notConfigured }
        return api
    }

    func load() async {
        // While a reply or a waiting message is in flight this store already has the latest; reading would drop it.
        guard !working else { return }
        isLoading = true
        defer { isLoading = false }
        do {
            messages = try await client().chatMessages(before: nil, limit: 50, thread: threadID)
            errorMessage = nil
        } catch { if !error.isCancellation { errorMessage = error.userMessage } }
    }

    /// Whether a note can be sent now: only while June is writing a reply here.
    var canSteer: Bool { working }

    // MARK: Sending

    /// Sends a message. If June is busy in this thread it waits its turn, and the stream says its place.
    func send(_ text: String) {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, let api = try? client() else { return }
        streams += 1
        working = true
        steerNotes.removeAll { $0.status != .waiting }   // notes from the last reply are done
        let local = "local_\(UUID().uuidString)"
        let pending = "pending_\(UUID().uuidString)"
        messages.append(Message(id: local, role: .you, text: trimmed, createdAt: .now, memory: [], tools: [], skills: [], model: nil,
                                thread: threadID))
        Task { await run(api: api, text: trimmed, local: local, pending: pending) }
    }

    private func run(api: any JuneAPI, text: String, local: String, pending: String) async {
        defer {
            streams -= 1
            if streams == 0 { working = false }
        }
        var waitingID: String?
        var started = false
        func ensurePending() {
            guard !started else { return }
            started = true
            messages.append(Message(id: pending, role: .june, text: "", createdAt: .now, memory: [], tools: [], skills: [], model: nil,
                                    thread: threadID))
        }
        func update(_ change: (inout Message) -> Void) {
            guard let i = messages.firstIndex(where: { $0.id == pending }) else { return }
            change(&messages[i])
        }
        do {
            for try await event in api.sendMessage(text: text, agent: nil, images: [], thread: threadID) {
                switch event {
                case .queued(let id, let position):
                    waitingID = id
                    if let i = waiting.firstIndex(where: { $0.id == id }) { waiting[i].position = position }
                    else { waiting.append(.init(id: id, text: text, position: position)) }
                case .steer(let note):
                    upsert(note)
                case .delta(let piece):
                    leaveQueue(waitingID)
                    ensurePending()
                    update { $0.text += piece }
                case .tool(let summary):
                    leaveQueue(waitingID); ensurePending()
                    update { $0.tools.append(.init(summary: summary)) }
                case .memory(let ref):
                    leaveQueue(waitingID); ensurePending()
                    update { $0.memory.append(ref) }
                case .skill(let name, let kind):
                    ensurePending()
                    update { $0.skills.append(.init(name: name, event: kind)) }
                case .proposal(let proposal):
                    ensurePending()
                    update { $0.proposals = ($0.proposals ?? []) + [proposal] }
                case .consent(let consent): onConsent?(consent)
                case .done(let final):
                    leaveQueue(waitingID)
                    if let i = messages.firstIndex(where: { $0.id == pending }) { messages[i] = final }
                    else { messages.append(final) }
                    started = true
                case .error(_, let message):
                    errorMessage = message
                }
            }
        } catch {
            if !error.isCancellation { errorMessage = error.userMessage }
        }
        leaveQueue(waitingID)
        if let i = messages.firstIndex(where: { $0.id == pending }), messages[i].text.isEmpty { messages.remove(at: i) }
    }

    private func leaveQueue(_ id: String?) {
        guard let id else { return }
        waiting.removeAll { $0.id == id }
    }

    // MARK: Waiting messages

    /// Takes a waiting message back before its turn. Once June has started on it, the server says no.
    func cancel(_ item: Waiting) async {
        do {
            try await client().cancelQueued(id: item.id)
            waiting.removeAll { $0.id == item.id }
            // The message is neither sent nor kept: its bubble goes too.
            if let i = messages.lastIndex(where: { $0.role == .you && $0.text == item.text && $0.id.hasPrefix("local_") }) { messages.remove(at: i) }
            errorMessage = nil
        } catch {
            if case JuneAPIError.server(_, let code, _) = error, code == "conflict" {
                errorMessage = "June has already started on it."
                waiting.removeAll { $0.id == item.id }
            } else if !error.isCancellation { errorMessage = error.userMessage }
        }
    }

    // MARK: Steer

    /// A word to June while she writes a reply here. Without one in progress the server says to send a message instead.
    @discardableResult
    func steer(_ text: String) async -> Bool {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return false }
        guard trimmed.count <= SteerLimits.longest else { errorMessage = "That note is too long."; return false }
        do {
            let note = try await client().steer(text: trimmed, thread: threadID)
            upsert(note)
            errorMessage = nil
            return true
        } catch {
            errorMessage = ThreadChatStore.steerMessage(error)
            return false
        }
    }

    private func upsert(_ note: Steer) {
        if let i = steerNotes.firstIndex(where: { $0.id == note.id }) { steerNotes[i] = note } else { steerNotes.append(note) }
    }

    /// Plain words for why a note didn't go.
    static func steerMessage(_ error: Error) -> String? {
        guard case JuneAPIError.server(let status, let code, let message) = error else { return error.isCancellation ? nil : error.userMessage }
        if status == 409 || code == "conflict" {
            return message.lowercased().contains("too many") ? "Too many notes are waiting. Give June a moment."
                                                              : "June isn't writing a reply right now. Send a message instead."
        }
        return error.userMessage
    }
}
