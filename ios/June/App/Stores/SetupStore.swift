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
    var errorMessage: String?
    /// One short line per source after a connect ("Sent 1,240 items", "Calendar access is off. …").
    private(set) var notes: [String: String] = [:]
    /// Sources whose phone permission was refused, so the screen can offer Settings.
    private(set) var denied: Set<String> = []

    /// `-JuneSetup YES` opens the setup sheet at launch, even with sample data.
    var forceShow: Bool { UserDefaults.standard.bool(forKey: "JuneSetup") }

    @ObservationIgnored private let webAuth = WebAuth()
    @ObservationIgnored private unowned let app: AppStore
    init(app: AppStore) { self.app = app }

    func reset() { setup = nil; questions = []; profile = []; styleCheck = nil; busy = []; notes = [:]; denied = []; errorMessage = nil }

    private func client() throws -> any JuneAPI {
        guard let api = app.api else { throw JuneAPIError.notConfigured }
        return api
    }

    private func fail(_ error: Error) {
        if error.isCancellation { return }
        errorMessage = error.userMessage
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
            fail(error)
            return false
        }
    }

    /// Call again every few seconds while the stage is `reading` to keep progress fresh.
    func loadSetup() async {
        let version = app.apiVersion
        do {
            let value = try await client().setup()
            guard !Task.isCancelled, app.apiVersion == version else { return }
            setup = value
            app.setup = value
        } catch { fail(error) }
    }

    func loadQuestions() async {
        do { questions = try await client().setupQuestions() } catch { fail(error) }
    }

    func loadProfile() async {
        do { profile = try await client().profile() } catch { fail(error) }
    }

    /// Starts connecting a source. The result says what to do next (open a URL, ask for the phone
    /// permission and send items with `ingest`, or have the Mac read it).
    func connect(_ source: Source) async -> ConnectResponse? {
        busy.insert(source.id)
        defer { busy.remove(source.id) }
        do {
            let response = try await client().connectSource(id: source.id)
            await loadSetup()
            return response
        } catch { fail(error); return nil }
    }

    func disconnect(_ source: Source, forget: Bool = false) async {
        busy.insert(source.id)
        defer { busy.remove(source.id) }
        do { try await client().disconnectSource(id: source.id, forget: forget); await loadSetup() } catch { fail(error) }
    }

    /// Sends a batch of phone items (up to 500). Returns what the server took and refused.
    func ingest(_ source: IngestSource, items: [IngestItem]) async -> IngestResponse? {
        do { return try await client().ingest(source: source, items: items) } catch { fail(error); return nil }
    }

    /// Connects a source and does what the server asks: sign in on the web, read the phone, or point to the Mac.
    func connectAndRun(_ source: Source) async {
        notes[source.id] = nil
        denied.remove(source.id)
        guard let response = await connect(source) else { return }
        switch response.next {
        case .done:
            break
        case .openUrl:
            if let text = response.url, let url = URL(string: text) {
                busy.insert(source.id)
                await webAuth.signIn(url: url)
                busy.remove(source.id)
                await loadSetup()
            }
        case .onPhone:
            await runPhone(source)
        case .onMac:
            notes[source.id] = "On the Mac, give June Full Disk Access."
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
                    guard let result = await ingest(k, items: batch) else { await loadSetup(); return }
                    sent += result.accepted
                    refused += result.refusedCount
                    var note = "Sent \(sent.formatted(.number.locale(Locale(identifier: "en_US")))) items"
                    if refused > 0 { note += ", \(refused) skipped" }
                    notes[source.id] = note
                }
            }
            if sent == 0 { notes[source.id] = "Nothing to send yet." }
            await loadSetup()
        } catch let error as PhoneReadError {
            notes[source.id] = error.userMessage
            if error.isDenied { denied.insert(source.id) }
        } catch {
            fail(error)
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
        } catch { fail(error) }
    }

    func decide(_ item: ProfileItem, _ decision: ProfileDecisionRequest.Decision, text: String? = nil) async {
        do {
            let updated = try await client().decideProfile(id: item.id, decision: decision, text: text)
            if let i = profile.firstIndex(where: { $0.id == item.id }) { profile[i] = updated }
        } catch { fail(error) }
    }
}
