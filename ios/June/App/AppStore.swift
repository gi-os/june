import Foundation
import Observation
import UIKit

enum JuneTab: String, CaseIterable, Identifiable {
    case today, days, chat, map, learned, desk
    var id: String { rawValue }

    /// The tabs in the phone's bottom bar. Desk only appears on wide layouts.
    static let compactTabs: [JuneTab] = [.today, .days, .chat, .map, .learned]

    var title: String {
        switch self {
        case .today: "Today"
        case .days: "Days"
        case .chat: "Chat"
        case .map: "Map"
        case .learned: "Learned"
        case .desk: "Desk"
        }
    }

    var symbol: String {
        switch self {
        case .today: "sun.max"
        case .days: "calendar"
        case .chat: "bubble.left"
        case .map: "map"
        case .learned: "moon"
        case .desk: "tray.full"
        }
    }
}

struct WikiRoute: Identifiable, Hashable { let id: String }
/// The Apps screen: the list, or one app that a link opened.
struct AppsRoute: Identifiable, Hashable {
    var app: String?
    var id: String { app ?? "" }
}
struct DraftRoute: Identifiable, Hashable { let id: String; var text: String }

/// What the right page of the spread shows (and what a phone shows as a sheet).
enum DetailRoute: Equatable {
    case proposal(String)
    case draft(DraftRoute)
    case money
    case browser
    case reminders
    case apps(AppsRoute)
    case wiki(String)
    case task(String)
}

@MainActor
@Observable
final class AppStore {
    // Navigation
    /// Start tab. `-JuneTab chat` as a launch argument opens another tab (for screenshots and UI tests).
    var tab: JuneTab = JuneTab(rawValue: LaunchFlags.string("JuneTab") ?? "") ?? .today
    var showSettings = false
    /// The first-run welcome, over the sample data a fresh install starts with. Closing it any way marks it seen.
    /// `-JuneWelcomed YES` skips it (tests, screenshots) and `-JuneWelcomed NO` shows it again.
    var showWelcome: Bool {
        didSet { if !showWelcome { defaults.set(true, forKey: Keys.welcomed) } }
    }
    /// The wiki page showing in a sheet. `-JuneWiki pg_mac_mini` opens one on launch.
    var wikiRoute: WikiRoute?
    /// Page to open shortly after launch (RootView opens it once the window is up).
    let launchWikiID = LaunchFlags.string("JuneWiki")
    /// A draft showing in a sheet.
    var draftRoute: DraftRoute?
    /// The meeting showing in a sheet, opened from Days or a meeting link.
    var meetingRoute: String?
    /// `-JuneMeeting <id>` opens a meeting when Days first appears.
    var launchMeetingID = LaunchFlags.string("JuneMeeting")
    var showDeskNotice = false
    /// The money screen showing as a sheet or on the right page.
    var moneyRoute = LaunchFlags.bool("JuneMoney")
    /// June's browser showing as a sheet or on the right page.
    var browserRoute = false
    /// What June Did, showing as a sheet. `-JuneActivity YES` opens it on launch.
    var activityRoute = UserDefaults.standard.bool(forKey: "JuneActivity")
    /// The notification settings, showing as a sheet. Settings shows the same screen as a row. `-JuneNotifications YES` opens it on launch.
    var notificationSettingsRoute = UserDefaults.standard.bool(forKey: "JuneNotifications")
    /// June's gate or What June Does On Her Own, opened from a link (`june://gate`, `june://settings/autonomy`).
    var gateRoute: GateRoute?
    /// Set once a phone is paired: the app offers notifications when the person is back on the main screen.
    var notificationOfferPending = false
    /// A notification tapped while a wiki page or a draft is open. It waits, so unsaved text isn't thrown away.
    var pendingNotification: PushPayload?
    /// Which of those it waits for: it opens when the person closes one of them, and not for any other dismissal.
    var pendingWaitsFor: Set<PendingWait> = []
    /// The Reminders screen showing as a sheet or on the right page.
    var remindersRoute = false
    /// The apps June made, showing as a sheet or on the right page. `-JuneApp app_budget` opens one on launch.
    var appsRoute: AppsRoute?
    let launchAppID = LaunchFlags.string("JuneApp")
    /// The Desk task showing on the right page.
    var deskTaskID: String?
    /// True while the window is wide enough for the two-page spread. RootView keeps this up to date;
    /// the routes above stay as they are when it flips, so folding keeps your place.
    var isWide = false
    /// The day Days shows; nil means today.
    var selectedDay: String?
    /// `-JuneSearch mac` opens the Map with these results showing. The Map takes it once.
    var launchSearch: String? = LaunchFlags.string("JuneSearch")

    // Settings (persisted)
    var useSampleData: Bool {
        didSet {
            defaults.set(useSampleData, forKey: Keys.sample)
            if !useSampleData { showWelcome = false }
            rebuildAPI(); reload()
        }
    }
    /// Saved as you type; takes effect through `applyServerAddress()`. Pairing status follows the
    /// address in the field, so Pair and Forget always act on the server you see.
    var serverURL: String {
        didSet {
            defaults.set(serverURL, forKey: Keys.server)
            refreshPairing()
        }
    }
    /// The normalized address and the token the current client was built with.
    private var appliedServerURL = ""
    private var appliedToken: String?
    private(set) var isPaired = false
    var pairingNote: String?
    private var confirmingConsent = false
    /// Why "Always for this" didn't go (no passcode, or Face ID failed). The consent sheet shows it. Nil when the person
    /// cancelled themselves.
    var consentAuthMessage: String?
    /// What is wrong with the address in the field, if anything. Nil for an empty field.
    var serverAddressProblem: ServerAddress.Problem? {
        let text = serverURL.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, case .failure(let problem) = ServerAddress.check(text) else { return nil }
        return problem
    }
    var isPairing = false

