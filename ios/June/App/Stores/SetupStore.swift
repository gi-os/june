import Foundation
import Observation

/// First run and connecting more sources: sources, reading progress, questions and what June learned.
@MainActor
@Observable
final class SetupStore {
    private(set) var setup: Setup?
    private(set) var questions: [Question] = []
    private(set) var profile: [ProfileItem] = []
    private(set) var styleCheck: StyleCheck?
    private(set) var answeringStyleCheck = false
    private(set) var isLoading = false
    /// Source ids with a connect or disconnect in flight.
    private(set) var busy: Set<String> = []
    var errorMessage: String? { didSet { if errorMessage == nil { errorTitle = nil } } }
    /// What the alert for `errorMessage` says did not work: "Could not turn on Calendar".
    var errorTitle: String?
    /// One short line per source after a connect ("Sent 1,240 items", "Calendar access is off. …").
    private(set) var notes: [String: String] = [:]
    /// Sources whose phone permission was refused, so the screen can offer Settings.
    private(set) var denied: Set<String> = []
    /// Every connector the server knows (`GET /setup/connectors`), for "More to Connect". Nil until loaded.
    private(set) var connectors: [Source]?
    /// Connectors whose sign-in did not end with the service connected: their row says so and offers Try Again.
    private(set) var failed: Set<String> = []
    /// A connect that a link (a Today card) started and that did not work. The root view asks about it.
    var linkFailure: ConnectFailure?
    /// A Today card's Connect for a connector that is signed in and waits for the owner's OK. The root view asks what to do.
    var waitingLink: Source?

    /// `-JuneSetup YES` opens the setup sheet at launch, even with sample data.
    var forceShow: Bool { LaunchFlags.bool("JuneSetup") }

    @ObservationIgnored var signIn: any SignIn = WebAuth()
    /// After a sign-in ends, `/setup` is read up to this many times, this far apart, until the source is on or has failed.
    @ObservationIgnored var settleAttempts = 5
    @ObservationIgnored var settleDelay: Duration = .seconds(1)
    /// Called once a connector is on, so Today can drop or change the card that suggested it.
    @ObservationIgnored var onConnected: (@MainActor () -> Void)?
    @ObservationIgnored private unowned let app: AppStore
    init(app: AppStore) { self.app = app }

    func reset() {
        setup = nil; questions = []; profile = []; styleCheck = nil; busy = []; notes = [:]; denied = []; errorMessage = nil
        connectors = nil; failed = []; linkFailure = nil; waitingLink = nil
    }

    private func client() throws -> any JuneAPI {
        guard let api = app.api else { throw JuneAPIError.notConfigured }
        return api
    }

    private func fail(_ error: Error, _ title: String) {
        if error.isCancellation { return }
        errorTitle = title
        errorMessage = error.userMessage
    }

    /// "Could not turn on Calendar" for a source on the phone, the Mac or the server, "Could not connect Notion" for a service.
    static func failedToStart(_ source: Source) -> String {
        source.isConnector ? "Could not connect \(source.name)" : "Could not turn on \(source.name)"
    }

    static func failedToStop(_ source: Source) -> String {
        source.isConnector ? "Could not disconnect \(source.name)" : "Could not turn off \(source.name)"
    }

    /// Setup state, questions and profile together.
    func load() async {
        isLoading = true
        defer { isLoading = false }
        await loadSetup()
        await loadQuestions()
        await loadProfile()
    }

    func loadStyleCheck() async {
        let version = app.apiVersion
        let value = try? await client().styleCheck()
        guard !Task.isCancelled, app.apiVersion == version else { return }
        styleCheck = value
    }

    func answerStyleCheck(_ check: StyleCheck, choice: StyleCheck.Choice) async -> Bool {
        guard !answeringStyleCheck else { return false }
        answeringStyleCheck = true
        defer { answeringStyleCheck = false }
        do {
            try await client().answerStyleCheck(id: check.id, choiceID: choice.id)
            styleCheck = nil
            return true
        } catch {
            fail(error, "Could not save your choice")
            return false
        }
    }

    /// Call again every few seconds while the stage is `reading` to keep progress fresh.
    /// `quiet` keeps a failed read from raising an alert (a check that runs while a sign-in page is open).
    func loadSetup(quiet: Bool = false) async {
        let version = app.apiVersion
        do {
            let value = try await client().setup()
            guard !Task.isCancelled, app.apiVersion == version else { return }
            setup = value
            app.setup = value
        } catch { if !quiet { fail(error, "Could not load your sources") } }
    }

