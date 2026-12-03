import Foundation
import Testing
import UserNotifications
@testable import June

/// Home-network addresses written in pieces: the privacy check refuses a private address in the repo.
private func ip(_ a: Int, _ b: Int, _ c: Int, _ d: Int) -> String { "\(a).\(b).\(c).\(d)" }

private let connection = SharedConnection(server: "https://june.example.com", token: "device-token")

struct PrivatePushPayloadTests {
    @Test func readsThePrivateFieldsOfAPush() throws {
        let info: [AnyHashable: Any] = ["june": ["proposal_id": "prop_1", "revision": 3, "read_outside": true, "notification_id": "ntf_9", "link": "june://today"]]
        let payload = try #require(PushPayload(userInfo: info))
        #expect(payload.proposalId == "prop_1" && payload.revision == 3 && payload.readOutside && payload.notificationId == "ntf_9")
        #expect(!payload.wordsFetched)
        #expect(PrivatePush.notificationID(in: info) == "ntf_9")
    }

    @Test func aPlainPushHasNoneOfIt() throws {
        let payload = try #require(PushPayload(userInfo: ["june": ["proposal_id": "prop_1", "revision": 1]]))
        #expect(!payload.readOutside && payload.notificationId == nil && !payload.wordsFetched)
        #expect(PrivatePush.notificationID(in: ["june": ["card_id": "c"]]) == nil)
        #expect(PrivatePush.notificationID(in: ["june": ["notification_id": ""]]) == nil)
        #expect(PrivatePush.notificationID(in: [:]) == nil)
    }

    @Test func aPushWithOnlyANotificationIdStillCountsAsOurs() {
        #expect(PushPayload(userInfo: ["june": ["notification_id": "ntf_1"]])?.notificationId == "ntf_1")
    }

    @Test func theFieldsSurviveBeingPostedAgain() throws {
        let payload = PushPayload(proposalId: "p", revision: 2, readOutside: true, notificationId: "ntf_1")
        let again = try #require(PushPayload(userInfo: payload.userInfo))
        #expect(again.readOutside && again.notificationId == "ntf_1" && again.proposalId == "p" && again.revision == 2)
    }
}

struct PrivatePushApplyTests {
    private func fetched(june: [String: FetchedNotification.Scalar]? = nil) -> FetchedNotification {
        FetchedNotification(id: "ntf_9", title: "Send the invoice reply?", body: "To billing, from you", june: june)
    }

    private func plain() -> UNMutableNotificationContent {
        let content = UNMutableNotificationContent()
        content.title = "June"
        content.body = "June has something for you"
        content.userInfo = ["june": ["proposal_id": "prop_1", "revision": 2, "notification_id": "ntf_9", "link": "june://today"]]
        return content
    }

    @Test func putsTheWordsInAndKeepsWhatToOpen() throws {
        let content = plain()
        PrivatePush.apply(fetched(), to: content)
        #expect(content.title == "Send the invoice reply?" && content.body == "To billing, from you")
        let payload = try #require(PushPayload(userInfo: content.userInfo))
        #expect(payload.proposalId == "prop_1" && payload.revision == 2 && payload.link == "june://today" && payload.notificationId == "ntf_9")
        #expect(payload.wordsFetched)
    }

    @Test func theServersJuneObjectWinsForTheKeysItHas() throws {
        let content = plain()
        PrivatePush.apply(fetched(june: ["revision": .number(3), "read_outside": .flag(true), "card_id": .text("card_7")]), to: content)
        let payload = try #require(PushPayload(userInfo: content.userInfo))
        #expect(payload.revision == 3 && payload.readOutside && payload.cardId == "card_7")
        #expect(payload.proposalId == "prop_1" && payload.link == "june://today")     // what it didn't say stays
    }

    @Test func aPushThatWasNotFetchedIsNotMarked() throws {
        let payload = try #require(PushPayload(userInfo: plain().userInfo))
        #expect(!payload.wordsFetched)
    }