    // Data
    var today: TodayResponse?
    var ratings: [String: Rating] = [:]
    var dayPages: [String: DayPage] = [:]
    var messages: [Message] = []
    /// True once the chat history has come in, so an empty chat is a new one and not one still loading.
    private(set) var chatLoaded = false
    /// What could not be loaded, so a screen says so instead of looking empty (or spinning for good).
    private(set) var chatLoadFailed = false
    private(set) var nightsLoadFailed = false
    private(set) var dayLoadFailed: Set<String> = []
    /// The same for the Map's boards.
    private(set) var boardsLoaded = false
    /// Your messages that didn't get a reply. Chat shows "Not sent" and Try again under them.
    var failedMessageIDs: Set<String> = []
    /// Answers that stopped short: the stream ended with no `done` and no error (a server that was stopped in the middle
    /// of the answer). By the answer's id, with the question that made it. Chat says so under the half answer.
    private(set) var cutOffAnswers: [String: CutOffAnswer] = [:]
    /// Answers the model could not give although the server has the message: the stream sent `error` after it opened.
    /// By the id of June's turn, with the server's own words. The message above it is sent, so it is not "Not sent".
    private(set) var answerFailures: [String: String] = [:]
    struct CutOffAnswer: Equatable { var question: String; var images: [ImageRef] }
    /// How many sends are in flight. More than one only when the server lets messages wait (`chatQueueing`).
    private(set) var sendingCount = 0
    var isSending: Bool { sendingCount > 0 }
    /// True once the server has answered `/chat/threads`: it has the queue and steer too (contract 0.11), so a message
    /// sent while June works waits its turn instead of being refused here.
    var chatQueueing = false
    /// Where each waiting reply stands, by the id of its placeholder bubble: 1 is next.
    private(set) var queuedPositions: [String: Int] = [:]
    /// For a waiting reply (by its placeholder id): the server's id for the message, and the local bubble of yours.
    private(set) var queuedIDs: [String: (server: String, local: String?)] = [:]
    @ObservationIgnored private var cancelledPending: Set<String> = []
    /// Steer notes that became a message: message id → the notes it holds, in order.
    @ObservationIgnored private var followedSteers: [String: [String]] = [:]
    @ObservationIgnored private var lastHandoff: Handoff?
    /// Notes sent to June while she works in main, with their status.
    private(set) var steerNotes: [Steer] = []
    /// Why the last steer note didn't go, shown above the composer. Cleared by the next one that does.
    var steerError: String?
    var agent: SendMessageRequest.Agent = .auto
    /// Where June's default model runs, from `/status`. Nil until known, and on servers older than 0.7 (at home).
    var brain: ServerStatus.Brain?
    /// True when the server runs on Claude: everything June does goes through the cloud.
    var runsInTheCloud: Bool { brain?.where == .cloud }
    /// True once `/status` answered for this server. Until then June can't say where she runs.
    var statusLoaded = false
    /// The models `/status` lists, with where each runs and whether it is ready.
    var statusModels: [ServerStatus.Model] = []
    /// True once `GET /agents` answered for this server.
    var agentsLoaded = false
    /// A cloud model the server can use now: as its brain, in its model list, or as an agent that is ready.
    var cloudModelAvailable: Bool {
        brain?.where == .cloud
            || statusModels.contains { $0.where == .cloud && $0.ready }
            || agents.contains { $0.where == .cloud && $0.ready }
    }
    /// True only when the server has said it has no cloud model at all: not as its brain, and not as an agent that is
    /// ready. A server on a model at home with Claude ready as an agent can still send things to Claude (a task, or an
    /// "ask" answer), so it does not count. Unknown counts as not at home, so a promise of privacy is never made before
    /// the server has said so.
    /// True when the server has said its own model runs at home. Cloud agents may still be ready; the Settings note and
    /// the Call label say what this model does, and name the cloud agents themselves.
    var brainAtHome: Bool { (statusLoaded || brain != nil) && brain?.where != .cloud }
    var staysAtHome: Bool { (statusLoaded || brain != nil) && agentsLoaded && !cloudModelAvailable }
    /// From `GET /agents`. The Chat chip and the Call screen take their labels from the one in use.
    var agents: [Agent] = []
    /// The board the Map draws in full. Nil means the first board.
    var openBoardID: String?
    /// How many links to a board have been followed. The Map tab shows the board, not the places, when it goes up.
    private(set) var boardLinkCount = 0
    var boards: [Board] = []
    var nights: [Night] = []
    var undone: Set<String> = []
    var undoing: Set<String> = []
    var errorMessage: String?
    /// From `GET /setup`; nil until loaded or when the server has no setup yet.
    var setup: Setup? {
        didSet {
            if !useSampleData && setup?.stage == .connect { needsSetup = true }
        }
    }
    /// Set when the person closes the setup sheet, so it doesn't come back until the next load.
    var setupDismissed = false
    /// A cloud question waiting for your answer, from the chat stream.
    var pendingConsent: Consent?
    /// A proposal an `approve` action points at; screens show it when it is set.
    var proposalRoute: String?

    /// The detail to show on the right page, most recent need first. Nil shows the empty page.
    var detail: DetailRoute? {
        if let id = proposalRoute { return .proposal(id) }
        if let draft = draftRoute { return .draft(draft) }
        if moneyRoute { return .money }
        if browserRoute { return .browser }
        if remindersRoute { return .reminders }
        if let route = appsRoute { return .apps(route) }
        if let page = wikiRoute { return .wiki(page.id) }
        if tab == .desk, let id = deskTaskID { return .task(id) }
        return nil
    }

    /// Clears whatever the detail shows.
    func closeDetail() {
        // The person closed it: a notification that waited for it opens now (for a different one, it is dropped).
        let closing: PendingWait? = proposalRoute != nil ? nil : draftRoute != nil ? .draft
            : (moneyRoute || browserRoute || remindersRoute || appsRoute != nil) ? nil : wikiRoute != nil ? .wiki : nil
        defer { openPendingNotification(dismissed: closing) }
        if proposalRoute != nil { proposalRoute = nil; return }
        if draftRoute != nil { draftRoute = nil; return }
        if moneyRoute { moneyRoute = false; return }
        if browserRoute { browserRoute = false; return }
        if remindersRoute { remindersRoute = false; return }
        if appsRoute != nil { appsRoute = nil; return }
        if wikiRoute != nil { wikiRoute = nil; return }
        deskTaskID = nil
    }

    /// The tab to draw: Desk only exists on wide layouts, so a fold shows Today instead (`tab` stays Desk).
    var visibleTab: JuneTab { tab == .desk && !isWide ? .today : tab }

    /// Once invited, keep first-run setup open as the server progresses through its stages.
    private(set) var needsSetup = false

    /// Photos picked for a message that aren't uploaded yet, by placeholder id.
    private var unsentPhotos: [String: Data] = [:]
    private let imageCache = NSCache<NSString, UIImage>()

    /// The client in use (sample data or the paired server). The area stores read it for each call.
    private(set) var api: (any JuneAPI)?
    /// Bumps whenever `api` is rebuilt, so the area stores know to forget what they hold.
    private(set) var apiVersion = 0
    private let sampleAPI: MockJuneAPI
    let defaults: UserDefaults
    private enum Keys {
        static let sample = "useSampleData"
        static let welcomed = "JuneWelcomed"
        static let server = "serverURL"
        static let legacyToken = "deviceToken"
        /// Tokens are stored per server, so a token is only ever sent to the server that issued it.
        static func token(for address: String) -> String {
            "deviceToken|" + HTTPJuneAPI.normalizedAddress(address)
        }
    }