    /// The full list for "More to Connect". `quiet`: a server without connectors (before 0.9) just shows none.
    func loadConnectors(quiet: Bool = false) async {
        let version = app.apiVersion
        do {
            let value = try await client().connectors()
            guard !Task.isCancelled, app.apiVersion == version else { return }
            connectors = value
        } catch { if !quiet { fail(error, "Could not load services") } }
    }

    /// What `/setup` says about a source right now. Nil when it is not listed, which is how an `off` connector looks.
    func status(of id: String) -> Source.Status? {
        setup?.sources.first { $0.id == id }?.status
    }

    /// Setup, and the full connector list too once someone has opened it.
    private func refresh(after source: Source) async {
        await loadSetup()
        if source.isConnector, connectors != nil { await loadConnectors() }
    }

    func loadQuestions() async {
        do { questions = try await client().setupQuestions() } catch { fail(error, "Could not load questions") }
    }

    func loadProfile() async {
        do { profile = try await client().profile() } catch { fail(error, "Could not load what June learned") }
    }

    /// Starts connecting a source. The result says what to do next (open a URL, ask for the phone
    /// permission and send items with `ingest`, or have the Mac read it).
    func connect(_ source: Source) async -> ConnectResponse? {
        busy.insert(source.id)
        defer { busy.remove(source.id) }
        do {
            let response = try await client().connectSource(id: source.id)
            await refresh(after: source)
            return response
        } catch { fail(error, Self.failedToStart(source)); return nil }
    }

    func disconnect(_ source: Source, forget: Bool = false) async {
        busy.insert(source.id)
        defer { busy.remove(source.id) }
        failed.remove(source.id)
        do { try await client().disconnectSource(id: source.id, forget: forget); await refresh(after: source) } catch { fail(error, Self.failedToStop(source)) }
    }

    /// Sends a batch of phone items (up to 500). Returns what the server took and refused.
    func ingest(_ source: IngestSource, items: [IngestItem], title: String = "Could not send your items") async -> IngestResponse? {
        do { return try await client().ingest(source: source, items: items) } catch { fail(error, title); return nil }
    }

    /// Connects a source and does what the server asks: sign in on the web, read the phone, or point to the Mac.
    /// `signInAgain`: the owner chose to start over for a connector that waits for their OK (it replaces that approval).
    /// Without it, a connector that is signed in and waiting is left alone, because a new sign-in would make its approval
    /// useless. `source` is what the caller just read: a Today link reads the connector fresh first, so a connector that
    /// was denied (and is off again) is not held back by older Setup data.
    func connectAndRun(_ source: Source, signInAgain: Bool = false) async {
        if source.isWaitingForApproval, !signInAgain { return }
        notes[source.id] = nil
        denied.remove(source.id)
        failed.remove(source.id)
        // The client that starts a sign-in is the one that finishes it: the server refuses a callback from any other device.
        let starter = SignInStarter(api: app.api, version: app.apiVersion)
        guard let response = await connect(source) else {
            if source.isConnector { failed.insert(source.id) }
            return
        }
        switch response.next {
        case .done:
            if source.isConnector { await settle(source) }
        case .openUrl:
            guard let text = response.url, let url = URL(string: text),
                  let scheme = url.scheme?.lowercased(), scheme == "https" || scheme == "http" else {
                if source.isConnector { failed.insert(source.id) }
                return
            }
            if source.isConnector {
                await signInConnector(source, at: url, started: starter)
            } else {
                busy.insert(source.id)
                let callback = await signIn.signIn(url: url, finishWhen: nil)
                await finish(callback, for: source, started: starter)
                busy.remove(source.id)
                await loadSetup()
            }
        case .onPhone:
            await runPhone(source)
        case .onMac:
            notes[source.id] = "On the Mac, give June Full Disk Access."
        }
    }

    // MARK: Connectors

    /// Shows the service's sign-in. It closes by itself once the server has the sign-in; if the person closes it first,
    /// `settle` finds out what came of it.
    private func signInConnector(_ source: Source, at url: URL, started: SignInStarter) async {
        busy.insert(source.id)
        defer { busy.remove(source.id) }
        let callback = await signIn.signIn(url: url) { [weak self] in
            guard let self else { return true }
            await self.loadSetup(quiet: true)
            return self.status(of: source.id) == .on
        }
        let sent = await finish(callback, for: source, started: started)
        await settle(source)
        // `settle` forgets a failure while the source still says "connecting", so the callback's is put back after it.
        if !sent { failed.insert(source.id) }
    }