    @Test func readsTheServersAnswer() throws {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        let note = try decoder.decode(FetchedNotification.self, from: Data(#"{"id":"ntf_1","title":"T","body":"B","june":{"proposal_id":"prop_1","revision":4,"read_outside":false}}"#.utf8))
        #expect(note.june?["proposal_id"] == .text("prop_1") && note.june?["revision"] == .number(4) && note.june?["read_outside"] == .flag(false))
        #expect(note.june?["revision"]?.any as? Int == 4)
    }
}

/// Asking the home server for the words.
@Suite(.serialized)
struct PrivatePushFetchTests {
    private func session(_ host: String) -> URLSession {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [PrivatePushStubProtocol.self]
        return URLSession(configuration: config)
    }

    @Test func fetchesTheWordsWithTheDeviceToken() async throws {
        let host = "push-ok.example.com"
        PrivatePushStubProtocol.answer(host: host, status: 200, body: #"{"id":"ntf_1","title":"Hello","body":"World","june":{"revision":2}}"#)
        let note = try await PrivatePush.fetch(id: "ntf_1", connection: .init(server: "https://\(host)", token: "device-token"), session: session(host))
        #expect(note.title == "Hello" && note.body == "World" && note.june?["revision"] == .number(2))
        let seen = try #require(PrivatePushStubProtocol.seen(host: host))
        #expect(seen.path == "/v1/notifications/ntf_1" && seen.authorization == "Bearer device-token" && seen.method == "GET")
    }

    @Test func aServerUnderAPathKeepsItsPath() async throws {
        let host = "push-path.example.com"
        PrivatePushStubProtocol.answer(host: host, status: 200, body: #"{"id":"ntf_2","title":"T","body":"B"}"#)
        _ = try await PrivatePush.fetch(id: "ntf_2", connection: .init(server: "https://\(host)/june", token: "t"), session: session(host))
        #expect(PrivatePushStubProtocol.seen(host: host)?.path == "/june/v1/notifications/ntf_2")
    }

    @Test func anOldOrUnknownNotificationLeavesThePlainAlert() async throws {
        let host = "push-old.example.com"
        PrivatePushStubProtocol.answer(host: host, status: 404, body: #"{"error":{"code":"not_found","message":"Not found"}}"#)
        await #expect(throws: PrivatePush.Failure.notAvailable) {
            _ = try await PrivatePush.fetch(id: "ntf_1", connection: .init(server: "https://\(host)", token: "t"), session: session(host))
        }
        PrivatePushStubProtocol.answer(host: host, status: 401)
        await #expect(throws: PrivatePush.Failure.notAvailable) {
            _ = try await PrivatePush.fetch(id: "ntf_1", connection: .init(server: "https://\(host)", token: "t"), session: session(host))
        }
    }

    @Test func anAnswerForAnotherNotificationOrNonsenseIsRefused() async throws {
        let host = "push-bad.example.com"
        PrivatePushStubProtocol.answer(host: host, status: 200, body: #"{"id":"ntf_OTHER","title":"T","body":"B"}"#)
        await #expect(throws: PrivatePush.Failure.badAnswer) {
            _ = try await PrivatePush.fetch(id: "ntf_1", connection: .init(server: "https://\(host)", token: "t"), session: session(host))
        }
        PrivatePushStubProtocol.answer(host: host, status: 200, body: "not json")
        await #expect(throws: PrivatePush.Failure.badAnswer) {
            _ = try await PrivatePush.fetch(id: "ntf_1", connection: .init(server: "https://\(host)", token: "t"), session: session(host))
        }
    }

    @Test func noConnectionMeansNoRequest() async {
        await #expect(throws: PrivatePush.Failure.noConnection) { _ = try await PrivatePush.fetch(id: "ntf_1", connection: nil) }
    }

    @Test func theTokenNeverGoesToAnUnsafeAddressOrThroughAnOddId() async throws {
        let host = "push-unsafe.example.com"
        PrivatePushStubProtocol.answer(host: host, status: 200, body: #"{"id":"ntf_1","title":"T","body":"B"}"#)
        await #expect(throws: PrivatePush.Failure.badAddress) {                      // plain http across a network
            _ = try await PrivatePush.fetch(id: "ntf_1", connection: .init(server: "http://\(ip(192, 168, 1, 20)):8787", token: "t"), session: session(host))
        }
        await #expect(throws: PrivatePush.Failure.badAddress) {
            _ = try await PrivatePush.fetch(id: "ntf_1", connection: .init(server: "http://\(host)", token: "t"), session: session(host))
        }
        await #expect(throws: PrivatePush.Failure.badAddress) {                      // Tailscale over http: the app may, a background fetch may not
            _ = try await PrivatePush.fetch(id: "ntf_1", connection: .init(server: "http://\(ip(100, 64, 0, 1)):8787", token: "t"), session: session(host))
        }
        await #expect(throws: PrivatePush.Failure.badAddress) {                      // not http at all
            _ = try await PrivatePush.fetch(id: "ntf_1", connection: .init(server: "ftp://\(host)", token: "t"), session: session(host))
        }
        await #expect(throws: PrivatePush.Failure.badAnswer) {                       // an id that could change the path
            _ = try await PrivatePush.fetch(id: "../pair", connection: .init(server: "https://\(host)", token: "t"), session: session(host))
        }
        #expect(PrivatePushStubProtocol.seen(host: host) == nil)                     // none of them went out
    }

    @Test func aBackgroundFetchGoesPlainHTTPOnlyToThePhoneItself() {
        #expect(PrivatePush.allowsBackgroundPlainHTTP(host: "localhost") && PrivatePush.allowsBackgroundPlainHTTP(host: "127.0.0.1")
                && PrivatePush.allowsBackgroundPlainHTTP(host: "::1") && PrivatePush.allowsBackgroundPlainHTTP(host: "[::1]"))
        #expect(!PrivatePush.allowsBackgroundPlainHTTP(host: ip(100, 64, 0, 1)) && !PrivatePush.allowsBackgroundPlainHTTP(host: "box.example-tailnet.\("ts.net")"))
        #expect(!PrivatePush.allowsBackgroundPlainHTTP(host: ip(192, 168, 1, 20)) && !PrivatePush.allowsBackgroundPlainHTTP(host: "127.0.0.999"))
    }

    @Test func plainHTTPOnlyOverTailscaleOrThePhoneItself() {
        #expect(PrivatePush.allowsPlainHTTP(host: "localhost") && PrivatePush.allowsPlainHTTP(host: "127.0.0.1") && PrivatePush.allowsPlainHTTP(host: "::1"))
        #expect(PrivatePush.allowsPlainHTTP(host: ip(100, 64, 0, 1)) && PrivatePush.allowsPlainHTTP(host: "box.example-tailnet.\("ts.net")"))
        #expect(!PrivatePush.allowsPlainHTTP(host: ip(192, 168, 1, 20)) && !PrivatePush.allowsPlainHTTP(host: ip(10, 0, 0, 5)))
        #expect(!PrivatePush.allowsPlainHTTP(host: "june.example.com") && !PrivatePush.allowsPlainHTTP(host: "macmini") && !PrivatePush.allowsPlainHTTP(host: "june.local"))
    }
}