    init(defaults: UserDefaults = .standard, sampleAPI: MockJuneAPI = MockJuneAPI()) {
        self.defaults = defaults
        self.sampleAPI = sampleAPI
        let sample = defaults.savedObject(forKey: Keys.sample) as? Bool ?? true
        useSampleData = sample
        serverURL = defaults.savedObject(forKey: Keys.server) as? String ?? ""
        showWelcome = sample && !defaults.savedBool(forKey: Keys.welcomed)
        if launchSearch != nil { tab = .map }
        Keychain.remove(Keys.legacyToken)   // single-slot token from the first builds
        refreshPairing()
        rebuildAPI()
        // `-JuneReminders YES` opens the Reminders screen at launch (screenshots and UI tests). After `rebuildAPI`,
        // which closes every screen.
        if UserDefaults.standard.bool(forKey: "JuneReminders") { remindersRoute = true }
    }

    // MARK: Connection

    #if DEBUG
    /// Test helper for launch arguments: use `server` and pair with `code` unless already paired.
    func debugPair(server: String, code: String) async {
        serverURL = server
        applyServerAddress()
        if !isPaired {
            await pair(code: code)   // also switches sample data off
        } else if useSampleData {
            useSampleData = false
        }
    }
    #endif

    /// The agent a message goes to: the first one running where `agent` says (local or cloud).
    var activeAgent: Agent? {
        let place: Place = agent == .claude ? .cloud : .local
        return agents.first { $0.where == place }
    }

    private var currentToken: String? { Keychain.get(Keys.token(for: serverURL)) }

    private func refreshPairing() {
        isPaired = currentToken != nil
    }

    private func rebuildAPI() {
        let previousAPI = api
        resetForNewConnection()
        apiVersion += 1
        appliedServerURL = HTTPJuneAPI.normalizedAddress(serverURL)
        imageCache.removeAllObjects()
        appliedToken = useSampleData ? nil : currentToken
        if useSampleData {
            api = sampleAPI
        } else {
            let address = serverURL, token = appliedToken
            api = try? HTTPJuneAPI(serverAddress: address, token: token) { [weak self] in
                Task { @MainActor in self?.handleUnauthorized(server: address, token: token) }
            }
        }
        notePushConnection(server: appliedServerURL, token: appliedToken, previous: previousAPI)
    }

    /// True when the address in the field is the server the client talks to, however it's spelled.
    private var isActiveServer: Bool { HTTPJuneAPI.normalizedAddress(serverURL) == appliedServerURL }

    /// The server the client actually talks to (not an edit in Settings that isn't applied yet).
    var activeServer: String { appliedServerURL }

    /// True when the address in Settings' field is the one the app is using (or sample data is on, which has no address).
    /// Anything that acts on the server (the gate, devices) waits until it is, so it never acts on the one that was typed over.
    var addressIsApplied: Bool { useSampleData || isActiveServer }

    /// Applies an edited server address. Settings calls this on submit and whenever it closes,
    /// including a swipe down, so the screen never shows one server while talking to another.
    /// Also rebuilds when the active server's token changed (a Pair or Forget while editing).
    func applyServerAddress() {
        refreshPairing()
        let tokenChanged = !useSampleData && currentToken != appliedToken
        guard !isActiveServer || tokenChanged else { return }
        pairingNote = nil
        rebuildAPI()
        if !useSampleData { reload() }
    }

    /// The server refused this phone's token (revoked, or its data was reset): forget it.
    private func handleUnauthorized(server: String, token: String?) {
        let key = Keys.token(for: server)
        guard !useSampleData, let token, Keychain.get(key) == token else { return }
        Keychain.remove(key)
        forgetKeys(for: server)
        refreshPairing()
        if HTTPJuneAPI.normalizedAddress(server) == appliedServerURL {
            rebuildAPI()
            errorMessage = "Pair this phone in Settings."
        }
    }

    /// Pairs with the server in the field. Returns false, with the reason in `pairingNote`, when it fails.
    @discardableResult
    func pair(code: String) async -> Bool {
        let address = serverURL
        guard let answer = await requestToken(server: address, code: code) else { return false }
        pairingNote = Self.pairedNote(answer)
        usePairedServer(address)
        return true
    }

    /// The session pairing talks through. Tests replace it with one that answers by itself.
    @ObservationIgnored var pairingSession: URLSession = HTTPJuneAPI.defaultSession
    /// Keeps a token for a server. Tests replace it with one that refuses.
    @ObservationIgnored var saveToken: (_ token: String, _ key: String) -> Bool = { Keychain.set($0, for: $1) }

    /// Asks `server` for a token and saves it for that address only, with new signing keys when this phone can make them.
    /// Nothing else changes, so a code the server turns down leaves the current server and its pairing as they were.
    private func requestToken(server: String, code: String) async -> PairResponse? {
        let trimmed = code.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        isPairing = true
        pairingNote = nil
        defer { isPairing = false }
        do {
            let unpaired = try HTTPJuneAPI(serverAddress: server, token: nil, session: pairingSession)
            let keys = await Self.keysForPairing()
            let answer = try await unpaired.pair(code: trimmed, deviceName: DeviceName.current, keys: keys?.publicKeys)
            // `server` was captured before the request, so the token is saved for the server that issued it
            // even if the field changed meanwhile.
            guard saveToken(answer.token, Keys.token(for: server)) else {
                // The server made a device for this token, and the phone cannot keep the token: give the device back.
                await giveBack(token: answer.token, server: server)
                pairingNote = "Could not save the pairing on this device. Try again, or restart the device."
                return nil
            }
            keep(keys, for: server, answer: answer)
            return answer
        } catch {
            pairingNote = error.userMessage
            return nil
        }
    }

    /// Asks the server to drop a token the phone could not keep, so the device it made is not left behind unused. Best effort.
    private func giveBack(token: String, server: String) async {
        guard let client = try? HTTPJuneAPI(serverAddress: server, token: token, session: pairingSession) else { return }
        try? await client.revokeDevice()
    }

    /// Starts using a server this phone just paired with, if it's still the one in the field.
    private func usePairedServer(_ address: String) {
        refreshPairing()
        guard HTTPJuneAPI.normalizedAddress(serverURL) == HTTPJuneAPI.normalizedAddress(address) else { return }
        if useSampleData { useSampleData = false } else { rebuildAPI(); reload() }
        notificationOfferPending = true
    }

    /// "Set up June at home" is showing (from the welcome).
    var showFirstRun = false

