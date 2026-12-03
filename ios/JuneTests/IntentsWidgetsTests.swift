import Foundation
import Testing
@testable import June

private func ip(_ a: Int, _ b: Int, _ c: Int, _ d: Int) -> String { "\(a).\(b).\(c).\(d)" }

private func decodeGlance(_ json: String) throws -> Glance {
    let decoder = JSONDecoder()
    decoder.keyDecodingStrategy = .convertFromSnakeCase
    decoder.dateDecodingStrategy = .iso8601
    return try decoder.decode(Glance.self, from: Data(json.utf8))
}

struct GlanceTests {
    @Test func readsTheGlanceAndSaysWhatToShow() throws {
        let glance = try decodeGlance("""
        { "date": "2026-12-03", "waiting": 2, "working": 1, "updated_at": "2026-12-03T09:00:00Z",
          "cards": [ { "id": "c1", "kind": "promise", "tag": "Promise", "pebble": "clay", "title": "You owe Robin the quote", "proposal_id": "prop_1" },
                     { "id": "c2", "title": "June has something for you", "pebble": "sage" } ] }
        """)
        #expect(glance.cards.count == 2 && glance.cards[0].proposalId == "prop_1" && glance.waiting == 2 && glance.working == 1)
        #expect(glance.headline == "2 waiting for you")
        #expect(glance.spoken == "2 things are waiting for your OK. June is working on one task. On Today: You owe Robin the quote. June has something for you.")
    }

    @Test func theWordsWhenThereIsLittle() throws {
        #expect(try decodeGlance(#"{ "waiting": 1, "working": 0, "cards": [] }"#).headline == "1 waiting for you")
        #expect(try decodeGlance(#"{ "waiting": 0, "working": 0, "cards": [ {"id":"c","title":"Top card"} ] }"#).headline == "Top card")
        let empty = try decodeGlance(#"{ "waiting": 0, "working": 0, "cards": [] }"#)
        #expect(empty.headline == "Nothing waiting." && empty.spoken == "Nothing waiting.")
        #expect(try decodeGlance(#"{ "waiting": 1, "working": 2, "cards": [] }"#).spoken == "One thing is waiting for your OK. June is working on 2 tasks.")
    }
}

@Suite(.serialized)
struct GlanceFetchTests {
    private func session() -> URLSession {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [GlanceStubProtocol.self]
        return URLSession(configuration: config)
    }

    @Test func fetchesWithTheDeviceTokenFromTheSavedConnection() async throws {
        let host = "glance-ok.example.com"
        GlanceStubProtocol.answer(host: host, status: 200, body: #"{"waiting":1,"working":0,"cards":[{"id":"c","title":"Hello"}]}"#)
        let glance = try await GlanceFetch.fetch(connection: .init(server: "https://\(host)", token: "device-token"), session: session())
        #expect(glance.waiting == 1 && glance.cards.first?.title == "Hello")
        let seen = try #require(GlanceStubProtocol.seen(host: host))
        #expect(seen.path == "/v1/glance" && seen.authorization == "Bearer device-token")
    }

    @Test func failuresAreNamedAndNothingGoesToAnUnsafeAddress() async throws {
        let host = "glance-bad.example.com"
        GlanceStubProtocol.answer(host: host, status: 404)
        await #expect(throws: GlanceFetch.Failure.notAvailable) { _ = try await GlanceFetch.fetch(connection: .init(server: "https://\(host)", token: "t"), session: session()) }
        GlanceStubProtocol.answer(host: host, status: 200, body: "nonsense")
        await #expect(throws: GlanceFetch.Failure.badAnswer) { _ = try await GlanceFetch.fetch(connection: .init(server: "https://\(host)", token: "t"), session: session()) }
        await #expect(throws: GlanceFetch.Failure.noConnection) { _ = try await GlanceFetch.fetch(connection: nil) }
        let unsafe = "unsafe-\(host)"
        GlanceStubProtocol.answer(host: unsafe, status: 200, body: #"{"waiting":0,"working":0,"cards":[]}"#)
        await #expect(throws: GlanceFetch.Failure.badAddress) {
            _ = try await GlanceFetch.fetch(connection: .init(server: "http://\(ip(192, 168, 1, 20)):8787", token: "t"), session: session())
        }
        await #expect(throws: GlanceFetch.Failure.badAddress) { _ = try await GlanceFetch.fetch(connection: .init(server: "http://\(unsafe)", token: "t"), session: session()) }
        // Plain http over Tailscale is the app's to use; a widget in the background can't tell Tailscale is on.
        await #expect(throws: GlanceFetch.Failure.badAddress) {
            _ = try await GlanceFetch.fetch(connection: .init(server: "http://\(ip(100, 64, 0, 1)):8787", token: "t"), session: session())
        }
        #expect(GlanceStubProtocol.seen(host: unsafe) == nil)
    }
}

struct LivePlanTests {
    private func orderCard(step: Int, steps: [String] = ["Ordered", "Making", "Ready"]) -> Card {
        Card(id: "card_order", kind: .other, tag: "Order", pebble: .ochre, title: "Your latte", body: nil, actions: [], sources: [], createdAt: .now,
             view: .order(.init(merchant: "Corner Cafe", items: ["Latte"], steps: steps, step: step, eta: "Ready at 8:10")))
    }