    /// The client that started a sign-in, and the connection it belonged to.
    private struct SignInStarter { let api: (any JuneAPI)?; let version: Int }

    /// A sign-in that came back to `june://oauth/callback` (contract 0.11) is finished by the server, which holds the PKCE
    /// verifier. `callback` is whatever address the sheet ended with: only a callback that `OAuthCallback` accepts is sent,
    /// to the server that started the sign-in and by the same client, never to a connection made since. The app never sees
    /// a token. Returns false when the server did not take it (the sign-in has to be started again).
    @discardableResult
    private func finish(_ callback: URL?, for source: Source, started: SignInStarter) async -> Bool {
        guard let callback, let answer = OAuthCallback(url: callback) else { return true }   // none came back, or not this one
        guard let api = started.api, app.apiVersion == started.version else {
            notes[source.id] = Self.startAgain
            return false
        }
        do {
            try await api.oauthCallback(answer)
            return true
        } catch JuneAPIError.server(let status, _, _) where status == 404 || status == 409 {
            // Unknown, already used, or older than ten minutes.
            notes[source.id] = Self.startAgain
        } catch {
            if !error.isCancellation { notes[source.id] = error.userMessage }
        }
        return false
    }

    private static let startAgain = "Start the sign-in again"

    /// After a sign-in: reads `/setup` until the source is on or has an error. One that is not on and not an error after
    /// a few tries is left as it is: still "Connecting" (the page was closed first, or the server is slow), and Setup
    /// keeps checking. One that is off again, or has an error, did not connect.
    private func settle(_ source: Source) async {
        var status: Source.Status?
        for attempt in 0..<max(settleAttempts, 1) {
            if attempt > 0 {
                try? await Task.sleep(for: settleDelay)
                if Task.isCancelled { break }
            }
            await loadSetup(quiet: true)
            status = self.status(of: source.id)
            if status == .on || status == .error { break }
        }
        if Task.isCancelled { return }
        if connectors != nil { await loadConnectors() }
        if status == .connecting || status == .on { failed.remove(source.id) } else { failed.insert(source.id) }
        if status == .on { onConnected?() }
    }

    /// `june://connect/<id>` from a Today card's button: connects that connector from anywhere in the app. Only connectors
    /// (apps June signs in to through their own page). A phone source, such as Contacts or Photos, is never started by a
    /// link: that takes its own switch in Setup. If it does not end connected, asks about it.
    func connectLink(_ id: String, signInAgain: Bool = false) async {
        if setup == nil { await loadSetup(quiet: true) }
        await loadConnectors()
        let source = connectors?.first { $0.id == id && $0.isConnector }
        guard let source else {
            linkFailure = ConnectFailure(id: id, name: nil, reason: nil)
            errorMessage = nil
            return
        }
        guard source.status != .on else { return }
        // Waiting for the owner's OK: say so and let them choose, instead of signing in again behind an open approval.
        if source.isWaitingForApproval, !signInAgain { waitingLink = source; return }
        errorMessage = nil
        await connectAndRun(source, signInAgain: signInAgain)
        if failed.contains(id) || errorMessage != nil {
            linkFailure = ConnectFailure(id: id, name: source.name, reason: errorMessage)
            errorMessage = nil
        }
    }

    /// Asks for the permission, reads the phone and sends the items in batches of 500.
    func runPhone(_ source: Source) async {
        guard let kind = IngestSource(rawValue: source.id), PhoneReaders.canRead(source.id) else {
            notes[source.id] = "Coming later."
            return
        }
        busy.insert(source.id)
        defer { busy.remove(source.id) }
        do {
            var kinds = [kind]
            // Reminders ride along with calendar, but the server refuses items for a source that isn't on.
            if kind == .calendar, setup?.sources.first(where: { $0.id == IngestSource.reminders.rawValue })?.status == .on {
                kinds.append(.reminders)
            }
            var sent = 0
            var refused = 0
            for k in kinds {
                let items = try await PhoneReaders.read(k)
                for start in stride(from: 0, to: items.count, by: 500) {
                    let batch = Array(items[start..<min(start + 500, items.count)])
                    guard let result = await ingest(k, items: batch, title: Self.failedToStart(source)) else { await loadSetup(); return }
                    sent += result.accepted
                    refused += result.refusedCount
                    var note = "Sent \(CountText.items(sent))"
                    if refused > 0 { note += ", \(CountText.number(refused)) skipped" }
                    notes[source.id] = note
                }
            }
            if sent == 0 { notes[source.id] = "Nothing to send yet." }
            await loadSetup()
        } catch let error as PhoneReadError {
            notes[source.id] = error.userMessage
            if error.isDenied { denied.insert(source.id) }
        } catch {
            fail(error, Self.failedToStart(source))
        }
    }