    /// Pairs for the first-run steps and answers nil, or why not. The steps show the reason themselves, so the
    /// Settings link and its message are left empty.
    func firstRunPair(_ link: PairingLink) async -> String? {
        pairingNote = nil
        pairingLinkMessage = nil
        await pair(with: link)
        defer { pairingLinkMessage = nil }
        if pairingLinkMessage != nil, pairingNote == nil { return nil }
        return pairingNote ?? "Could not pair."
    }

    /// A pairing link waiting for the person to confirm it in Settings. Nothing changes until they do.
    var pairingLink: PairingLink?
    /// What happened to the last link (paired, or it could not be read). Settings shows it at the top.
    var pairingLinkMessage: String?

    /// Starts connecting a source for a `june://connect/<id>` link. Set by the app, which owns the setup store.
    @ObservationIgnored var onConnect: (@MainActor (String) -> Void)?

    /// Handles a link opened from outside the app. A link `DeepLink` doesn't know is dropped without a word.
    /// A pairing link opens Settings, which asks before pairing; nothing else it can open changes anything.
    func open(_ url: URL) {
        guard let link = DeepLink.parse(url, from: .outside) else {
            // A pairing link that can't be read says so. Every other link that isn't known is dropped.
            if url.scheme?.lowercased() == "june", url.host()?.lowercased() == "pair" {
                pairingNote = nil
                showWelcome = false
                showFirstRun = false   // a link from outside goes to Settings, where it is read and confirmed
                pairingLink = nil
                pairingLinkMessage = "Could not read this pairing link."
                setupDismissed = true
                showSettings = true
            }
            return
        }
        switch link {
        case .pair(let pairing):
            pairingNote = nil
            showWelcome = false
            showFirstRun = false   // guided setup steps aside: Settings shows this link and waits for the tap
            pairingLink = pairing
            pairingLinkMessage = nil
            setupDismissed = true   // Setup would cover Settings; it comes back with the next load if it's still needed.
            showSettings = true
        default:
            follow(link)
        }
    }

    /// Pairs with the link's server and only then switches to it. Called once the person confirms.
    /// If the server turns the code down, June stays on the server it was using and the link stays up
    /// with the reason.
    func pair(with link: PairingLink) async {
        guard let answer = await requestToken(server: link.server, code: link.code) else { return }
        serverURL = link.server
        pairingLink = nil
        pairingLinkMessage = answer.canApprove == false
            ? "Paired with \(link.serverName). To approve here, allow this phone on a device you already use."
            : "Paired with \(link.serverName)."
        usePairedServer(link.server)
    }

    func forgetPairing() {
        // Best effort: tell the server to drop this token, whatever happens, then forget it here.
        if !useSampleData, let token = currentToken, let client = try? HTTPJuneAPI(serverAddress: serverURL, token: token) {
            Task { try? await client.revokeDevice() }
        }
        Keychain.remove(Keys.token(for: serverURL))
        forgetKeys(for: serverURL)
        refreshPairing()
        pairingNote = nil
        // Rebuild only if this is the server in use; an edited address takes effect when Settings closes.
        if isActiveServer {
            rebuildAPI()
            if !useSampleData { reload() }
        }
    }

    // MARK: Loading

    private var loadTask: Task<Void, Never>?

    /// Starts loading everything for the current client. A newer call cancels the one before, so an old
    /// server's answers can't land after a switch.
    func reload() {
        loadTask?.cancel()
        checkInLoadTask?.cancel()
        loadTask = Task { await loadAll() }
    }

    /// Forgets everything tied to the previous connection: open screens, ratings and undo marks.
    /// The data itself is cleared by `loadAll`.
    /// Doesn't touch `loadTask`: `reload()` already replaced it with the load for the new connection.
    func resetForNewConnection() {
        proposalRoute = nil; draftRoute = nil; wikiRoute = nil; moneyRoute = false; browserRoute = false; remindersRoute = false; deskTaskID = nil; meetingRoute = nil
        appsRoute = nil
        showDeskNotice = false
        ratings = [:]; undone = []; undoing = []
        openBoardID = nil
        selectedDay = nil
    }

    private func loadAll() async {
        let version = apiVersion
        // Clear first, so data from the previous source (sample data or another server) never lingers.
        today = nil; setup = nil; brain = nil; statusLoaded = false; statusModels = []; agentsLoaded = false; needsSetup = false; setupDismissed = false; pendingConsent = nil; chatQueueing = false; steerNotes = []; steerError = nil; queuedIDs = [:]; queuedPositions = [:]; messages = []; chatSeenUpTo = nil; boards = []; nights = []; dayPages = [:]; agents = []; openBoardID = nil
        failedMessageIDs = []
        chatLoaded = false; boardsLoaded = false; chatLoadFailed = false; nightsLoadFailed = false; dayLoadFailed = []
        unsentPhotos = [:]
        guard let api else {
            errorMessage = JuneAPIError.notConfigured.localizedDescription
            return
        }
        errorMessage = nil
        // After each await, stop if a newer connection replaced this one.
        func current() -> Bool { !Task.isCancelled && version == apiVersion }
        do { let v = try await api.today(); guard current() else { return }; today = v } catch { if current() { fail(error) } }
        let loadedStatus = try? await api.status()   // where June runs; without it, assume at home
        guard current() else { return }
        brain = loadedStatus?.brain
        statusLoaded = loadedStatus != nil
        statusModels = loadedStatus?.models ?? []
        let loadedSetup = try? await api.setup()   // older servers have no /setup; that is fine
        guard current() else { return }
        setup = loadedSetup
        Task { await sendKeysIfNeeded() }   // a phone paired without keys sends them once (contract 0.10)
        do {
            let v = try await chatHistory(from: api); guard current() else { return }
            messages = v; chatSeenUpTo = v.last?.createdAt ?? .distantPast
            chatLoaded = true
        } catch { if current() { chatLoadFailed = true; fail(error) } }
        do { let v = try await api.map().boards; guard current() else { return }; boards = v; boardsLoaded = true } catch { if current() { fail(error) } }
        do { let v = try await api.nights(limit: 7); guard current() else { return }; nights = v } catch { if current() { nightsLoadFailed = true; fail(error) } }
        do { let v = try await api.agents(); guard current() else { return }; agents = v; agentsLoaded = true } catch { if current() { fail(error) } }
        guard current() else { return }
        await loadDay(todayKey)
    }

    private func fail(_ error: Error) {
        if error.isCancellation { return }
        errorMessage = error.userMessage
    }

    var todayKey: String { today?.date ?? MockJuneAPI.todayKey }