    @Test func anOrderCardBecomesAnActivityWithItsOwnWords() throws {
        let plan = try #require(LivePlan.plan(for: orderCard(step: 1)))
        #expect(plan.id == "card_card_order" && plan.cardId == "card_order" && plan.taskId == nil)
        #expect(plan.attributes.title == "Order from Corner Cafe" && plan.attributes.steps == ["Ordered", "Making", "Ready"] && plan.attributes.link == "june://today")
        #expect(plan.state == .init(status: .working, step: 2))               // the card counts from 0, the activity from 1
        #expect(plan.attributes.stepName(for: plan.state) == "Making")
    }

    @Test func theLastStepIsDoneAndAnOddStepIsKeptInRange() throws {
        #expect(try #require(LivePlan.plan(for: orderCard(step: 2))).state == .init(status: .done, step: 3))
        #expect(try #require(LivePlan.plan(for: orderCard(step: 9))).state.status == .done)
        #expect(try #require(LivePlan.plan(for: orderCard(step: -4))).state == .init(status: .working, step: 1))
    }

    @Test func otherCardsHaveNoActivity() {
        let plain = Card(id: "c", kind: .other, tag: "T", pebble: .sage, title: "A", body: nil, actions: [], sources: [], createdAt: .now)
        #expect(LivePlan.plan(for: plain) == nil)
        #expect(LivePlan.plan(for: orderCard(step: 0, steps: [])) == nil)
    }

    @Test func aWorkingTaskIsAnActivityAndAFinishedOneIsNot() throws {
        func task(_ status: DeskTask.Status) -> DeskTask { DeskTask(id: "t1", title: "Sort the receipts", agentId: "local", status: status, updatedAt: .now) }
        let working = try #require(LivePlan.plan(for: task(.working)))
        #expect(working.id == "task_t1" && working.taskId == "t1" && working.attributes.title == "Sort the receipts" && working.state.status == .working)
        #expect(try #require(LivePlan.plan(for: task(.needsYou))).state.status == .needsYou)
        #expect(LivePlan.plan(for: task(.done)) == nil && LivePlan.plan(for: task(.failed)) == nil)
    }

    @Test func changesStartUpdateAndEnd() throws {
        let making = try #require(LivePlan.plan(for: orderCard(step: 1)))
        let ready = try #require(LivePlan.plan(for: orderCard(step: 2)))
        // Nothing running: start it.
        #expect(LivePlan.changes(running: [:], plans: [making]) == .init(start: [making]))
        // Running and the same: nothing. Moved on: update.
        #expect(LivePlan.changes(running: [making.id: making.state], plans: [making]) == .init())
        let moved = try #require(LivePlan.plan(for: orderCard(step: 1)))
        #expect(moved == making)
        // Done: one last update, then it ends.
        #expect(LivePlan.changes(running: [making.id: making.state], plans: [ready]) == .init(update: [ready], end: [ready.id]))
        // Gone from Today: it ends.
        #expect(LivePlan.changes(running: [making.id: making.state], plans: []) == .init(end: [making.id]))
        // Never start one for something that is already done.
        #expect(LivePlan.changes(running: [:], plans: [ready]) == .init())
    }

