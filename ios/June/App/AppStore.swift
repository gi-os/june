import Foundation
import Observation

enum JuneTab: String, CaseIterable, Identifiable {
    case today, days, chat, map, learned
    var id: String { rawValue }

    var title: String {
        switch self {
        case .today: "Today"
        case .days: "Days"
        case .chat: "Chat"
        case .map: "Map"
        case .learned: "Learned"
        }
    }

    var symbol: String {
        switch self {
        case .today: "sun.max"
        case .days: "calendar"
        case .chat: "bubble.left"
        case .map: "map"
        case .learned: "moon"
        }
    }
}

@MainActor
@Observable
final class AppStore {
    // Navigation
    /// Start tab. `-JuneTab chat` as a launch argument opens another tab (for screenshots and UI tests).
    var tab: JuneTab = JuneTab(rawValue: UserDefaults.standard.string(forKey: "JuneTab") ?? "") ?? .today
    var showSettings = false

    // Settings (persisted)
    var useSampleData: Bool {
        didSet { defaults.set(useSampleData, forKey: Keys.sample); rebuildAPI(); reload() }
    }
    var serverURL: String {
        didSet { defaults.set(serverURL, forKey: Keys.server) }
    }
    private(set) var isPaired: Bool
    var pairingNote: String?
    var isPairing = false

    // Data
    var today: TodayResponse?
    var ratings: [String: Rating] = [:]
    var dayPages: [String: DayPage] = [:]
    var messages: [Message] = []
    var isSending = false
    var agent: SendMessageRequest.Agent = .local
    var boards: [Board] = []
    var nights: [Night] = []
    var undone: Set<String> = []
    var undoing: Set<String> = []
    var errorMessage: String?

    private var api: (any JuneAPI)?
    private let defaults = UserDefaults.standard
    private enum Keys {
        static let sample = "useSampleData"
        static let server = "serverURL"
        static let token = "deviceToken"
    }

    init() {
        let d = UserDefaults.standard
        useSampleData = d.object(forKey: Keys.sample) as? Bool ?? true
        serverURL = d.string(forKey: Keys.server) ?? ""
        isPaired = Keychain.get(Keys.token) != nil
        rebuildAPI()
    }

    // MARK: Connection

    private func rebuildAPI() {
        if useSampleData {
            api = MockJuneAPI()
        } else {
            api = try? HTTPJuneAPI(serverAddress: serverURL, token: Keychain.get(Keys.token))
        }
    }

    /// Call after changing the server address.
    func serverAddressChanged() {
        rebuildAPI()
        reload()
    }

    func pair(code: String) async {
        let trimmed = code.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        isPairing = true
        pairingNote = nil
        defer { isPairing = false }
        do {
            let unpaired = try HTTPJuneAPI(serverAddress: serverURL, token: nil)
            let token = try await unpaired.pair(code: trimmed, deviceName: "iPhone")
            Keychain.set(token, for: Keys.token)
            isPaired = true
            pairingNote = "Paired."
            if useSampleData { useSampleData = false } else { rebuildAPI(); reload() }
        } catch {
            pairingNote = error.localizedDescription
        }
    }

    func forgetPairing() {
        Keychain.remove(Keys.token)
        isPaired = false
        pairingNote = nil
        rebuildAPI()
    }

    // MARK: Loading

    private var loadTask: Task<Void, Never>?

    func reload() {
        loadTask?.cancel()
        loadTask = Task { await loadAll() }
    }

    func loadAll() async {
        guard let api else {
            errorMessage = JuneAPIError.notConfigured.localizedDescription
            return
        }
        errorMessage = nil
        today = nil; messages = []; boards = []; nights = []; dayPages = [:]
        do { today = try await api.today() } catch { fail(error) }
        do { messages = try await api.chatMessages(before: nil, limit: 50) } catch { fail(error) }
        do { boards = try await api.map().boards } catch { fail(error) }
        do { nights = try await api.nights(limit: 7) } catch { fail(error) }
        await loadDay(todayKey)
    }

    private func fail(_ error: Error) {
        if error is CancellationError { return }
        errorMessage = error.localizedDescription
    }

    var todayKey: String { today?.date ?? MockJuneAPI.todayKey }

    func loadDay(_ key: String) async {
        guard dayPages[key] == nil, let api else { return }
        do { dayPages[key] = try await api.day(key) } catch { fail(error) }
    }

    // MARK: Today

    func rating(for id: String) -> Rating? { ratings[id] }

    func rate(card id: String, _ rating: Rating) {
        let previous = ratings[id]
        let next: Rating? = previous == rating ? nil : rating
        ratings[id] = next
        guard let api else { return }
        Task {
            do { try await api.feedback(targetType: .card, targetId: id, rating: next) }
            catch {
                ratings[id] = previous
                fail(error)
            }
        }
    }

    /// Card actions: open targets switch tabs; the rest are stubs for now.
    func perform(_ action: Action) {
        if action.kind == .open, let tab = JuneTab(rawValue: action.target) {
            self.tab = tab
        }
    }

    // MARK: Chat

    func send(_ text: String) async {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, !isSending, let api else { return }
        isSending = true
        defer { isSending = false }
        messages.append(Message(id: "local_\(UUID().uuidString)", role: .you, text: trimmed, createdAt: .now,
                                memory: [], tools: [], skills: [], model: nil))
        let pending = "pending_\(UUID().uuidString)"
        messages.append(Message(id: pending, role: .june, text: "", createdAt: .now,
                                memory: [], tools: [], skills: [], model: nil))

        func update(_ change: (inout Message) -> Void) {
            guard let i = messages.firstIndex(where: { $0.id == pending }) else { return }
            change(&messages[i])
        }

        do {
            for try await event in api.sendMessage(text: trimmed, agent: agent) {
                switch event {
                case .delta(let piece): update { $0.text += piece }
                case .memory(let ref): update { $0.memory.append(ref) }
                case .tool(let summary): update { $0.tools.append(.init(summary: summary)) }
                case .skill(let name, let kind): update { $0.skills.append(.init(name: name, event: kind)) }
                case .done(let final):
                    if let i = messages.firstIndex(where: { $0.id == pending }) { messages[i] = final }
                case .error(_, let message):
                    errorMessage = message
                }
            }
        } catch {
            fail(error)
        }
        if let i = messages.firstIndex(where: { $0.id == pending }) {
            if messages[i].text.isEmpty { messages.remove(at: i) } else { messages[i].id = "local_\(UUID().uuidString)" }
        }
    }

    // MARK: Learned

    func undo(_ change: Night.Change) async {
        guard let api, !undone.contains(change.id), !undoing.contains(change.id) else { return }
        undoing.insert(change.id)
        defer { undoing.remove(change.id) }
        do {
            try await api.undoChange(id: change.id)
            undone.insert(change.id)
        } catch {
            fail(error)
        }
    }
}
