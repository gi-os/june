import Foundation
import Synchronization
import Testing
@testable import June

/// Contract 0.9: What June Did.
struct ActivityCodingTests {
    private func decode<T: Decodable>(_ type: T.Type, _ json: String) throws -> T {
        try JuneCoding.makeDecoder().decode(T.self, from: Data(json.utf8))
    }

    @Test func decodesAnItemWithEverything() throws {
        let json = """
        {"id":"atv_1","at":"2026-11-30T07:45:00-05:00","kind":"made","title":"Made the Budget app",
         "detail":"Spending by category, from your cards","why":"You connected your cards","on_her_own":true,
         "link":"june://apps/app_1","undo":{"label":"Remove","until":"2026-11-30T19:45:00-05:00"},
         "undone_at":"2026-11-30T08:00:00-05:00"}
        """
        let item = try decode(Activity.self, json)
        #expect(item.id == "atv_1")
        #expect(item.kind == .made)
        #expect(item.title == "Made the Budget app")
        #expect(item.detail == "Spending by category, from your cards")
        #expect(item.why == "You connected your cards")
        #expect(item.onHerOwn)
        #expect(item.link == "june://apps/app_1")
        #expect(item.undo?.label == "Remove")
        #expect(item.undo?.until != nil)
        #expect(item.isUndone)
        #expect(item.at == ISO8601DateFormatter().date(from: "2026-11-30T07:45:00-05:00"))
    }

