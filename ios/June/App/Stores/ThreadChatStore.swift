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
        /// The id of the bubble that shows it (the one made when it was sent).
        var local: String?
    }

    let threadID: String
    /// What is typed in the thread and not sent yet. It lives here, with the rest of the thread's state, so closing the
    /// sheet (or something more urgent covering it) doesn't throw it away.
    var draft = ""

    /// Empties the draft once what was sent from it is on its way, unless it has been changed since: a send that
    /// finishes late must not take with it what was typed meanwhile.
    func clearDraft(ifSent text: String) {
        if draft == text { draft = "" }
    }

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
    /// The last message on its way to the server: the next one goes after it, so two quick sends are answered in order.
    @ObservationIgnored private var lastHandoff: Handoff?
    /// Steer notes that became a message: message id → the notes it holds, in order.
    @ObservationIgnored private var followed: [String: [String]] = [:]
    init(threadID: String, app: AppStore) { self.threadID = threadID; resolveAPI = { [weak app] in app?.api } }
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
            let page = try await client().chatMessages(before: nil, limit: Self.pageSize, thread: threadID)
            // Earlier pages already read stay. The server's copy of a message is the one to show: a bubble made here for a
            // message that has since been recorded (same words, no server id yet) gives way to it, one for one.
            var merged = messages
            var fresh: [Message] = []
            // A bubble older than this page can't be one of its messages: an older question with the same words stays.
            let pageStart = page.map(\.createdAt).min()?.addingTimeInterval(-120) ?? .distantPast
            for message in page {
                if let i = merged.firstIndex(where: { $0.id == message.id }) { merged[i] = message; continue }
                // The newest bubble with those words is the one that was just sent.
                if message.role == .you,
                   let i = merged.lastIndex(where: { $0.id.hasPrefix("local_") && $0.role == .you && $0.text == message.text
                                                     && $0.createdAt >= pageStart }) {
                    merged.remove(at: i)
                }
                fresh.append(message)
            }
            messages = (merged + fresh).sorted { $0.createdAt < $1.createdAt }
            if !didLoad { hasEarlier = page.count >= Self.pageSize; didLoad = true }
            errorMessage = nil
        } catch { if !error.isCancellation { errorMessage = error.userMessage } }
    }

    static let pageSize = 50
    /// There may be older messages than the ones shown.
    private(set) var hasEarlier = false
    private(set) var isLoadingEarlier = false
    @ObservationIgnored private var didLoad = false

    /// Reads the page before the oldest message shown and puts it in front. Stops when the history ends.
    func loadEarlier() async {
        guard hasEarlier, !isLoadingEarlier else { return }
        guard let oldest = messages.first(where: { !$0.id.hasPrefix("local_") && !$0.id.hasPrefix("pending_") }) else { return }
        isLoadingEarlier = true
        defer { isLoadingEarlier = false }
        do {
            let page = try await client().chatMessages(before: oldest.id, limit: Self.pageSize, thread: threadID)
            let known = Set(messages.map(\.id))
            messages = (page.filter { !known.contains($0.id) } + messages)
            hasEarlier = page.count >= Self.pageSize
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
        let before = lastHandoff
        let mine = Handoff()
        lastHandoff = mine
        Task { await run(api: api, text: trimmed, local: local, pending: pending, after: before, handoff: mine) }
    }

    private func run(api: any JuneAPI, text: String, local: String, pending: String, after before: Handoff?, handoff: Handoff) async {
        defer {
            streams -= 1
            if streams == 0 { working = false }
            handoff.finish()
        }
        await before?.wait()
        let queuedID = await consume(api.sendMessage(text: text, agent: nil, images: [], thread: threadID), text: text, pending: pending, handoff: handoff, local: local)
        // A message that waited has its server id from the `queued` event: the bubble takes it, so a reload can't double it.
        if let queuedID, let i = messages.firstIndex(where: { $0.id == local }), !messages.contains(where: { $0.id == queuedID }) {
            messages[i].id = queuedID
        }
    }

    /// Reads a reply's events into its placeholder (made when the first word or step comes), and the waiting place of the
    /// message while it waits.
    @discardableResult
    private func consume(_ stream: AsyncThrowingStream<ChatEvent, Error>, text: String, pending: String, handoff: Handoff? = nil, local: String? = nil) async -> String? {
        var waitingID: String?
        var queuedID: String?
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
            for try await event in stream {
                handoff?.finish()     // the server has the message: the next one may go
                switch event {
                case .accepted:
                    break         // only here to let the next message go (above)
                case .queued(let id, let position):
                    waitingID = id
                    queuedID = id
                    if let i = waiting.firstIndex(where: { $0.id == id }) { waiting[i].position = position }
                    else { waiting.append(.init(id: id, text: text, position: position, local: local)) }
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
        return queuedID
    }

    /// June didn't read a note before her reply ended, so the server sent it as your next message here and is answering it.
    /// Shows the note as your message and follows the reply. Once per message: several notes can become one.
    func followSent(_ note: Steer) {
        guard note.status == .sent, let id = note.messageId, let api = try? client() else { return }
        if var texts = followed[id] {
            // Another note that went in the same message: the bubble holds all of them.
            guard !texts.contains(note.text) else { return }
            texts.append(note.text)
            followed[id] = texts
            if let i = messages.firstIndex(where: { $0.id == id }) { messages[i].text = texts.joined(separator: "\n") }
            return
        }
        followed[id] = [note.text]
        if !messages.contains(where: { $0.id == id }) {
            messages.append(Message(id: id, role: .you, text: note.text, createdAt: note.at ?? .now, memory: [], tools: [], skills: [], model: nil,
                                    thread: threadID))
        }
        streams += 1
        working = true
        Task {
            await consume(api.replyStream(messageID: id), text: note.text, pending: "pending_\(UUID().uuidString)")
            streams -= 1
            if streams == 0 { working = false }
        }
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
            // Its bubble is found by id, never by words (two messages can say the same): the one it was made with, or the id the
            // stream gave it if the stream closed first.
            messages.removeAll { $0.id == item.id || (item.local != nil && $0.id == item.local) }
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
        followSent(note)
    }

    /// Plain words for why a note didn't go.
    static func steerMessage(_ error: Error) -> String? {
        guard case JuneAPIError.server(let status, let code, let message) = error else { return error.isCancellation ? nil : error.userMessage }
        if status == 409 || code == "conflict" {
            return message.lowercased().contains("too many") ? "Too many notes are waiting. Give June a moment."
                                                              : "June is not writing a reply right now. Send a message instead."
        }
        return error.userMessage
    }
}