    /// Loads a day page, and again each time it's opened: what's kept shows at once, and the page is
    /// replaced when the server has more (a new entry, or June's own line for the day).
    func loadDay(_ key: String) async {
        guard let api, !loadingDays.contains(key) else { return }
        loadingDays.insert(key)
        defer { loadingDays.remove(key) }
        let version = apiVersion
        do {
            let page = try await api.day(key)
            guard version == apiVersion else { return }   // another server took over meanwhile
            if dayPages[key] != page { dayPages[key] = page }
            dayLoadFailed.remove(key)
        } catch {
            if version == apiVersion, dayPages[key] == nil { dayLoadFailed.insert(key); fail(error) }
        }
    }
    @ObservationIgnored private var loadingDays: Set<String> = []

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

    /// Card actions, by kind (docs/api.md, "What an action's target means").
    /// `card` supplies the body that a `draft` action shows.
    func perform(_ action: Action, card: Card? = nil) {
        switch action.kind {
        case .open:
            // v0.1 servers used `open` with a screen name; treat those as screens.
            if let screen = JuneTab(rawValue: action.target) { tab = screen } else { openPage(action.target) }
        case .link:
            openLink(action.target)
            let checkInReplyPrefix = "act_checkin_reply_"
            if action.target == "june://chat", action.id.hasPrefix(checkInReplyPrefix) {
                loadCheckIn(String(action.id.dropFirst(checkInReplyPrefix.count)), cardDate: card?.createdAt)
            }
        case .draft:
            // The sheet loads the draft from the server (target is the draft id); the card's body is the fallback.
            clearDetailRoutes()
            draftRoute = DraftRoute(id: action.target, text: card?.body ?? "")
        case .run:
            if isWide { clearDetailRoutes(); tab = .desk; deskTaskID = action.target } else { showDeskNotice = true }
        case .approve:
            clearDetailRoutes()
            proposalRoute = action.target
        case .server:
            break   // LiveCardsStore.perform(_:on:) runs these
        case .unknown:
            break
        }
    }

    /// The real server connection for live calls. Nil in sample mode or when no server is set.
    var callAPI: HTTPJuneAPI? {
        guard !useSampleData else { return nil }
        return api as? HTTPJuneAPI
    }

    /// On the spread the right page holds one thing at a time, so the newest pick wins: call this before setting a route.
    /// `always` also clears on a phone, where the sheet picker gives older routes priority: Apps and Reminders use it so
    /// their own link opens at once, even over the other one.
    private func clearDetailRoutes(always: Bool = false) {
        guard isWide || always else { return }
        proposalRoute = nil; draftRoute = nil; moneyRoute = false; browserRoute = false; remindersRoute = false; appsRoute = nil; wikiRoute = nil; deskTaskID = nil
    }

    /// A tab chosen from the menu or the keyboard: what covers the tabs goes (on the phone layout, the details are sheets; on
    /// the spread they are the right page and stay). Desk is only there on the spread, so on the phone layout it isn't chosen.
    func showTabFromMenu(_ tab: JuneTab) {
        if tab == .desk, !isWide { return }
        showSettings = false
        if !isWide {
            proposalRoute = nil; draftRoute = nil; moneyRoute = false; browserRoute = false; appsRoute = nil; wikiRoute = nil
        }
        meetingRoute = nil
        self.tab = tab
    }

    /// Shows the apps June made, or one of them: a sheet on the phone, the right page on the spread.
    func openApps(_ id: String? = nil) {
        if showSettings { applyServerAddress() }
        clearDetailRoutes(always: true)
        showSettings = false
        appsRoute = AppsRoute(app: id)
    }