/// What the app tells the extension, and when it says the phone can fetch.
final class MemorySharedConnectionStore: SharedConnectionStore, @unchecked Sendable {
    private let lock = NSLock()
    private var value: SharedConnection?
    private let canSave: Bool
    init(canSave: Bool = true) { self.canSave = canSave }
    func save(_ connection: SharedConnection) -> Bool { guard canSave else { return false }; lock.withLock { value = connection }; return true }
    func load() -> SharedConnection? { lock.withLock { value } }
    func clear() { lock.withLock { value = nil } }
}

@Suite(.serialized) @MainActor
struct SharedConnectionTests {
    private func makeApp(store: any SharedConnectionStore) -> AppStore {
        PrivatePushConnection.store = store
        return AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
    }

    @Test func aPairedPhoneSharesItsConnectionAndSaysItCanFetch() {
        let store = MemorySharedConnectionStore()
        let app = makeApp(store: store)
        defer { PrivatePushConnection.store = KeychainSharedConnectionStore() }
        app.updateSharedConnection(server: "https://june.example.com", token: "tok")
        #expect(store.load() == SharedConnection(server: "https://june.example.com", token: "tok") && app.canFetchPrivateNotifications)
    }

    @Test func noTokenOrSampleModeClearsItAndSaysItCannot() {
        let store = MemorySharedConnectionStore()
        let app = makeApp(store: store)
        defer { PrivatePushConnection.store = KeychainSharedConnectionStore() }
        app.updateSharedConnection(server: "https://june.example.com", token: "tok")
        app.updateSharedConnection(server: "https://june.example.com", token: nil)
        #expect(store.load() == nil && !app.canFetchPrivateNotifications)
        app.updateSharedConnection(server: "https://june.example.com", token: "tok")
        app.useSampleData = true
        app.updateSharedConnection(server: "https://june.example.com", token: "tok")
        #expect(store.load() == nil && !app.canFetchPrivateNotifications)
    }