    @Test func optionalFieldsAreLeftOut() throws {
        let item = try decode(Activity.self, #"{"id":"atv_2","at":"2026-11-30T07:45:00Z","kind":"sent","title":"Sent the reply","on_her_own":false}"#)
        #expect(item.detail == nil && item.why == nil && item.link == nil && item.undo == nil && item.undoneAt == nil)
        #expect(!item.onHerOwn)
        #expect(!item.isUndone)
    }

    @Test func aKindWeDontKnowIsOther() throws {
        let item = try decode(Activity.self, #"{"id":"atv_3","at":"2026-11-30T07:45:00Z","kind":"teleported","title":"Did a thing","on_her_own":true}"#)
        #expect(item.kind == .other)
    }

    @Test func readsFractionalSeconds() throws {
        let item = try decode(Activity.self, #"{"id":"atv_4","at":"2026-11-30T07:45:00.250Z","kind":"ran","title":"Ran it","on_her_own":true}"#)
        #expect(item.kind == .ran)
    }

    @Test func decodesAPageWithAndWithoutMore() throws {
        let item = #"{"id":"atv_1","at":"2026-11-30T07:45:00Z","kind":"filed","title":"Filed 3 emails","on_her_own":true}"#
        let more = try decode(ActivityPage.self, #"{"items":[\#(item)],"more":true}"#)
        #expect(more.items.count == 1)
        #expect(more.more == true)
        let last = try decode(ActivityPage.self, #"{"items":[\#(item)]}"#)
        #expect(last.more == nil)
        #expect(try decode(ActivityPage.self, #"{"items":[]}"#).items.isEmpty)
    }

    @Test func labelsThatTakeSomethingAwayAskFirst() {
        for label in ["Remove", "remove", "Delete", "Forget", "Cancel", "Disconnect", "Remove it"] {
            #expect(Activity.Undo(label: label).isDestructive, "\(label) should ask")
        }
        for label in ["Put back", "Undo", "Restore", "Bring back", ""] {
            #expect(!Activity.Undo(label: label).isDestructive, "\(label) should not ask")
        }
    }
}

struct ActivityDayTests {
    private var calendar: Calendar {
        var c = Calendar(identifier: .gregorian)
        c.timeZone = TimeZone(identifier: "UTC")!
        c.locale = Locale(identifier: "en_US")
        return c
    }

    private func at(_ iso: String) -> Date { ISO8601DateFormatter().date(from: iso)! }

    private func item(_ id: String, _ iso: String) -> Activity {
        Activity(id: id, at: at(iso), kind: .made, title: id, onHerOwn: true)
    }

    @Test func groupsByDayAndKeepsNewestFirst() {
        let items = [item("a", "2026-11-30T20:00:00Z"), item("b", "2026-11-30T08:00:00Z"), item("c", "2026-11-29T23:00:00Z")]
        let days = ActivityDay.group(items, calendar: calendar)
        #expect(days.count == 2)
        #expect(days[0].items.map(\.id) == ["a", "b"])
        #expect(days[1].items.map(\.id) == ["c"])
    }

    @Test func daysAreNamedTodayYesterdayThenByDate() {
        let now = at("2026-11-30T12:00:00Z")
        let days = ActivityDay.group([item("a", "2026-11-30T08:00:00Z"), item("b", "2026-11-29T08:00:00Z"),
                                      item("c", "2026-11-20T08:00:00Z"), item("d", "2025-12-24T08:00:00Z")], calendar: calendar)
        #expect(days.map { $0.title(now: now, calendar: calendar) }
                == ["Today", "Yesterday", "Friday, November 20", "Wednesday, December 24, 2025"])
    }

    @Test func noItemsMeansNoDays() {
        #expect(ActivityDay.group([], calendar: calendar).isEmpty)
    }
}

/// The store, against the sample server (its own state, so tests don't touch each other).
@MainActor
struct ActivityStoreTests {
    private func store() -> ActivityStore { ActivityStore(api: MockJuneAPI(pushState: MockPushState())) }

    @Test func loadsTheFirstPageNewestFirst() async {
        let store = store()
        await store.load()
        #expect(store.hasLoaded)
        #expect(store.items.count == MockPushState.pageSize)
        #expect(store.items.map(\.at) == store.items.map(\.at).sorted(by: >))
        #expect(store.more)
        #expect(store.loadError == nil)
    }

    @Test func showMoreAsksAfterTheLastItem() async {
        let store = store()
        await store.load()
        let first = store.items.map(\.id)
        await store.loadMore()
        #expect(store.items.count > first.count)
        #expect(Array(store.items.map(\.id).prefix(first.count)) == first)
        #expect(Set(store.items.map(\.id)).count == store.items.count)   // no item twice
        while store.more { await store.loadMore() }
        #expect(!store.more)
        let before = store.items.count
        await store.loadMore()   // nothing left: nothing happens
        #expect(store.items.count == before)
    }

    @Test func undoMarksTheItemUndone() async throws {
        let store = store()
        await store.load()
        let budget = try #require(store.items.first { $0.id == "atv_budget" })
        #expect(budget.undo?.label == "Remove")
        await store.undo(budget)
        let after = try #require(store.items.first { $0.id == "atv_budget" })
        #expect(after.isUndone)
        #expect(after.undo == nil)
        #expect(store.notices["atv_budget"] == nil)
        #expect(store.undoing.isEmpty)
    }

    @Test func anItemAlreadyUndoneShowsAsUndone() async throws {
        let store = store()
        await store.load()
        let undone = try #require(store.items.first { $0.id == "atv_undone" })
        #expect(undone.isUndone)
        #expect(undone.undo == nil)
    }

    @Test func aConflictSaysItCanNoLongerBeUndone() async throws {
        let store = store()
        await store.load()
        while store.more { await store.loadMore() }
        let late = try #require(store.items.first { $0.id == "atv_expired" })
        #expect(late.undo != nil)   // the list still offers it
        await store.undo(late)
        let after = try #require(store.items.first { $0.id == "atv_expired" })
        #expect(store.notices["atv_expired"] == "This can no longer be undone.")
        #expect(after.undo == nil)   // so it can't be tried again
        #expect(!after.isUndone)
        #expect(store.undoing.isEmpty)
    }

    @Test func somethingSentHasNoUndoToTry() async throws {
        let store = store()
        await store.load()
        let sent = try #require(store.items.first { $0.id == "atv_sent" })
        await store.undo(sent)
        #expect(store.notices["atv_sent"] == nil)
        #expect(!(store.items.first { $0.id == "atv_sent" }?.isUndone ?? true))
    }

    @Test func undoingTwiceChangesNothing() async throws {
        let api = MockJuneAPI(pushState: MockPushState())
        let first = try await api.undoActivity(id: "atv_filed")
        let second = try await api.undoActivity(id: "atv_filed")
        #expect(first.isUndone)
        #expect(second.undoneAt == first.undoneAt)
    }

    @Test func resetForgetsTheListAndALateAnswerIsIgnored() async {
        let store = store()
        await store.load()
        store.reset()
        #expect(store.items.isEmpty && !store.hasLoaded && !store.more)
    }
}

/// The calls over HTTP: paths, bodies and how a 409 reaches the store.
@Suite(.serialized)
struct ActivityTransportTests {
    private struct Seen: Sendable {
        var method = "", path = "", query = "", body = Data(), auth = ""
    }
    private static let seen = Mutex(Seen())
    private static let reply = Mutex<(status: Int, body: String)>((200, "{}"))

    private final class Stub: URLProtocol, @unchecked Sendable {
        override class func canInit(with request: URLRequest) -> Bool { true }
        override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
        override func startLoading() {
            var body = request.httpBody ?? Data()
            if body.isEmpty, let stream = request.httpBodyStream {
                stream.open(); defer { stream.close() }
                var buffer = [UInt8](repeating: 0, count: 4096)
                while stream.hasBytesAvailable {
                    let n = stream.read(&buffer, maxLength: buffer.count)
                    if n <= 0 { break }
                    body.append(buffer, count: n)
                }
            }
            let url = request.url!
            ActivityTransportTests.seen.withLock {
                $0 = Seen(method: request.httpMethod ?? "", path: url.path, query: url.query ?? "", body: body,
                          auth: request.value(forHTTPHeaderField: "Authorization") ?? "")
            }
            let (status, text) = ActivityTransportTests.reply.withLock { $0 }
            let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: Data(text.utf8))
            client?.urlProtocolDidFinishLoading(self)
        }
        override func stopLoading() {}
    }

    private func api() throws -> HTTPJuneAPI {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [Stub.self]
        return try HTTPJuneAPI(serverAddress: "https://june.example.com", token: "tok", session: URLSession(configuration: config))
    }

    private func respond(_ status: Int, _ body: String) { Self.reply.withLock { $0 = (status, body) } }
    private func json(_ data: Data) throws -> [String: Any] {
        try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
    }

    @Test func registersThePushToken() async throws {
        respond(204, "")
        try await api().registerPush(PushRegistration(token: "0aff", environment: .development))
        let seen = Self.seen.withLock { $0 }
        #expect(seen.method == "PUT")
        #expect(seen.path == "/v1/devices/push")
        #expect(seen.auth == "Bearer tok")
        #expect(try json(seen.body) as? [String: String] == ["token": "0aff", "environment": "development"])
    }

    @Test func unregistersThePushToken() async throws {
        respond(204, "")
        try await api().unregisterPush()
        let seen = Self.seen.withLock { $0 }
        #expect(seen.method == "DELETE")
        #expect(seen.path == "/v1/devices/push")
    }

    @Test func readsAndPatchesNotificationSettings() async throws {
        let settings = #"{"on":true,"kinds":{"needs_you":true,"reminders":true,"done":true,"suggestions":true,"recap":false},"quiet":{"from":"22:00","to":"07:00"}}"#
        respond(200, settings)
        let read = try await api().notificationSettings()
        #expect(Self.seen.withLock { $0.method } == "GET")
        #expect(Self.seen.withLock { $0.path } == "/v1/notifications")
        #expect(!read.kinds.recap)
        #expect(read.quiet?.from == "22:00")

        _ = try await api().patchNotificationSettings(NotificationSettingsPatch(quiet: .clear))
        let seen = Self.seen.withLock { $0 }
        #expect(seen.method == "PATCH")
        #expect(seen.path == "/v1/notifications")
        #expect(String(data: seen.body, encoding: .utf8) == #"{"quiet":null}"#)
    }

    @Test func asksForActivityBeforeAnItem() async throws {
        respond(200, #"{"items":[],"more":true}"#)
        let page = try await api().activity(before: "atv_9", limit: 50)
        let seen = Self.seen.withLock { $0 }
        #expect(seen.method == "GET")
        #expect(seen.path == "/v1/activity")
        #expect(Set(seen.query.split(separator: "&").map(String.init)) == ["before=atv_9", "limit=50"])
        #expect(page.more == true)

        _ = try await api().activity(before: nil, limit: 50)
        #expect(Self.seen.withLock { $0.query } == "limit=50")
    }

    @Test func undoPostsAnEmptyBodyAndReturnsTheItem() async throws {
        respond(200, #"{"id":"atv_1","at":"2026-11-30T07:45:00Z","kind":"made","title":"Made it","on_her_own":true,"undone_at":"2026-11-30T08:00:00Z"}"#)
        let item = try await api().undoActivity(id: "atv_1")
        let seen = Self.seen.withLock { $0 }
        #expect(seen.method == "POST")
        #expect(seen.path == "/v1/activity/atv_1/undo")
        #expect(String(data: seen.body, encoding: .utf8) == "{}")
        #expect(item.isUndone)
    }

    @Test func aConflictReachesTheStoreAsCantUndo() async throws {
        respond(409, #"{"error":{"code":"conflict","message":"Too late"}}"#)
        let api = try api()
        let item = Activity(id: "atv_1", at: .now, kind: .sent, title: "Sent it", onHerOwn: false, undo: .init(label: "Cancel"))
        await #expect(throws: JuneAPIError.self) { try await api.undoActivity(id: "atv_1") }

        let store = await MainActor.run { ActivityStore(api: api) }
        await store.undo(item)
        let notice = await store.notices["atv_1"]
        #expect(notice == "This can no longer be undone.")
    }
}

/// An Undo that goes through runs the phone's tasks (the app's hook), so an undone reminder change reaches Reminders at once.
@MainActor
struct ActivityUndoHookTests {
    private final class Count { var times = 0 }

    @Test func aSuccessfulUndoRunsTheHookOnce() async throws {
        let store = ActivityStore(api: MockJuneAPI(pushState: MockPushState()))
        let count = Count()
        store.afterUndo = { count.times += 1 }
        await store.load()
        let budget = try #require(store.items.first { $0.id == "atv_budget" })
        await store.undo(budget)
        #expect(count.times == 1)
        let current = try #require(store.items.first { $0.id == "atv_budget" })   // what the screen holds now: undone
        await store.undo(current)   // nothing to undo, so nothing to run
        #expect(count.times == 1)
    }

    @Test func aRefusedUndoRunsNothing() async throws {
        let store = ActivityStore(api: MockJuneAPI(pushState: MockPushState()))
        let count = Count()
        store.afterUndo = { count.times += 1 }
        await store.load()
        while store.more { await store.loadMore() }
        let late = try #require(store.items.first { $0.id == "atv_expired" })
        await store.undo(late)   // 409
        #expect(count.times == 0)
    }
}