    /// How often keeping up sends a source again.
    static let keepUpEvery: TimeInterval = 60 * 60

    /// Sends the phone's sources that are on again, so what's new (an event added since, a reminder
    /// ticked off) reaches June. Runs when the app becomes active, at most once an hour per source, and
    /// only where June already has permission: it never asks for anything. Resent items replace
    /// what the server has under the same ids.
    func keepUp(now: Date = .now) async {
        guard !app.useSampleData, app.isPaired, (try? client()) != nil else { return }
        await loadSetup()
        let defaults = UserDefaults.standard
        // Markers are kept per server, so pairing with another one starts its history from the top.
        let server = app.activeServer   // where `send` uploads, not an unapplied edit in Settings
        // A source still "connecting" counts too: one whose first read found nothing recent stays
        // that way until something is sent, and its older history is what would turn it on.
        for source in setup?.sources ?? [] where source.where == .phone && (source.status == .on || source.status == .connecting) {
            guard let kind = IngestSource(rawValue: source.id), PhoneReaders.canRead(source.id),
                  PhoneReaders.hasAccess(kind), !busy.contains(source.id) else { continue }
            let key = "JuneKeptUp.\(server).\(source.id)"
            if let last = defaults.object(forKey: key) as? Date, now.timeIntervalSince(last) < Self.keepUpEvery { continue }
            busy.insert(source.id)
            defer { busy.remove(source.id) }
            guard let items = try? await PhoneReaders.read(kind) else { continue }
            var ok = await send(kind, items)
            // Then one more stretch of older history, until it reaches back three years.
            if ok, PhoneReaders.hasHistory(kind) {
                let historyKey = "JuneHistoryBefore.\(server).\(source.id)"
                let calendar = Calendar.current
                let before = defaults.object(forKey: historyKey) as? Date ?? PhoneReaders.since()
                let oldest = calendar.date(byAdding: .year, value: -PhoneReaders.historyYears, to: now) ?? before
                if before > oldest {
                    let from = max(calendar.date(byAdding: .day, value: -PhoneReaders.historyStepDays, to: before) ?? oldest, oldest)
                    if let older = try? await PhoneReaders.readHistory(kind, from: from, to: before) {
                        ok = await send(kind, older)
                        // Photos whose place wasn't looked up yet (the lookups ran out) are sent again
                        // with the same stretch next time, so none are left without a name.
                        if ok, PlaceNames.shared.allLookedUp(older) { defaults.set(from, forKey: historyKey) }
                    }
                }
            }
            if ok { defaults.set(now, forKey: key) }
        }
    }

    /// Sends items in batches of 500. False if a batch didn't go through.
    private func send(_ kind: IngestSource, _ items: [IngestItem]) async -> Bool {
        for start in stride(from: 0, to: items.count, by: 500) {
            let batch = Array(items[start..<min(start + 500, items.count)])
            guard (try? await client().ingest(source: kind, items: batch)) != nil else { return false }
        }
        return true
    }

    /// Drops a question without answering it.
    func skip(_ question: Question) { questions.removeAll { $0.id == question.id } }

    func answer(_ question: Question, with text: String) async {
        do {
            try await client().answerQuestion(id: question.id, answer: text)
            questions.removeAll { $0.id == question.id }
        } catch { fail(error, "Could not save your answer") }
    }

    func decide(_ item: ProfileItem, _ decision: ProfileDecisionRequest.Decision, text: String? = nil) async {
        do {
            let updated = try await client().decideProfile(id: item.id, decision: decision, text: text)
            if let i = profile.firstIndex(where: { $0.id == item.id }) { profile[i] = updated }
        } catch { fail(error, "Could not save your change") }
    }
}