    /// App ids are plain words like `app_budget`; a link with anything else in it opens the list.
    static func isAppID(_ text: String) -> Bool {
        !text.isEmpty && text.count <= 64 && text.allSatisfy { $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "_" || $0 == "-") }
    }

    /// Shows June's browser: a sheet on the phone, the right page on the spread. Settings closes first.
    func openBrowser() {
        if showSettings { applyServerAddress() }
        clearDetailRoutes()
        showSettings = false
        browserRoute = true
    }

    /// Shows the Reminders screen: a sheet on the phone, the right page on the spread. Settings closes first.
    func openReminders() {
        if showSettings { applyServerAddress() }
        clearDetailRoutes(always: true)
        showSettings = false
        remindersRoute = true
    }

    func openPage(_ id: String) {
        clearDetailRoutes()
        wikiRoute = WikiRoute(id: id)
    }

    func openLink(_ target: String) {
        guard let url = URL(string: target), let scheme = url.scheme?.lowercased() else { return }
        switch scheme {
        case "june":
            if let link = DeepLink.parse(url, from: .server) { follow(link) }
        case "https":
            UIApplication.shared.open(url)
        default:
            break   // plain http and anything else is not opened
        }
    }

    /// Goes where a checked link points. Pairing is handled by `open(_:)`, which asks first.
    private func follow(_ link: DeepLink) {
        switch link {
        case .pair: break
        case .browser: openBrowser()
        case .reminders: openReminders()
        case .apps(let id): openApps(id)
        case .activity: openActivity()
        case .connect(let id): onConnect?(id)
        case .notificationSettings: openSettings("notifications")
        case .autonomySettings: openGate(.autonomy)
        case .gate: openGate(.gate)
        case .meeting(let id): meetingRoute = id
        case .screen(let tab, let detail):
            self.tab = tab
            if tab == .days, let detail { selectedDay = detail }
            if tab == .map, let detail { openBoardID = detail; boardLinkCount += 1 }
        }
    }

    // MARK: Wiki

    func wikiPage(id: String) async throws -> WikiPage {
        guard let api else { throw JuneAPIError.notConfigured }
        return try await api.wikiPage(id: id)
    }

    func searchWiki(_ query: String) async throws -> [WikiPageSummary] {
        guard let api else { throw JuneAPIError.notConfigured }
        return try await api.wikiPages(query: query, limit: 20)
    }

    func patchWiki(id: String, _ patch: WikiPatch) async throws -> WikiPage {
        guard let api else { throw JuneAPIError.notConfigured }
        return try await api.patchWikiPage(id: id, patch: patch)
    }

    // MARK: Images

    private func cacheKey(_ id: String, _ size: ImageSize) -> NSString { "\(id)|\(size.rawValue)" as NSString }

    /// Loads an image through the API, with an in-memory cache keyed by id and size.
    func image(for ref: ImageRef, size: ImageSize) async -> UIImage? {
        let key = cacheKey(ref.id, size)
        if let hit = imageCache.object(forKey: key) { return hit }
        if let data = unsentPhotos[ref.id], let local = UIImage(data: data) {
            imageCache.setObject(local, forKey: key)
            return local
        }
        if let bundled = MockJuneAPI.bundledImage(ref.id) {
            imageCache.setObject(bundled, forKey: key)
            return bundled
        }
        guard let api else { return nil }
        do {
            let data = try await api.imageData(id: ref.id, size: size)
            guard let loaded = UIImage(data: data) else { return nil }
            imageCache.setObject(loaded, forKey: key)
            return loaded
        } catch {
            return nil
        }
    }

    /// Uploads a JPEG and remembers it, so the picture shows right away.
    func uploadPhoto(_ data: Data) async throws -> ImageRef {
        guard let api else { throw JuneAPIError.notConfigured }
        let ref = try await api.uploadImage(data, contentType: "image/jpeg")
        if let local = UIImage(data: data) {
            imageCache.setObject(local, forKey: cacheKey(ref.id, .thumb))
            imageCache.setObject(local, forKey: cacheKey(ref.id, .full))
        }
        return ref
    }

    // MARK: Chat

    private var checkInLoadTask: Task<Void, Never>?
    /// The message Chat scrolls to once a check-in's Reply has found it. Sending clears it.
    var chatFocusID: String?

    private static let chatPage = 50

    private func chatHistory(from api: any JuneAPI, before: String? = nil) async throws -> [Message] {
        try await api.chatMessages(before: before, limit: Self.chatPage)
    }

    /// Learned again, each time it opens: Claude (through its connection) or June's own work can teach her while
    /// the app is open. A failure keeps what's shown.
    func refreshNights() async {
        guard let api else { return }
        let version = apiVersion
        await loadTask?.value
        guard !Task.isCancelled, version == apiVersion else { return }
        guard let loaded = try? await api.nights(limit: 7), !Task.isCancelled, version == apiVersion else {
            if nights.isEmpty, !Task.isCancelled, version == apiVersion { nightsLoadFailed = true }   // what is shown stays if there is any
            return
        }
        nights = loaded
        nightsLoadFailed = false
    }

    /// The ids of what June says by herself, not as the reply to a message sent from here (the server's
    /// `STANDALONE`): a check-in, what she says after you answer a card or hand the browser back, and the
    /// schedule's notes (a reminder that came, a task that started).
    static let ownMessagePrefixes = ["msg_checkin_", "msg_say_", "msg_sched_"]

    /// When the newest message in the server's chat was, as of the last load or refresh (nil before the chat has
    /// loaded). A refresh reads back to it, so what June said by herself stays found under a long talk held
    /// elsewhere meanwhile.
    @ObservationIgnored var chatSeenUpTo: Date?
    /// How many pages a refresh reads back at most.
    static let mostRefreshPages = 20

    /// Brings in what June said by herself since the chat was loaded. Returns whether anything new came.
    @discardableResult
    func refreshChat() async -> Bool {
        guard let api else { return false }
        let version = apiVersion
        await loadTask?.value
        func current() -> Bool { !Task.isCancelled && version == apiVersion }
        guard current() else { return false }
        let seen = chatSeenUpTo
        var added = false, newest: Date?, before: String?, cursors: Set<String> = []
        do {
            for _ in 0..<Self.mostRefreshPages {
                let history = try await chatHistory(from: api, before: before)
                guard current() else { return added }
                newest = newest ?? history.last?.createdAt
                // Chat sends keep their own local IDs; don't import duplicate copies of those turns.
                for message in history where message.role == .june && Self.ownMessagePrefixes.contains(where: message.id.hasPrefix) {
                    added = insertOwn(message) || added
                }
                // Older pages only back to what was seen already, by server ids (never a local one).
                guard let seen, history.count >= Self.chatPage, let oldest = history.first, oldest.createdAt > seen,
                      cursors.insert(oldest.id).inserted else { break }
                before = oldest.id
            }
            if let newest, newest > (chatSeenUpTo ?? .distantPast) { chatSeenUpTo = newest }
        } catch { if current() { fail(error) } }
        return added
    }

    @discardableResult
    private func insertOwn(_ message: Message) -> Bool {
        guard !messages.contains(where: { $0.id == message.id }) else { return false }
        let index = messages.firstIndex { $0.createdAt > message.createdAt } ?? messages.endIndex
        messages.insert(message, at: index)
        return true
    }

    /// How long to wait before each look, after a card from chat is answered or the browser is handed back.
    static var listenSteps: [Duration] = [1, 2, 3, 5, 8, 13, 21, 34, 55].map { .seconds($0) }
    @ObservationIgnored private var listening: Task<Void, Never>?

    /// June says how it went by herself a few seconds after you answer a card or hand the browser back, and
    /// the server doesn't push chat messages: look a few times, a little longer apart each time, until she has.
    func listenForJune() {
        listening?.cancel()
        let version = apiVersion
        listening = Task {
            for step in Self.listenSteps {
                do { try await Task.sleep(for: step) } catch { return }
                guard version == apiVersion else { return }
                if await refreshChat() { return }
            }
        }
    }

    /// A card changed to done, failed or denied. If the chat showed it, June will say something about it.
    func cardAnswered(_ id: String) {
        if messages.contains(where: { $0.proposals?.contains { $0.id == id } == true }) { listenForJune() }
    }

    private func loadCheckIn(_ id: String, cardDate: Date?) {
        checkInLoadTask?.cancel()
        guard let api else { return }
        let version = apiVersion
        checkInLoadTask = Task {
            await loadTask?.value
            @MainActor func current() -> Bool { !Task.isCancelled && version == apiVersion }
            guard current() else { return }
            // The server stamps the card no later than the linked message.
            let earliest = cardDate ?? DayKey.calendar.startOfDay(for: DayKey.date(todayKey) ?? .now)
            var before: String?
            var seenCursors: Set<String> = []
            do {
                while !messages.contains(where: { $0.id == id }) {
                    let history = try await chatHistory(from: api, before: before)
                    guard current() else { return }
                    if messages.contains(where: { $0.id == id }) { break }
                    if let checkIn = history.first(where: { $0.id == id && $0.role == .june }) {
                        insertOwn(checkIn)
                        break
                    }
                    guard let oldest = history.first, oldest.createdAt >= earliest,
                          seenCursors.insert(oldest.id).inserted else { return }
                    before = oldest.id
                }
                chatFocusID = id
            } catch { if current() { fail(error) } }
        }
    }

    /// Starts sending if it can. Returns false, and the caller keeps the user's text and photos, when a
    /// reply is still coming or there's no connection. Text may be empty when there are photos.
    @discardableResult
    func submit(_ text: String, photos: [Data] = []) -> Bool {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty || !photos.isEmpty, !isSending || chatQueueing else { return false }
        guard let api else {
            errorMessage = JuneAPIError.notConfigured.localizedDescription
            return false
        }
        let refs = photos.map { data -> ImageRef in
            let size = UIImage(data: data)?.size ?? CGSize(width: 1, height: 1)
            let id = "local_img_\(UUID().uuidString)"
            unsentPhotos[id] = data
            return ImageRef(id: id, width: Int(size.width), height: Int(size.height), alt: nil)
        }
        return start(trimmed, images: refs, api: api)
    }

    private func start(_ text: String, images: [ImageRef], api: any JuneAPI) -> Bool {
        sendingCount += 1
        chatFocusID = nil
        steerNotes.removeAll { $0.status != .waiting }
        // Messages reach the server in the order they were sent, whatever each one has to upload first. Only the hand-off is
        // in order: the replies are not held back for each other.
        let before = lastHandoff
        let mine = Handoff()
        lastHandoff = mine
        // The model picked now is the one this message goes with, even if it waits behind another.
        let chosen = agent
        Task { await send(text, images: images, agent: chosen, api: api, after: before, handoff: mine) }
        return true
    }

    /// Sends a failed message again, with its text and photos.
    func retry(_ id: String) {
        guard !isSending || chatQueueing, let api, let i = messages.firstIndex(where: { $0.id == id }) else { return }
        let text = messages[i].text
        let images = messages[i].images ?? []
        messages.remove(at: i)
        failedMessageIDs.remove(id)
        _ = start(text, images: images, api: api)
    }

    /// Asks the question of a cut-off answer again. The half answer and the question above it go, and the question is
    /// sent as new.
    func retryCutOff(_ answerID: String) {
        guard !isSending || chatQueueing, let api, let cut = cutOffAnswers[answerID],
              let i = messages.firstIndex(where: { $0.id == answerID }) else { return }
        messages.remove(at: i)
        cutOffAnswers[answerID] = nil
        if let q = messages[..<min(i, messages.count)].lastIndex(where: { $0.role == .you && $0.text == cut.question }) { messages.remove(at: q) }
        _ = start(cut.question, images: cut.images, api: api)
    }

    private func send(_ trimmed: String, images: [ImageRef], agent: SendMessageRequest.Agent, api: any JuneAPI, after before: Handoff?, handoff: Handoff) async {
        defer { sendingCount -= 1; handoff.finish() }
        let mine = "local_\(UUID().uuidString)"
        var failed = false
        messages.append(Message(id: mine, role: .you, text: trimmed, createdAt: .now,
                                memory: [], tools: [], skills: [], model: nil,
                                images: images.isEmpty ? nil : images))
        // The one before has to be on its way to the server first, or this one could be answered ahead of it.
        await before?.wait()

        // Upload photos first, then send the message with their ids.
        var uploaded = images
        for (n, ref) in images.enumerated() {
            guard let data = unsentPhotos[ref.id] else { continue }
            do {
                let real = try await uploadPhoto(data)
                uploaded[n] = real
                unsentPhotos[ref.id] = nil
                if let i = messages.firstIndex(where: { $0.id == mine }) { messages[i].images = uploaded }
            } catch {
                fail(error)
                failedMessageIDs.insert(mine)
                return
            }
        }
        let pending = "pending_\(UUID().uuidString)"
        messages.append(Message(id: pending, role: .june, text: "", createdAt: .now,
                                memory: [], tools: [], skills: [], model: nil))
        let stream = api.sendMessage(text: trimmed, agent: agent, images: uploaded.map(\.id))
        let result = await consume(stream, pending: pending, mine: mine, handoff: handoff)
        failed = result.failed
        if let cut = result.cutOffID { cutOffAnswers[cut] = CutOffAnswer(question: trimmed, images: uploaded) }
        if let id = result.failedAnswerID, let why = result.answerError { answerFailures[id] = why }
        if cancelledPending.remove(pending) != nil {
            // Taken back before June started on it: neither sent nor failed, and nothing is left on screen.
            messages.removeAll { $0.id == pending || $0.id == mine }
            return
        }
        if failed { failedMessageIDs.insert(mine) } else { await reconcileSent(local: mine, text: trimmed, serverID: result.queuedID, api: api) }
    }

    /// Reads a reply's events into its placeholder. Answers true when it failed. The first event means the server has the
    /// message, so the next one may go.
    private func consume(_ stream: AsyncThrowingStream<ChatEvent, Error>, pending: String, mine: String?, handoff: Handoff?) async -> (failed: Bool, queuedID: String?, cutOffID: String?, failedAnswerID: String?, answerError: String?) {
        var failed = false
        var opened = false          // any event: the stream is open, so the server has the message
        var answerError: String?
        var queuedID: String?
        var sawDone = false
        func update(_ change: (inout Message) -> Void) {
            guard let i = messages.firstIndex(where: { $0.id == pending }) else { return }
            change(&messages[i])
        }
        do {
            for try await event in stream {
                handoff?.finish()
                opened = true
                switch event {
                case .accepted:
                    break         // only here to let the next message go (above)
                case .queued(let id, let position):
                    queuedPositions[pending] = position
                    queuedIDs[pending] = (id, mine)
                    queuedID = id
                case .steer(let note): upsertSteer(note)
                case .delta(let piece):
                    queuedPositions[pending] = nil
                    update { $0.text += piece }
                case .memory(let ref): update { $0.memory.append(ref) }
                case .tool(let summary): update { $0.tools.append(.init(summary: summary)) }
                case .skill(let name, let kind): update { $0.skills.append(.init(name: name, event: kind)) }
                case .proposal(let proposal): update { $0.proposals = ($0.proposals ?? []) + [proposal] }
                case .consent(let consent): consentAuthMessage = nil; pendingConsent = consent
                case .done(let final):
                    sawDone = true
                    if let i = messages.firstIndex(where: { $0.id == pending }) { messages[i] = final }
                case .error(_, let message):
                    if opened {
                        // The server has the message and the model could not answer: Chat says so under June's turn.
                        answerError = message
                    } else {
                        errorMessage = message
                        failed = true
                    }
                }
            }
        } catch {
            if !error.isCancellation { failed = true }
            fail(error)
        }
        handoff?.finish()
        queuedPositions[pending] = nil
        queuedIDs[pending] = nil
        var cutOffID: String?
        var failedAnswerID: String?
        if let i = messages.firstIndex(where: { $0.id == pending }) {
            if answerError != nil, !failed {
                // Kept, even when empty, so the note can sit under the message that was sent.
                messages[i].id = "local_\(UUID().uuidString)"
                failedAnswerID = messages[i].id
            } else if messages[i].text.isEmpty {
                messages.remove(at: i)
                failed = true
            } else {
                messages[i].id = "local_\(UUID().uuidString)"
                // Words came but the stream ended with no `done` and no error: the server stopped in the middle of it.
                if !sawDone, !failed, !Task.isCancelled { cutOffID = messages[i].id }
            }
        }
        return (failed, queuedID, cutOffID, failedAnswerID, answerError)
    }

    // MARK: How a waiting message shows

    /// A message of yours that waits its turn shows that itself (lighter, with its place in line and "Take back"), so the empty
    /// reply it made isn't drawn until June starts on it.
    func queuedInfo(for message: Message) -> QueuedInfo? {
        guard message.role == .you,
              let entry = queuedIDs.first(where: { $0.value.local == message.id }),
              let position = queuedPositions[entry.key] else { return nil }
        let pending = entry.key
        return QueuedInfo(position: position, isFirst: queuedPositions.values.min() == position,
                          onTakeBack: { [weak self] in Task { await self?.takeBack(pending: pending) } })
    }

    /// The empty reply of a message that waits: not drawn while the message itself shows the wait.
    func hidesQueuedPlaceholder(_ message: Message) -> Bool {
        guard message.role == .june, message.text.isEmpty, queuedPositions[message.id] != nil,
              let local = queuedIDs[message.id]?.local else { return false }
        return messages.contains { $0.id == local }
    }

    // MARK: Taking a waiting message back

    /// Withdraws a message that is still waiting its turn (the "Take back" under a waiting reply). Once June has started on
    /// it the server says no, and it carries on.
    func takeBack(pending: String) async {
        guard let waiting = queuedIDs[pending], let api else { return }
        do {
            try await api.cancelQueued(id: waiting.server)
            cancelledPending.insert(pending)
            queuedPositions[pending] = nil
            queuedIDs[pending] = nil
            messages.removeAll { $0.id == pending || $0.id == waiting.local }
            steerError = nil
        } catch {
            if case JuneAPIError.server(_, let code, _) = error, code == "conflict" {
                errorMessage = "June has already started on it."
                queuedIDs[pending] = nil
                queuedPositions[pending] = nil
            } else if !error.isCancellation { errorMessage = error.userMessage }
        }
    }

    // MARK: Matching a sent message to the server's copy

    /// The server's copy of a message just sent, when it can only be one: the message of yours with the same words that isn't
    /// already shown. With two of them (the same words sent twice) nothing can tell which is which, so none is picked.
    nonisolated static func matchSent(text: String, in history: [Message], knownIDs: Set<String>) -> Message? {
        let candidates = history.filter { $0.role == .you && $0.text == text && !knownIDs.contains($0.id) }
        return candidates.count == 1 ? candidates[0] : nil
    }

    /// Gives a sent message the server's id once the reply is in, so it can start a thread. Quiet when it can't tell.
    private func reconcileSent(local: String, text: String, serverID: String?, api: any JuneAPI) async {
        // A message that waited was given its id by the `queued` event: no guessing.
        if let serverID, let i = messages.firstIndex(where: { $0.id == local }), !messages.contains(where: { $0.id == serverID }) {
            messages[i].id = serverID
            return
        }
        guard let history = try? await api.chatMessages(before: nil, limit: 8, thread: nil),
              let match = Self.matchSent(text: text, in: history, knownIDs: Set(messages.map(\.id))),
              let i = messages.firstIndex(where: { $0.id == local }) else { return }
        messages[i].id = match.id
    }

    // MARK: A steer note that became a message

    /// June didn't read a note before her reply ended, so the server sent it as your next message and is answering it. Shows
    /// the note as your message and follows the reply. Once per message, since several notes can become one.
    func followSentSteer(_ note: Steer) {
        guard note.status == .sent, let id = note.messageId, let api else { return }
        if var texts = followedSteers[id] {
            // Another note that went in the same message: the bubble holds all of them.
            guard !texts.contains(note.text) else { return }
            texts.append(note.text)
            followedSteers[id] = texts
            if let i = messages.firstIndex(where: { $0.id == id }) { messages[i].text = texts.joined(separator: "\n") }
            return
        }
        followedSteers[id] = [note.text]
        if !messages.contains(where: { $0.id == id }) {
            messages.append(Message(id: id, role: .you, text: note.text, createdAt: note.at ?? .now, memory: [], tools: [], skills: [], model: nil))
        }
        let pending = "pending_\(UUID().uuidString)"
        messages.append(Message(id: pending, role: .june, text: "", createdAt: .now, memory: [], tools: [], skills: [], model: nil))
        sendingCount += 1
        Task {
            _ = await consume(api.replyStream(messageID: id), pending: pending, mine: nil, handoff: nil)
            sendingCount -= 1
        }
    }

    // MARK: Steer

    private func upsertSteer(_ note: Steer) {
        if let i = steerNotes.firstIndex(where: { $0.id == note.id }) { steerNotes[i] = note } else { steerNotes.append(note) }
        followSentSteer(note)
    }

    /// A word to June while she writes a reply in main (contract 0.11, Steer). Without a reply in progress the server
    /// says to send a message instead. Returns whether it went.
    @discardableResult
    func steer(_ text: String) async -> Bool {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, let api else { return false }
        guard trimmed.count <= SteerLimits.longest else { steerError = "That note is too long."; return false }
        do {
            upsertSteer(try await api.steer(text: trimmed, thread: nil))
            steerError = nil
            return true
        } catch {
            steerError = ThreadChatStore.steerMessage(error)
            return false
        }
    }

    /// Answers the cloud question from the chat stream; the stream carries on with the answer.
    func answerConsent(allow: Bool, remember: Bool = false) {
        guard let consent = pendingConsent, let api, !confirmingConsent else { return }
        consentAuthMessage = nil
        Task {
            // "Always for this" is a standing rule, so it asks for Face ID first. A one-time answer is a tap in chat.
            if allow, remember {
                confirmingConsent = true
                let result = await DeviceAuth.confirm("Always send this to the cloud")
                confirmingConsent = false
                guard result == .confirmed else {
                    consentAuthMessage = result.message
                    return   // the question stays up
                }
            }
            pendingConsent = nil
            do { try await api.answerConsent(id: consent.id, allow: allow, remember: remember) }
            catch { fail(error) }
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


/// A message is on its way to the server: the next one may go. Waited on by the one after it, finished once.
final class Handoff: @unchecked Sendable {
    private let lock = NSLock()
    private var done = false
    private var waiting: [CheckedContinuation<Void, Never>] = []

    func wait() async {
        await withCheckedContinuation { continuation in
            lock.lock()
            if done { lock.unlock(); continuation.resume() } else { waiting.append(continuation); lock.unlock() }
        }
    }

    func finish() {
        lock.lock()
        done = true
        let all = waiting
        waiting = []
        lock.unlock()
        all.forEach { $0.resume() }
    }
}