    @Test func aStateOfAKindItDoesNotKnowStillReads() throws {
        let state = try JSONDecoder().decode(JuneLiveAttributes.ContentState.self, from: Data(#"{"status":"brewing","step":2}"#.utf8))
        #expect(state.status == .working && state.step == 2)
        let done = try JSONDecoder().decode(JuneLiveAttributes.ContentState.self, from: Data(#"{"status":"needs_you"}"#.utf8))
        #expect(done.status == .needsYou && !done.isFinished && JuneLiveAttributes.ContentState(status: .failed).isFinished)
    }
}

@MainActor
private final class FakeLiveHost: LiveActivityHost {
    var allow = true
    private(set) var requested: [String] = []
    private(set) var updated: [String] = []
    private(set) var ended: [String] = []
    var tokenFeed: [String: [String]] = [:]

    func request(_ plan: LivePlan.Plan) async -> String? {
        guard allow else { return nil }
        requested.append(plan.id)
        return plan.id
    }
    func update(id: String, _ state: JuneLiveAttributes.ContentState) async { updated.append(id) }
    func end(id: String) async { ended.append(id) }
    func tokens(id: String) -> AsyncStream<String> {
        let list = tokenFeed[id] ?? []
        return AsyncStream { continuation in
            for token in list { continuation.yield(token) }
            continuation.finish()
        }
    }
}

@MainActor
struct NoLiveActivityHostTests {
    @Test func theMacStartsNothing() async {
        let host = NoLiveActivityHost()
        let plan = LivePlan.Plan(id: "card_1", attributes: JuneLiveAttributes(title: "Order", steps: ["a", "b"], link: "june://today"),
                                 state: .init(status: .working, step: 1), cardId: "card_1", taskId: nil)
        #expect(await host.request(plan) == nil)
        var tokens = 0
        for await _ in host.tokens(id: "card_1") { tokens += 1 }
        #expect(tokens == 0)
    }
}

@Suite(.serialized) @MainActor
struct LiveActivityStoreTests {
    private func order(step: Int, id: String = "card_order_live") -> Card {
        Card(id: id, kind: .other, tag: "Order", pebble: .ochre, title: "Your latte", body: nil, actions: [], sources: [], createdAt: .now,
             view: .order(.init(merchant: "Corner Cafe", items: ["Latte"], steps: ["Ordered", "Making", "Ready"], step: step, eta: nil)))
    }

    private func make(_ host: FakeLiveHost) -> LiveActivityStore {
        MockLiveState.shared.reset()
        return LiveActivityStore(host: host, resolveAPI: { MockJuneAPI() })
    }

    @Test func startsOneAndTellsTheServerItsToken() async {
        let host = FakeLiveHost()
        host.tokenFeed["card_card_order_live"] = ["abcd01"]
        let store = make(host)
        await store.sync(cards: [order(step: 0)], tasks: [])
        #expect(host.requested == ["card_card_order_live"] && store.running.keys.contains("card_card_order_live"))
        for _ in 0..<50 where MockLiveState.shared.token("card_card_order_live") == nil { try? await Task.sleep(nanoseconds: 20_000_000) }
        #expect(MockLiveState.shared.token("card_card_order_live") == "abcd01")
    }

    @Test func aSecondLookDoesNotStartItAgainAndAStepUpdatesIt() async {
        let host = FakeLiveHost()
        let store = make(host)
        await store.sync(cards: [order(step: 0)], tasks: [])
        await store.sync(cards: [order(step: 0)], tasks: [])
        #expect(host.requested.count == 1 && host.updated.isEmpty)
        await store.sync(cards: [order(step: 1)], tasks: [])
        #expect(host.updated == ["card_card_order_live"])
    }

    @Test func endsWhenItIsReadyOrTheCardGoesAndTheServerHearsOfIt() async {
        let host = FakeLiveHost()
        let store = make(host)
        await store.sync(cards: [order(step: 0)], tasks: [])
        MockLiveState.shared.put("card_card_order_live", token: "t", cardId: nil, taskId: nil)
        await store.sync(cards: [order(step: 2)], tasks: [])                    // ready: last update, then it ends
        #expect(host.updated == ["card_card_order_live"] && host.ended == ["card_card_order_live"] && store.running.isEmpty)
        #expect(!MockLiveState.shared.isRegistered("card_card_order_live"))     // DELETE /live/{id}
        // Another one that just disappears from Today.
        await store.sync(cards: [order(step: 0, id: "second")], tasks: [])
        await store.sync(cards: [], tasks: [])
        #expect(host.ended.contains("card_second"))
    }

    @Test func whenTheSystemSaysNoNothingRunsAndAFinishedOrderIsNeverStarted() async {
        let host = FakeLiveHost()
        host.allow = false
        let store = make(host)
        await store.sync(cards: [order(step: 0)], tasks: [])
        #expect(store.running.isEmpty && host.requested.isEmpty)
        let other = FakeLiveHost()
        let again = make(other)
        await again.sync(cards: [order(step: 2)], tasks: [])
        #expect(other.requested.isEmpty)
    }

    @Test func aWorkingTaskGetsOneAndEndAllEndsEverything() async {
        let host = FakeLiveHost()
        let store = make(host)
        let task = DeskTask(id: "t9", title: "Sort the receipts", agentId: "local", status: .working, updatedAt: .now)
        await store.sync(cards: [order(step: 0)], tasks: [task])
        #expect(Set(host.requested) == ["card_card_order_live", "task_t9"])
        await store.endAll()
        #expect(Set(host.ended) == ["card_card_order_live", "task_t9"] && store.running.isEmpty)
    }
}

struct IntentActionsTests {
    private func proposal(_ id: String, _ title: String, revision: Int = 1) -> Proposal {
        var p = Proposal(id: id, kind: .booking, title: title, summary: "", details: [], revision: revision, canUndo: false)
        p = MockSigning.withIntent(p)
        return p
    }

    private final class Calls: @unchecked Sendable {
        private let lock = NSLock()
        private var log: [String] = []
        func add(_ s: String) { lock.withLock { log.append(s) } }
        var all: [String] { lock.withLock { log } }
    }

    private func runner(_ list: [Proposal], calls: Calls, error: Error? = nil) -> PushActionRunner {
        PushActionRunner(fetch: { id in list.first { $0.id == id }! },
                         decide: { id, decision, _ in calls.add("unsigned \(id)"); if let error { throw error }; return list[0] },
                         content: { id in Data(MockSigning.content(for: list.first { $0.id == id }!).utf8) },
                         sign: { p, _ in ProposalDecisionRequest(decision: .approve, revision: p.revision, signature: "sig", signedWith: .tap, grant: .once) },
                         decideSigned: { id, _ in calls.add("signed \(id)"); if let error { throw error }; return list[0] })
    }

    @Test func approvesTheOneRequestThatMatchesWithTheTapKey() async {
        let calls = Calls()
        let list = [proposal("prop_table", "Book the table"), proposal("prop_email", "Send the reply")]
        let result = await IntentActions.approve(title: "table", waiting: { list }, runner: runner(list, calls: calls))
        #expect(result == .init(result: .approved, words: "Approved: Book the table.") && calls.all == ["signed prop_table"])
    }

    @Test func withNoNameAndOneWaitingItApprovesThatOne() async {
        let calls = Calls()
        let list = [proposal("prop_table", "Book the table")]
        #expect(await IntentActions.approve(title: nil, waiting: { list }, runner: runner(list, calls: calls)).result == .approved)
        #expect(await IntentActions.approve(title: "  ", waiting: { list }, runner: runner(list, calls: Calls())).result == .approved)
    }

    @Test func severalMatchesOrNoneNeverGuess() async {
        let calls = Calls()
        let list = [proposal("prop_table", "Book the table"), proposal("prop_table2", "Book the other table")]
        let several = await IntentActions.approve(title: "table", waiting: { list }, runner: runner(list, calls: calls))
        #expect(several.result == .several && several.words == "2 requests are waiting. Open June to choose.")
        let none = await IntentActions.approve(title: "pizza", waiting: { list }, runner: runner(list, calls: calls))
        #expect(none == .init(result: .nothingWaiting, words: "Nothing waiting matches pizza."))
        #expect(await IntentActions.approve(title: nil, waiting: { [] }, runner: runner([], calls: calls)).words == "Nothing is waiting for your OK.")
        #expect(calls.all.isEmpty)
    }

    @Test func whatNeedsFaceIDOrOutsideTextOpensTheApp() async {
        let calls = Calls()
        let email = proposal("prop_email", "Send the reply")                 // tier auth
        let result = await IntentActions.approve(title: "reply", waiting: { [email] }, runner: runner([email], calls: calls))
        #expect(result == .init(result: .needsApp, words: "Open June to approve Send the reply.") && calls.all.isEmpty)
        var outside = proposal("prop_table", "Book the table")
        outside.readOutside = true
        #expect(await IntentActions.approve(title: nil, waiting: { [outside] }, runner: runner([outside], calls: Calls())).result == .needsApp)
    }

    @Test func aChangedProposalOrAFailureIsSaidPlainly() async {
        let list = [proposal("prop_table", "Book the table")]
        let changed = await IntentActions.approve(title: nil, waiting: { list }, runner: runner(list, calls: Calls(), error: JuneAPIError.server(status: 409, code: "conflict", message: "x")))
        #expect(changed == .init(result: .changed, words: "Book the table changed. Check it in June."))
        let failed = await IntentActions.approve(title: nil, waiting: { list }, runner: runner(list, calls: Calls(), error: URLError(.notConnectedToInternet)))
        #expect(failed.result == .failed)
        let down = await IntentActions.approve(title: nil, waiting: { throw URLError(.timedOut) }, runner: runner(list, calls: Calls()))
        #expect(down == .init(result: .failed, words: "Could not reach June."))
    }

    @Test func askAnswersFromMainAndTodayReadsTheGlance() async throws {
        let actions = IntentActions.with(api: { MockJuneAPI() }, keys: { nil })
        let reply = try await actions.ask("  search the web for nothing at all  ")
        #expect(!reply.isEmpty)
        await #expect(throws: IntentActions.Failure.noAnswer) { _ = try await actions.ask("   ") }
        let glance = try await actions.today()
        #expect(glance.waiting >= 0 && !glance.spoken.isEmpty)
    }

    @Test func noConnectionIsSaidInWords() async {
        let actions = IntentActions.live(connection: nil)
        await #expect(throws: IntentActions.Failure.notConnected) { _ = try await actions.ask("hi") }
        let result = await actions.approve(nil)
        #expect(result.result == .failed && result.words == "June isn't connected. Open June to pair this phone.")
    }
}

@MainActor
struct CallLinkTests {
    @Test func theCallLinkOpensTheCallOnChat() {
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        app.tab = .today
        app.open(URL(string: "june://call")!)
        #expect(app.tab == .chat && app.callRequested)
    }

    @Test func onlyThePlainCallLinkIsOne() {
        #expect(DeepLink.parse(URL(string: "june://call")!) == .call)
        #expect(DeepLink.parse(URL(string: "june://call/x")!) == nil)
        #expect(DeepLink.parse(URL(string: "june://call?to=1")!) == nil)
    }

    @Test func aCardLinkOpensItToo() {
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        app.perform(Action(id: "a", label: "Call", kind: .link, target: "june://call"))
        #expect(app.tab == .chat && app.callRequested)
    }
}

private final class GlanceStubProtocol: URLProtocol, @unchecked Sendable {
    struct Seen: Sendable { var path: String; var authorization: String? }
    private static let lock = NSLock()
    nonisolated(unsafe) private static var answers: [String: (Int, Data)] = [:]
    nonisolated(unsafe) private static var requests: [String: Seen] = [:]

    static func answer(host: String, status: Int, body: String = "") { lock.withLock { answers[host] = (status, Data(body.utf8)); requests[host] = nil } }
    static func seen(host: String) -> Seen? { lock.withLock { requests[host] } }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let url = request.url, let host = url.host else { return }
        let (status, data) = Self.lock.withLock { () -> (Int, Data) in
            Self.requests[host] = Seen(path: url.path, authorization: request.value(forHTTPHeaderField: "Authorization"))
            return Self.answers[host] ?? (500, Data())
        }
        let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: data)
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}