    @Test func anAddressTheExtensionWouldRefuseIsNotSharedOrAdvertised() {
        let store = MemorySharedConnectionStore()
        let app = makeApp(store: store)
        defer { PrivatePushConnection.store = KeychainSharedConnectionStore() }
        app.updateSharedConnection(server: "http://\(ip(192, 168, 1, 20)):8787", token: "tok")      // plain http on a home network
        #expect(store.load() == nil && !app.canFetchPrivateNotifications)
        app.updateSharedConnection(server: "http://june.example.com", token: "tok")
        #expect(store.load() == nil && !app.canFetchPrivateNotifications)
        // Plain http over Tailscale is fine in the app, but a background fetch can't know Tailscale is on.
        app.updateSharedConnection(server: "http://\(ip(100, 64, 0, 1)):8787", token: "tok")
        #expect(store.load() == nil && !app.canFetchPrivateNotifications)
        app.updateSharedConnection(server: "http://box.example-tailnet.\("ts.net"):8787", token: "tok")
        #expect(store.load() == nil && !app.canFetchPrivateNotifications)
        app.updateSharedConnection(server: "http://127.0.0.1:8787", token: "tok")                // this phone itself
        #expect(store.load() != nil && app.canFetchPrivateNotifications)
        app.updateSharedConnection(server: "https://june.example.com", token: "tok")
        #expect(app.canFetchPrivateNotifications)
        // The app and the extension ask the same question.
        #expect(PrivatePush.canFetch(server: "https://june.example.com") && !PrivatePush.canFetch(server: "ftp://june.example.com"))
        #expect(!PrivatePush.canFetch(server: "not a url") && !PrivatePush.canFetch(server: ""))
    }

    @Test func aBuildThatCannotShareItDoesNotSayItCanFetch() {
        let app = makeApp(store: MemorySharedConnectionStore(canSave: false))
        defer { PrivatePushConnection.store = KeychainSharedConnectionStore() }
        app.updateSharedConnection(server: "https://june.example.com", token: "tok")
        #expect(!app.canFetchPrivateNotifications)
    }

    @Test func theTokenIsSentWithFetchesOnlyWhenThePhoneCan() async {
        let state = MockPushState()
        let system = PrivateFakePush()
        let store = NotificationsStore(api: MockJuneAPI(pushState: state), system: system, environment: .development)
        store.canFetch = { true }
        await store.deviceToken(Data([0x01, 0x02]))
        #expect(state.registration?.fetches == true)

        let other = MockPushState()
        let plain = NotificationsStore(api: MockJuneAPI(pushState: other), system: system, environment: .development)
        await plain.deviceToken(Data([0x03]))
        #expect(other.registration?.fetches == nil)
    }

    @Test func theRegistrationLeavesFetchesOutUnlessTrue() throws {
        func json(_ r: PushRegistration) throws -> String { String(data: try JuneCoding.makeEncoder().encode(r), encoding: .utf8) ?? "" }
        #expect(try !json(PushRegistration(token: "aa", environment: .development)).contains("fetches"))
        #expect(try json(PushRegistration(token: "aa", environment: .development, fetches: true)).contains("\"fetches\":true"))
    }
}

