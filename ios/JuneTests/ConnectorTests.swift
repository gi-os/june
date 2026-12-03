import Foundation
import Testing
@testable import June

/// Connectors (contract 0.9): the new `Source` fields, `GET /setup/connectors`, `june://connect/<id>` and the sign-in flow.
struct ConnectorDecodingTests {
    private let decoder = JuneCoding.makeDecoder()

    @Test func readsASuggestedConnector() throws {
        let source = try decoder.decode(Source.self, from: Data("""
            {"id":"con_notebook","name":"Notebook","where":"server","status":"off","kind":"connector",
             "suggested":true,"why":"You get Notebook invites by mail","does":"Read and add pages"}
            """.utf8))
        #expect(source.isConnector)
        #expect(source.isSuggestion)
        #expect(source.why == "You get Notebook invites by mail")
        #expect(source.does == "Read and add pages")
    }

    @Test func aConnectedConnectorIsNoLongerASuggestion() throws {
        let source = try decoder.decode(Source.self, from: Data("""
            {"id":"con_notebook","name":"Notebook","where":"server","status":"on","kind":"connector","suggested":true,"does":"Read and add pages"}
            """.utf8))
        #expect(!source.isSuggestion)
    }

    @Test func oldSourcesHaveNoneOfIt() throws {
        let source = try decoder.decode(Source.self, from: Data(#"{"id":"mail","name":"Mail","where":"server","status":"on"}"#.utf8))
        #expect(!source.isConnector && !source.isSuggestion)
        #expect(source.suggested == nil && source.why == nil && source.does == nil)
    }

    @Test func aBadValueDoesNotDropTheSource() throws {
        let source = try decoder.decode(Source.self, from: Data("""
            {"id":"con_notebook","name":"Notebook","where":"server","status":"off","kind":"connector",
             "suggested":"yes","why":7,"does":"Read and add pages"}
            """.utf8))
        #expect(source.isConnector)
        #expect(source.suggested == nil && source.why == nil)
        #expect(source.does == "Read and add pages")
    }

    @Test func setupKeepsConnectorFieldsAndTheConnectorListDecodes() throws {
        let setup = try decoder.decode(Setup.self, from: Data("""
            {"stage":"done","sources":[
              {"id":"con_notebook","name":"Notebook","where":"server","status":"off","kind":"connector","suggested":true,"why":"Why","does":"Does"},
              {"id":"mail","name":"Mail","where":"server","status":"on"}],"phases":[]}
            """.utf8))
        #expect(setup.sources.map(\.id) == ["con_notebook", "mail"])
        #expect(setup.sources[0].isSuggestion)
        let list = try decoder.decode([Source].self, from: Data("""
            [{"id":"con_a","name":"A","where":"server","status":"off","kind":"connector","does":"Does a"},
             {"id":"con_b","name":"B","where":"server","status":"on","kind":"connector","does":"Does b"}]
            """.utf8))
        #expect(list.map(\.status) == [.off, .on])
    }
}

struct ConnectLinkTests {
    private func id(_ link: String) -> String? { URL(string: link).flatMap(ConnectLink.sourceID(in:)) }

    @Test func readsTheSourceId() {
        #expect(id("june://connect/con_notebook") == "con_notebook")
        #expect(id("JUNE://Connect/con_notebook") == "con_notebook")
        #expect(id("june://connect/con_notebook/") == "con_notebook")
        #expect(id("june://connect/mail") == "mail")
    }

    @Test func refusesAnythingElse() {
        #expect(id("june://connect") == nil)
        #expect(id("june://connect/") == nil)
        #expect(id("june://connect/a/b") == nil)
        #expect(id("june://connect/con%2F..%2Fx") == nil)
        #expect(id("june://connect/con notebook") == nil)
        #expect(id("june://connect/\(String(repeating: "a", count: 65))") == nil)
        #expect(id("june://pair/con_notebook") == nil)
        #expect(id("https://example.com/connect/con_notebook") == nil)
    }

    @MainActor
    private func store(_ started: Box) -> AppStore {
        let suite = "ConnectLinkTests"
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        let app = AppStore(defaults: defaults)
        app.onConnect = { started.ids.append($0) }
        return app
    }

    @MainActor final class Box { var ids: [String] = [] }

    @Test @MainActor func aCardLinkStartsConnecting() {
        let started = Box()
        let app = store(started)
        app.perform(Action(id: "act_connect_con_notebook", label: "Connect", kind: .link, target: "june://connect/con_notebook"))
        #expect(started.ids == ["con_notebook"])
    }

    @MainActor
    @Test func aLinkFromOutsideTheAppStartsNothing() {
        let started = Box()
        let app = store(started)
        app.open(URL(string: "june://connect/con_tasklist")!)
        app.open(URL(string: "june://connect/contacts")!)
        #expect(started.ids.isEmpty)
    }

    @Test @MainActor func otherLinksAndBadIdsStartNothing() {
        let started = Box()
        let app = store(started)
        app.perform(Action(id: "a", label: "Learned", kind: .link, target: "june://learned"))
        app.perform(Action(id: "b", label: "Connect", kind: .link, target: "june://connect"))
        app.perform(Action(id: "c", label: "Connect", kind: .link, target: "june://connect/a/b"))
        app.perform(Action(id: "d", label: "Connect", kind: .link, target: "june://meetings/mtg_1"))
        #expect(started.ids.isEmpty)
    }
}

/// Stands in for the system's sign-in sheet.
@MainActor
private final class FakeSignIn: SignIn {
    enum Outcome {
        /// The person signs in and the server has it before the sheet is closed.
        case serverFinishes(String)
        /// The sheet is closed before the server has anything.
        case closedEarly
        /// The server says the sign-in failed.
        case serverFails(String)
    }
    var outcome: Outcome = .closedEarly
    /// What the sheet ends with, given the page it opened: `june://oauth/callback?...` for a sign-in that comes back to the app.
    var endsWith: (@MainActor (URL) -> URL?)?
    private(set) var opened: [URL] = []
    private(set) var closedItself = false

    func signIn(url: URL, finishWhen: (@MainActor () async -> Bool)?) async -> URL? {
        opened.append(url)
        if let endsWith { return endsWith(url) }
        switch outcome {
        case .serverFinishes(let id):
            _ = MockState.shared.updateSource(id) { $0.status = .on; $0.suggested = nil }
            // The sheet asks now and then, and closes itself when told.
            if let finishWhen, await finishWhen() { closedItself = true }
        case .closedEarly:
            break
        case .serverFails(let id):
            _ = MockState.shared.updateSource(id) { $0.status = .error }
        }
        return nil
    }

    /// The `state` in the sign-in page's address, as the service sends it back.
    static func state(in url: URL) -> String {
        URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?.first { $0.name == "state" }?.value ?? ""
    }
}

/// The sample server's connectors are shared state, so these run one at a time and start from the seeds.
@Suite(.serialized) @MainActor
struct ConnectorFlowTests {
    /// `SetupStore` holds the app store without owning it, so the test keeps both.
    private struct Rig { let app: AppStore; let store: SetupStore; let fake: FakeSignIn }

    private func makeStore(signInPages: Bool = false, waitsForApproval: Bool = false) -> Rig {
        MockState.shared.resetConnectors()
        let suite = "ConnectorFlowTests"
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        let app = AppStore(defaults: defaults, sampleAPI: MockJuneAPI(signInPages: signInPages, waitsForApproval: waitsForApproval))
        app.useSampleData = true
        let store = SetupStore(app: app)
        let fake = FakeSignIn()
        store.signIn = fake
        store.settleDelay = .milliseconds(1)
        store.settleAttempts = 3
        return Rig(app: app, store: store, fake: fake)
    }

    @Test func sampleSetupListsTwoSuggestionsFirstAndOneConnected() async {
        let rig = makeStore(); let store = rig.store
        defer { withExtendedLifetime(rig) {} }
        await store.loadSetup()
        let sources = store.setup?.sources ?? []
        #expect(sources.prefix(2).map(\.id) == ["con_notebook", "con_tasklist"])
        #expect(sources.prefix(2).allSatisfy { $0.isSuggestion && $0.why != nil && $0.does != nil })
        let connected = sources.filter { $0.isConnector && !$0.isSuggestion }
        #expect(connected.map(\.id) == ["con_drive"])
        #expect(connected.first?.status == .on)
        // The ones in More to Connect are not in Setup.
        #expect(!sources.contains { $0.id == "con_chat" })
    }

    @Test func moreToConnectListsEveryConnectorWithWhatItDoes() async {
        let rig = makeStore(); let store = rig.store
        defer { withExtendedLifetime(rig) {} }
        await store.loadConnectors()
        let list = store.connectors ?? []
        #expect(list.count == 6)
        #expect(list.allSatisfy { $0.isConnector && $0.does?.isEmpty == false })
        #expect(list.filter { $0.status == .on }.count == 1)
    }

    @Test func connectingInTheSampleMovesItToOn() async throws {
        let rig = makeStore(); let store = rig.store; let fake = rig.fake
        defer { withExtendedLifetime(rig) {} }
        await store.loadSetup()
        await store.loadConnectors()
        let notebook = try #require(store.setup?.sources.first { $0.id == "con_notebook" })
        await store.connectAndRun(notebook)
        #expect(fake.opened.isEmpty)   // the sample needs no sign-in page
        #expect(store.status(of: "con_notebook") == .on)
        #expect(store.setup?.sources.first { $0.id == "con_notebook" }?.isSuggestion == false)
        #expect(store.connectors?.first { $0.id == "con_notebook" }?.status == .on)
        #expect(store.failed.isEmpty)
    }

    @Test func todayReloadsOnceAConnectorIsOn() async throws {
        let rig = makeStore(); let store = rig.store
        defer { withExtendedLifetime(rig) {} }
        var reloads = 0
        store.onConnected = { reloads += 1 }
        await store.loadSetup()
        let notebook = try #require(store.setup?.sources.first { $0.id == "con_notebook" })
        await store.connectAndRun(notebook)
        #expect(reloads == 1)
    }

    @Test func disconnectingTurnsItOffAndTakesItOutOfSetup() async throws {
        let rig = makeStore(); let store = rig.store
        defer { withExtendedLifetime(rig) {} }
        await store.loadSetup()
        await store.loadConnectors()
        let drive = try #require(store.setup?.sources.first { $0.id == "con_drive" })
        await store.disconnect(drive)
        #expect(store.status(of: "con_drive") == nil)
        #expect(store.connectors?.first { $0.id == "con_drive" }?.status == .off)
        // And it is not suggested again.
        #expect(store.connectors?.first { $0.id == "con_drive" }?.suggested == nil)
    }

    @Test func signInClosesItselfOnceTheServerHasIt() async throws {
        let rig = makeStore(signInPages: true); let store = rig.store; let fake = rig.fake
        defer { withExtendedLifetime(rig) {} }
        await store.loadSetup()
        let tasklist = try #require(store.setup?.sources.first { $0.id == "con_tasklist" })
        fake.outcome = .serverFinishes("con_tasklist")
        await store.connectAndRun(tasklist)
        #expect(fake.opened.count == 1 && fake.opened[0].host == "example.com" && fake.opened[0].path == "/sign-in/con_tasklist")
        #expect(fake.closedItself)
        #expect(store.status(of: "con_tasklist") == .on)
        #expect(store.failed.isEmpty && store.busy.isEmpty)
    }

    @Test func aSheetClosedEarlyLeavesItConnectingAndNotFailed() async throws {
        let rig = makeStore(signInPages: true); let store = rig.store; let fake = rig.fake
        defer { withExtendedLifetime(rig) {} }
        await store.loadSetup()
        let tasklist = try #require(store.setup?.sources.first { $0.id == "con_tasklist" })
        fake.outcome = .closedEarly
        await store.connectAndRun(tasklist)
        #expect(store.status(of: "con_tasklist") == .connecting)
        #expect(!store.failed.contains("con_tasklist"))
        #expect(store.busy.isEmpty)
    }

    @Test func aFailedSignInSaysSoAndTryAgainWorks() async throws {
        let rig = makeStore(signInPages: true); let store = rig.store; let fake = rig.fake
        defer { withExtendedLifetime(rig) {} }
        await store.loadSetup()
        let tasklist = try #require(store.setup?.sources.first { $0.id == "con_tasklist" })
        fake.outcome = .serverFails("con_tasklist")
        await store.connectAndRun(tasklist)
        #expect(store.failed.contains("con_tasklist"))
        #expect(store.status(of: "con_tasklist") == .error)

        fake.outcome = .serverFinishes("con_tasklist")
        let again = try #require(store.setup?.sources.first { $0.id == "con_tasklist" })
        await store.connectAndRun(again)
        #expect(store.status(of: "con_tasklist") == .on)
        #expect(!store.failed.contains("con_tasklist"))
    }

    @Test func aLinkConnectsFromAnywhere() async {
        let rig = makeStore(signInPages: true); let store = rig.store; let fake = rig.fake
        defer { withExtendedLifetime(rig) {} }
        fake.outcome = .serverFinishes("con_notebook")
        await store.connectLink("con_notebook")   // setup was never opened: the link loads it
        #expect(store.status(of: "con_notebook") == .on)
        #expect(store.linkFailure == nil)
    }

    @Test func aLinkThatFailsAsksAboutIt() async {
        let rig = makeStore(signInPages: true); let store = rig.store; let fake = rig.fake
        defer { withExtendedLifetime(rig) {} }
        fake.outcome = .serverFails("con_notebook")
        await store.connectLink("con_notebook")
        #expect(store.linkFailure == ConnectFailure(id: "con_notebook", name: "Notebook", reason: nil))
        #expect(store.linkFailure?.message == "Notebook is not connected.")
    }

    @Test func aLinkForAnUnknownServiceAsksAboutIt() async {
        let rig = makeStore(); let store = rig.store; let fake = rig.fake
        defer { withExtendedLifetime(rig) {} }
        await store.connectLink("con_nothing")
        #expect(store.linkFailure?.id == "con_nothing")
        #expect(fake.opened.isEmpty)
    }

    @Test func aLinkNeverStartsAPhoneSource() async {
        let rig = makeStore(signInPages: true); let store = rig.store; let fake = rig.fake
        defer { withExtendedLifetime(rig) {} }
        await store.connectLink("contacts")
        #expect(fake.opened.isEmpty)
        #expect(store.status(of: "contacts") == .connecting)   // as the sample seeds it: untouched
        #expect(store.linkFailure?.id == "contacts")
    }

    @Test func connectingSettlesTheTodayCardOnTheStream() async throws {
        // The events go out on a queue the Today stream drains every second, so this uses a sample state of its own:
        // a stream open in another test can't take the event.
        let state = MockState()
        let notebook = try #require(state.allConnectors().first { $0.id == "con_notebook" })
        state.settleConnectCard(for: notebook)
        guard case .card(let card)? = state.drainCardEvents().first else { Issue.record("no card event"); return }
        #expect(card.id == "card_connect_con_notebook" && card.title == "Notebook is connected" && card.actions.isEmpty)
        #expect(state.drainCardEvents().isEmpty)
        // And through the app: connecting settles the card in the sample's Today state.
        let rig = makeStore(); let store = rig.store
        defer { withExtendedLifetime(rig) {} }
        MockState.shared.resetCards()
        await store.loadSetup()
        await store.loadConnectors()
        await store.connectAndRun(try #require(store.connectors?.first { $0.id == "con_notebook" }))
        #expect(MockState.shared.allCards().first { $0.id == "card_connect_con_notebook" }?.title == "Notebook is connected")
    }

    @Test func notNowOnTheCardEndsTheSuggestionEverywhere() async throws {
        let rig = makeStore(); let store = rig.store
        defer { withExtendedLifetime(rig) {} }
        MockState.shared.resetCards()
        _ = try await rig.app.api?.cardAction(cardId: "card_connect_con_notebook", actionId: "act_connect_notnow")
        await store.loadSetup()
        await store.loadConnectors()
        #expect(store.setup?.sources.contains { $0.id == "con_notebook" } == false)      // not in Suggested
        #expect(store.connectors?.first { $0.id == "con_notebook" }?.suggested == nil)
        #expect(store.connectors?.contains { $0.id == "con_notebook" } == true)          // still under More to connect
    }

    @Test func disconnectingTakesTheConnectedCardOffToday() async throws {
        let state = MockState()
        state.dropConnectCard(for: "con_notebook")
        #expect(!state.allCards().contains { $0.id == "card_connect_con_notebook" })
        #expect(state.drainCardEvents().contains { if case .remove("card_connect_con_notebook") = $0 { true } else { false } })
        // Through the app: the card is gone from the sample's Today state, and no new suggestion comes back.
        let rig = makeStore(); let store = rig.store
        defer { withExtendedLifetime(rig) {} }
        MockState.shared.resetCards()
        await store.loadSetup()
        await store.loadConnectors()
        let notebook = try #require(store.connectors?.first { $0.id == "con_notebook" })
        await store.connectAndRun(notebook)
        let connected = try #require(store.setup?.sources.first { $0.id == "con_notebook" })
        await store.disconnect(connected)
        #expect(!MockState.shared.allCards().contains { $0.id == "card_connect_con_notebook" })
        #expect(store.connectors?.first { $0.id == "con_notebook" }?.suggested == nil)
    }

    // MARK: Sign-ins that come back to june://oauth/callback (contract 0.11)

    private func callback(_ query: String) -> URL { URL(string: "june://oauth/callback?\(query)")! }

    @Test func aCallbackFinishesTheSignInThroughTheServer() async throws {
        let rig = makeStore(signInPages: true); let store = rig.store; let fake = rig.fake
        defer { withExtendedLifetime(rig) {} }
        fake.endsWith = { [self] url in callback("state=\(FakeSignIn.state(in: url))&code=abc") }
        await store.loadSetup()
        await store.loadConnectors()
        await store.connectAndRun(try #require(store.connectors?.first { $0.id == "con_notebook" }))
        #expect(store.status(of: "con_notebook") == .on)
        #expect(store.failed.isEmpty)
        #expect(store.notes["con_notebook"] == nil)
    }

    @Test func aCallbackWithAnErrorTellsTheServerAndFailsTheSignIn() async throws {
        let rig = makeStore(signInPages: true); let store = rig.store; let fake = rig.fake
        defer { withExtendedLifetime(rig) {} }
        fake.endsWith = { [self] url in callback("state=\(FakeSignIn.state(in: url))&error=access_denied") }
        await store.loadSetup()
        await store.loadConnectors()
        await store.connectAndRun(try #require(store.connectors?.first { $0.id == "con_notebook" }))
        #expect(store.status(of: "con_notebook") == .error)
        #expect(store.failed.contains("con_notebook"))
    }

    @Test func aCallbackUsedTwiceAsksToStartTheSignInAgain() async throws {
        let rig = makeStore(signInPages: true); let store = rig.store; let fake = rig.fake
        defer { withExtendedLifetime(rig) {} }
        var first: URL?
        fake.endsWith = { [self] url in
            if let first { return first }
            first = callback("state=\(FakeSignIn.state(in: url))&code=abc")
            return first
        }
        await store.loadSetup()
        await store.loadConnectors()
        let notebook = try #require(store.connectors?.first { $0.id == "con_notebook" })
        await store.connectAndRun(notebook)
        #expect(store.status(of: "con_notebook") == .on)
        // A second sign-in whose page sends back the first one's state: the server has used it.
        await store.connectAndRun(notebook)
        #expect(store.notes["con_notebook"] == "Start the sign-in again")
        #expect(store.failed.contains("con_notebook"))
    }

    @Test func anUnknownStateAsksToStartTheSignInAgain() async throws {
        let rig = makeStore(signInPages: true); let store = rig.store; let fake = rig.fake
        defer { withExtendedLifetime(rig) {} }
        fake.endsWith = { [self] _ in callback("state=st_never_made&code=abc") }
        await store.loadSetup()
        await store.loadConnectors()
        await store.connectAndRun(try #require(store.connectors?.first { $0.id == "con_notebook" }))
        #expect(store.notes["con_notebook"] == "Start the sign-in again")
        #expect(store.failed.contains("con_notebook"))
    }

    @Test func anythingElseTheSheetEndsWithIsNotSent() async throws {
        let rig = makeStore(signInPages: true); let store = rig.store; let fake = rig.fake
        defer { withExtendedLifetime(rig) {} }
        var state = ""
        // A page can send the sheet to any june:// link, or to a look-alike. Nothing of it reaches the server.
        let endings = ["june://pair?server=https%3A%2F%2Fexample.com&code=123456", "june://oauth/callback/other?state=%@&code=abc",
                       "https://example.com/oauth/callback?state=%@&code=abc", "june://oauth/callback?state=%@"]
        var next = 0
        fake.endsWith = { url in
            state = FakeSignIn.state(in: url)
            defer { next += 1 }
            return URL(string: endings[next].replacingOccurrences(of: "%@", with: state))
        }
        await store.loadSetup()
        await store.loadConnectors()
        let notebook = try #require(store.connectors?.first { $0.id == "con_notebook" })
        for _ in endings {
            await store.connectAndRun(notebook)
            #expect(!MockState.shared.signInWasUsed(state))
            #expect(store.notes["con_notebook"] == nil)
            #expect(store.status(of: "con_notebook") == .connecting)
        }
    }

    @Test func aCallbackIsNotSentToAConnectionMadeSince() async throws {
        let rig = makeStore(signInPages: true); let store = rig.store; let fake = rig.fake; let app = rig.app
        defer { withExtendedLifetime(rig) {} }
        var state = ""
        fake.endsWith = { [self] url in
            state = FakeSignIn.state(in: url)
            app.useSampleData = false   // the person switched server while the sheet was open
            return callback("state=\(state)&code=abc")
        }
        await store.loadSetup()
        await store.loadConnectors()
        await store.connectAndRun(try #require(store.connectors?.first { $0.id == "con_notebook" }))
        #expect(!MockState.shared.signInWasUsed(state))
        #expect(store.notes["con_notebook"] == "Start the sign-in again")
    }

    @Test func aSignInWaitingForYourOKIsNotStartedAgainBehindTheApproval() async throws {
        let rig = makeStore(signInPages: true, waitsForApproval: true); let store = rig.store; let fake = rig.fake
        defer { withExtendedLifetime(rig) {} }
        fake.endsWith = { [self] url in callback("state=\(FakeSignIn.state(in: url))&code=abc") }
        await store.loadSetup()
        await store.loadConnectors()
        let notebook = try #require(store.connectors?.first { $0.id == "con_notebook" })
        await store.connectAndRun(notebook)
        // The callback worked: the connector is signed in and waits for the owner's yes, which is not a failure.
        let waiting = try #require(store.setup?.sources.first { $0.id == "con_notebook" })
        #expect(waiting.status == .connecting && waiting.isWaitingForApproval)
        #expect(store.failed.isEmpty)
        #expect(fake.opened.count == 1)
        // The row's Try Again is not offered, and a Today card's Connect asks first, so no second sign-in uses up the approval.
        await store.connectAndRun(waiting)
        await store.connectLink("con_notebook")
        #expect(fake.opened.count == 1)
        #expect(store.waitingLink?.id == "con_notebook")
        #expect(store.linkFailure == nil)
        #expect(store.status(of: "con_notebook") == .connecting)
    }

    @Test func theOwnerCanSignInAgainOverAWaitingApproval() async throws {
        let rig = makeStore(signInPages: true, waitsForApproval: true); let store = rig.store; let fake = rig.fake
        defer { withExtendedLifetime(rig) {} }
        fake.endsWith = { [self] url in callback("state=\(FakeSignIn.state(in: url))&code=abc") }
        await store.loadSetup()
        await store.loadConnectors()
        let notebook = try #require(store.connectors?.first { $0.id == "con_notebook" })
        await store.connectAndRun(notebook)
        // An approval that ran out leaves the connector waiting, so the owner has to be able to start over.
        let waiting = try #require(store.setup?.sources.first { $0.id == "con_notebook" })
        await store.connectAndRun(waiting, signInAgain: true)
        #expect(fake.opened.count == 2)
        await store.connectLink("con_notebook", signInAgain: true)
        #expect(fake.opened.count == 3)
    }

    @Test func aConnectorThatWasDeniedIsNotHeldBackByOlderSetupData() async throws {
        let rig = makeStore(signInPages: true, waitsForApproval: true); let store = rig.store; let fake = rig.fake
        defer { withExtendedLifetime(rig) {} }
        fake.endsWith = { [self] url in callback("state=\(FakeSignIn.state(in: url))&code=abc") }
        await store.loadSetup()
        await store.loadConnectors()
        await store.connectAndRun(try #require(store.connectors?.first { $0.id == "con_notebook" }))
        #expect(store.setup?.sources.first { $0.id == "con_notebook" }?.isWaitingForApproval == true)
        // The owner says no on Today: the server signs the connector out. The app's Setup data still says waiting.
        _ = MockState.shared.updateSource("con_notebook") { $0.status = .off; $0.detail = nil }
        #expect(store.setup?.sources.first { $0.id == "con_notebook" }?.isWaitingForApproval == true)
        await store.connectLink("con_notebook")
        #expect(store.waitingLink == nil)
        #expect(fake.opened.count == 2)
    }

    @Test func onlyAConnectorThatWaitsForYourOKIsWaiting() throws {
        func source(_ json: String) throws -> Source { try JuneCoding.makeDecoder().decode(Source.self, from: Data(json.utf8)) }
        let waiting = try source(#"{"id":"con_a","kind":"connector","name":"A","where":"server","status":"connecting","detail":"Waiting for your OK"}"#)
        let unfinished = try source(#"{"id":"con_a","kind":"connector","name":"A","where":"server","status":"connecting"}"#)
        let other = try source(#"{"id":"con_a","kind":"connector","name":"A","where":"server","status":"connecting","detail":"Reading 2023"}"#)
        let connected = try source(#"{"id":"con_a","kind":"connector","name":"A","where":"server","status":"on","detail":"Waiting for your OK"}"#)
        #expect(waiting.isWaitingForApproval)
        #expect(!unfinished.isWaitingForApproval)   // a sheet that was closed early can start again
        #expect(!other.isWaitingForApproval)
        #expect(!connected.isWaitingForApproval)
    }

    @Test func aWaitingConnectorCanAlwaysBeDisconnected() throws {
        func source(_ json: String) throws -> Source { try JuneCoding.makeDecoder().decode(Source.self, from: Data(json.utf8)) }
        let head = #"{"id":"con_a","kind":"connector","name":"A","where":"server","#
        // A suggestion that waits for your OK has no other way out when its approval has run out.
        #expect(try source(head + #""status":"connecting","detail":"Waiting for your OK","suggested":true}"#).canDisconnect)
        #expect(try source(head + #""status":"on"}"#).canDisconnect)
        #expect(try source(head + #""status":"connecting"}"#).canDisconnect)
        #expect(try !source(head + #""status":"off","suggested":true}"#).canDisconnect)
        #expect(try !source(head + #""status":"connecting","suggested":true}"#).canDisconnect)
    }

    @Test func aLinkForOneThatIsConnectedDoesNothing() async {
        let rig = makeStore(signInPages: true); let store = rig.store; let fake = rig.fake
        defer { withExtendedLifetime(rig) {} }
        await store.connectLink("con_drive")
        #expect(fake.opened.isEmpty)
        #expect(store.linkFailure == nil)
    }
}