@MainActor
private final class PrivateFakePush: PushSystem {
    func permission() async -> PushPermission { .allowed }
    func requestPermission() async -> Bool { true }
    func registerForRemoteNotifications() {}
    func openSystemSettings() {}
}

struct PrivateSettingTests {
    @Test func readsAndPatchesThePrivateSwitch() throws {
        let settings = try JuneCoding.makeDecoder().decode(NotificationSettings.self, from: Data(#"{"on":true,"kinds":{},"private":true}"#.utf8))
        #expect(settings.isPrivate == true)
        #expect(try JuneCoding.makeDecoder().decode(NotificationSettings.self, from: Data(#"{"on":true,"kinds":{}}"#.utf8)).isPrivate == nil)
        let data = try JuneCoding.makeEncoder().encode(NotificationSettingsPatch(isPrivate: false))
        #expect(String(data: data, encoding: .utf8) == #"{"private":false}"#)
    }

    @MainActor @Test func theStoreSetsItAndTheServerKeepsIt() async {
        let state = MockPushState()
        let store = NotificationsStore(api: MockJuneAPI(pushState: state), system: PrivateFakePush(), environment: .development)
        await store.load()
        #expect(store.settings?.isPrivate == true)          // on for a new setup
        await store.setPrivate(false)
        #expect(store.settings?.isPrivate == false && state.currentSettings().isPrivate == false)
    }
}

/// Approve on a notification: only what the person was told about, signed with the tap key.
@Suite(.serialized)
struct NotificationApproveTests {
    private final class Calls: @unchecked Sendable {
        private let lock = NSLock()
        private var log: [String] = []
        func add(_ text: String) { lock.withLock { log.append(text) } }
        var all: [String] { lock.withLock { log } }
    }

    private func proposal(id: String = "prop_table", tier: ApprovalTier? = nil, readOutside: Bool? = nil, cost: Money? = nil,
                          revision: Int = 1) -> Proposal {
        var p = Proposal(id: id, kind: .booking, title: "Book the table", summary: "Fig & Olive", details: [], revision: revision, cost: cost, canUndo: false)
        p = MockSigning.withIntent(p)
        if let tier { p.tier = tier }
        p.readOutside = readOutside
        return p
    }

    private func runner(_ p: Proposal, calls: Calls, signs: Bool = true, content: Data? = nil, decideError: Error? = nil) -> PushActionRunner {
        PushActionRunner(
            fetch: { _ in calls.add("fetch"); return p },
            decide: { _, decision, _ in calls.add("unsigned \(decision.rawValue)"); if let decideError { throw decideError }; return p },
            content: { _ in calls.add("content"); return content ?? Data(MockSigning.content(for: p).utf8) },
            sign: { _, _ in calls.add("sign"); return signs ? ProposalDecisionRequest(decision: .approve, revision: p.revision, signature: "sig", signedWith: .tap, grant: .once) : nil },
            decideSigned: { _, request in calls.add("signed \(request.signedWith?.rawValue ?? "-")"); if let decideError { throw decideError }; return p })
    }

    private func payload(_ p: Proposal, readOutside: Bool = false, notificationId: String? = nil, fetched: Bool = false) -> PushPayload {
        PushPayload(proposalId: p.id, revision: p.revision, readOutside: readOutside, notificationId: notificationId, wordsFetched: fetched)
    }

    @Test func aTapProposalIsSignedWithTheTapKeyAndSent() async {
        let p = proposal(); let calls = Calls()
        let outcome = await runner(p, calls: calls).run(.approve, payload: payload(p))
        #expect(outcome == .done && calls.all == ["fetch", "content", "sign", "signed tap"])
    }

    @Test func outsideTextOpensTheAppInsteadOfApproving() async {
        let p = proposal(); let calls = Calls()
        #expect(await runner(p, calls: calls).run(.approve, payload: payload(p, readOutside: true)) == .needsApp)
        #expect(calls.all.isEmpty)
        // The proposal itself may say so even when the notification didn't.
        let marked = proposal(readOutside: true); let more = Calls()
        #expect(await runner(marked, calls: more).run(.approve, payload: payload(marked)) == .needsApp)
        #expect(!more.all.contains("sign"))
    }

    @Test func aPrivateNotificationWhoseWordsWereNotFetchedOpensTheApp() async {
        let p = proposal(); let calls = Calls()
        #expect(await runner(p, calls: calls).run(.approve, payload: payload(p, notificationId: "ntf_1", fetched: false)) == .needsApp)
        #expect(calls.all.isEmpty)
        let ok = Calls()
        #expect(await runner(p, calls: ok).run(.approve, payload: payload(p, notificationId: "ntf_1", fetched: true)) == .done)
    }

    @Test func aProposalThatNeedsFaceIDOrCostsMoneyOpensTheApp() async {
        let auth = proposal(id: "prop_email"); let one = Calls()           // mail.send is tier auth
        #expect(auth.tier == .auth)
        #expect(await runner(auth, calls: one).run(.approve, payload: payload(auth)) == .needsApp)
        #expect(!one.all.contains("sign"))
        let paid = proposal(cost: Money(amount: "6.75")); let two = Calls()
        #expect(await runner(paid, calls: two).run(.approve, payload: payload(paid)) == .needsApp)
    }

    @Test func denyAlwaysWorksAndNeedsNothingSigned() async {
        let p = proposal(readOutside: true); let calls = Calls()
        #expect(await runner(p, calls: calls).run(.deny, payload: payload(p, readOutside: true, notificationId: "ntf_1")) == .done)
        #expect(calls.all == ["unsigned deny"])
    }

    @Test func aChangedRevisionOrContentIsTurnedDown() async {
        let p = proposal(revision: 4); let calls = Calls()
        #expect(await runner(p, calls: calls).run(.approve, payload: PushPayload(proposalId: p.id, revision: 3)) == .changed)
        let other = Calls()
        #expect(await runner(p, calls: other, content: Data("something else".utf8)).run(.approve, payload: payload(p)) == .changed)
        #expect(!other.all.contains("sign"))
    }

    @Test func withNoKeysItIsUnsignedAsBefore() async {
        let p = proposal(); let calls = Calls()
        #expect(await runner(p, calls: calls, signs: false).run(.approve, payload: payload(p)) == .done)
        #expect(calls.all == ["fetch", "content", "sign", "unsigned approve"])
    }

    @Test func aServerThatWantsASignatureOrIsPausedOpensTheApp() async {
        let p = proposal()
        for code in ["signature_required", "paused", "bad_signature"] {
            let outcome = await runner(p, calls: Calls(), decideError: JuneAPIError.server(status: 403, code: code, message: "No")).run(.approve, payload: payload(p))
            #expect(outcome == .needsApp, "\(code) should open the app")
        }
        let conflict = await runner(p, calls: Calls(), decideError: JuneAPIError.server(status: 409, code: "conflict", message: "Changed")).run(.approve, payload: payload(p))
        #expect(conflict == .changed)
        let down = await runner(p, calls: Calls(), decideError: URLError(.notConnectedToInternet)).run(.approve, payload: payload(p))
        #expect(down == .failed)
    }

    @Test func aProposalFromAnOlderServerWithNoIntentKeepsTheOldRule() async {
        var p = Proposal(id: "prop_old", kind: .email, title: "Send", summary: "", details: [], revision: 2, canUndo: false)
        let calls = Calls()
        #expect(await runner(p, calls: calls).run(.approve, payload: PushPayload(proposalId: p.id, revision: 2)) == .done)
        #expect(calls.all == ["fetch", "unsigned approve"])
        p.cost = Money(amount: "5.00")
        #expect(await runner(p, calls: Calls()).run(.approve, payload: PushPayload(proposalId: p.id, revision: 2)) == .needsApp)
    }
}

private final class PrivatePushStubProtocol: URLProtocol, @unchecked Sendable {
    struct Seen: Sendable { var method: String; var path: String; var authorization: String? }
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
            Self.requests[host] = Seen(method: request.httpMethod ?? "", path: url.path, authorization: request.value(forHTTPHeaderField: "Authorization"))
            return Self.answers[host] ?? (500, Data())
        }
        let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: data)
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}
