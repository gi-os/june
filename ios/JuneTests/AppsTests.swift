import Foundation
import Testing
@testable import June

/// Contract 0.9: Apps.
struct AppBlockDecodingTests {

    private func decode<T: Decodable>(_ type: T.Type, _ json: String) throws -> T {
        try JuneCoding.makeDecoder().decode(T.self, from: Data(json.utf8))
    }

    private func view(blocks: String) throws -> AppView {
        try decode(AppView.self, """
        {"id":"app_x","title":"Budget","pebble":"sage","updated_at":"2026-11-30T08:15:00Z","blocks":\(blocks)}
        """)
    }

    @Test func decodesEveryBlockType() throws {
        let app = try view(blocks: """
        [
          {"type":"heading","text":"November"},
          {"type":"text","text":"Be kind to yourself","style":"caption"},
          {"type":"text","text":"Plain"},
          {"type":"stats","items":[{"label":"Spent","value":"$412","detail":"of $2,000","tone":"warn"},{"label":"Left","value":"$1,588"}]},
          {"type":"progress","label":"Groceries","value":412.5,"max":600,"detail":"$187 left","tone":"good"},
          {"type":"list","items":[{"title":"Coffee","detail":"Today","value":"$4","tone":"bad","action_id":"again"},{"title":"Bus"}],"empty":"No spending yet"},
          {"type":"table","columns":["Item","Amount"],"rows":[["Coffee","$4"],["Bus","$3"]]},
          {"type":"chart","kind":"line","points":[{"label":"Nov 1","value":41.2},{"label":"Nov 2","value":12}],"unit":"$"},
          {"type":"form","id":"add","fields":[
            {"id":"name","label":"Name","kind":"text","required":true},
            {"id":"amount","label":"Amount","kind":"money"},
            {"id":"n","label":"Count","kind":"number","value":"2"},
            {"id":"day","label":"Day","kind":"date","value":"2026-11-30"},
            {"id":"cat","label":"Category","kind":"choice","choices":["Food","Fun"],"value":"Food"},
            {"id":"card","label":"By card","kind":"toggle","value":"true"}],
           "submit":{"action_id":"add_expense","label":"Add"}},
          {"type":"buttons","items":[{"action_id":"clear","label":"Clear","style":"destructive"},{"action_id":"go","label":"Go"}]},
          {"type":"divider"}
        ]
        """)
        #expect(app.blocks.count == 11)
        #expect(app.pebble == .sage)
        #expect(app.problem == nil)
        #expect(app.blocks[0] == .heading("November"))
        #expect(app.blocks[1] == .text("Be kind to yourself", style: .caption))
        #expect(app.blocks[2] == .text("Plain", style: .body))
        #expect(app.blocks[3] == .stats([
            .init(label: "Spent", value: "$412", detail: "of $2,000", tone: .warn),
            .init(label: "Left", value: "$1,588", detail: nil, tone: nil)]))
        #expect(app.blocks[4] == .progress(label: "Groceries", value: 412.5, max: 600, detail: "$187 left", tone: .good))
        #expect(app.blocks[5] == .list([.init(title: "Coffee", detail: "Today", value: "$4", tone: .bad, actionId: "again"),
                                        .init(title: "Bus")], empty: "No spending yet"))
        #expect(app.blocks[6] == .table(columns: ["Item", "Amount"], rows: [["Coffee", "$4"], ["Bus", "$3"]]))
        #expect(app.blocks[7] == .chart(kind: .line, points: [.init(label: "Nov 1", value: 41.2), .init(label: "Nov 2", value: 12)], unit: "$"))
        guard case .form(let id, let fields, let submit) = app.blocks[8] else { Issue.record("not a form"); return }
        #expect(id == "add")
        #expect(fields.map(\.kind) == [.text, .money, .number, .date, .choice, .toggle])
        #expect(fields[0].isRequired && !fields[1].isRequired)
        #expect(fields[4].choices == ["Food", "Fun"] && fields[4].value == "Food")
        #expect(submit == .init(actionId: "add_expense", label: "Add"))
        #expect(app.blocks[9] == .buttons([.init(actionId: "clear", label: "Clear", style: .destructive),
                                           .init(actionId: "go", label: "Go", style: nil)]))
        guard case .buttons(let buttons) = app.blocks[9] else { return }
        #expect(buttons[0].resolvedStyle == .destructive && buttons[1].resolvedStyle == .primary)
        #expect(app.blocks[10] == .divider)
    }

    @Test func skipsABlockItDoesNotKnow() throws {
        let app = try view(blocks: """
        [{"type":"heading","text":"One"},
         {"type":"hologram","text":"From a newer server","depth":3},
         {"type":"divider"}]
        """)
        #expect(app.blocks == [.heading("One"), .divider])
    }

    @Test func skipsABlockItCannotReadAndKeepsTheRest() throws {
        let app = try view(blocks: """
        [{"type":"progress","label":"No numbers"},
         {"type":"heading"},
         {"type":"stats","items":[]},
         {"type":"text","text":"Still here"}]
        """)
        #expect(app.blocks == [.text("Still here", style: .body)])
    }

    @Test func aBadValueInsideABlockFallsBackInsteadOfFailing() throws {
        let app = try view(blocks: """
        [{"type":"stats","items":[{"label":"A","value":"1","tone":"sparkly"}]},
         {"type":"form","id":"f","fields":[{"id":"x","label":"X","kind":"colorwheel"}],"submit":{"action_id":"s","label":"Go"}},
         {"type":"buttons","items":[{"action_id":"a","label":"A","style":"loud"}]}]
        """)
        guard case .stats(let tiles) = app.blocks[0], case .form(_, let fields, _) = app.blocks[1],
              case .buttons(let buttons) = app.blocks[2] else { Issue.record("blocks missing"); return }
        #expect(tiles[0].tone == .neutral)
        #expect(fields[0].kind == .text)
        #expect(buttons[0].resolvedStyle == .plain)
    }

    @Test func stopsAtThreeTilesAndTwoHundredBlocks() throws {
        let tiles = (1...5).map { #"{"label":"T\#($0)","value":"\#($0)"}"# }.joined(separator: ",")
        let many = Array(repeating: #"{"type":"divider"}"#, count: 250).joined(separator: ",")
        let app = try view(blocks: #"[{"type":"stats","items":[\#(tiles)]},\#(many)]"#)
        #expect(app.blocks.count == AppView.blockLimit)
        guard case .stats(let shown) = app.blocks[0] else { Issue.record("no stats"); return }
        #expect(shown.map(\.label) == ["T1", "T2", "T3"])
    }

    @Test func aViewWithNoBlocksIsEmpty() throws {
        let empty = try decode(AppView.self, #"{"id":"a","title":"T","pebble":"mist","updated_at":"2026-11-30T08:15:00Z","problem":"Couldn't refresh"}"#)
        #expect(empty.blocks.isEmpty)
        #expect(empty.problem == "Couldn't refresh")
    }

    @Test func decodesAnOfferedApp() throws {
        let list = try decode([AppSummary].self, """
        [{"id":"app_a","title":"Budget","pebble":"ochre","status":"suggested","why":"You connected your cards","proposal_id":"prop_1","updated_at":"2026-11-30T08:15:00Z"},
         {"id":"app_b","title":"Plants","pebble":"sage","status":"ready","updated_at":"2026-11-30T08:15:00Z"},
         {"id":"app_c","title":"Old","pebble":"mist","updated_at":"2026-11-30T08:15:00Z"},
         {"id":"app_d","title":"Newer","pebble":"mist","status":"archived","updated_at":"2026-11-30T08:15:00Z"}]
        """)
        #expect(list.map(\.status) == [.suggested, .ready, .ready, .ready])   // a missing or unknown status is a kept app
        #expect(list[0].why == "You connected your cards" && list[0].proposalId == "prop_1")
        #expect(list[1].why == nil && list[1].proposalId == nil)
        let view = try decode(AppView.self, #"{"id":"app_a","title":"B","pebble":"ochre","status":"suggested","why":"Why","proposal_id":"prop_1","updated_at":"2026-11-30T08:15:00Z","blocks":[]}"#)
        #expect(view.status == .suggested && view.why == "Why" && view.proposalId == "prop_1")
    }

    @Test func decodesTheListAndAnActionResult() throws {
        let list = try decode([AppSummary].self, """
        [{"id":"app_a","title":"Budget","pebble":"ochre","summary":"$412 left this month","updated_at":"2026-11-30T08:15:00Z"},
         {"id":"app_b","title":"Plants","pebble":"someday","updated_at":"2026-11-29T08:15:00.250Z"}]
        """)
        #expect(list.map(\.title) == ["Budget", "Plants"])
        #expect(list[0].summary == "$412 left this month")
        #expect(list[1].summary == nil)
        #expect(list[1].pebble == .clay)   // a pebble this app doesn't know

        let result = try decode(ActionResult.self, """
        {"view":{"id":"app_a","title":"Budget","pebble":"ochre","updated_at":"2026-11-30T08:15:00Z","blocks":[{"type":"divider"}]},
         "message":"Added $12 for coffee",
         "proposal":{"id":"prop_1","kind":"payment","title":"Move $50","summary":"To savings","details":[],"status":"waiting"}}
        """)
        #expect(result.message == "Added $12 for coffee")
        #expect(result.view.blocks == [.divider])
        #expect(result.proposal?.id == "prop_1")
        #expect(try decode(ActionResult.self, #"{"view":{"id":"a","title":"T","pebble":"clay","updated_at":"2026-11-30T08:15:00Z","blocks":[]}}"#).message == nil)
    }

    @Test func aViewSurvivesEncodingAndDecoding() throws {
        let original = AppView(id: "app_x", title: "Budget", pebble: .lilac, updatedAt: Date(timeIntervalSince1970: 1_800_000_000),
                               blocks: [.heading("H"), .text("T", style: .caption),
                                        .stats([.init(label: "A", value: "1", detail: nil, tone: .good)]),
                                        .progress(label: "P", value: 1, max: 2, detail: nil, tone: nil),
                                        .list([.init(title: "R", actionId: "go")], empty: "None"),
                                        .table(columns: ["A"], rows: [["1"]]),
                                        .chart(kind: .bar, points: [.init(label: "L", value: 3)], unit: nil),
                                        .form(id: "f", fields: [Field(id: "n", label: "N", kind: .money, required: true)],
                                              submit: .init(actionId: "s", label: "Go")),
                                        .buttons([.init(actionId: "b", label: "B", style: .destructive)]), .divider],
                               problem: "Oops")
        let data = try JuneCoding.makeEncoder().encode(original)
        let back = try JuneCoding.makeDecoder().decode(AppView.self, from: data)
        #expect(back.blocks == original.blocks)
        #expect(back.problem == "Oops" && back.title == "Budget")
    }
}

// MARK: Routes

/// Answers requests for a test's own host, and remembers what was asked.
private final class AppsStubProtocol: URLProtocol, @unchecked Sendable {
    struct Seen: Sendable { var method: String; var path: String; var body: Data?; var authorization: String? }

    private static let lock = NSLock()
    nonisolated(unsafe) private static var answers: [String: (Int, Data)] = [:]
    nonisolated(unsafe) private static var requests: [String: Seen] = [:]

    static func answer(host: String, status: Int, body: String = "") {
        lock.withLock { answers[host] = (status, Data(body.utf8)) }
    }
    static func seen(host: String) -> Seen? { lock.withLock { requests[host] } }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let url = request.url, let host = url.host else { return }
        var body = request.httpBody
        if body == nil, let stream = request.httpBodyStream {
            stream.open()
            var data = Data()
            var buffer = [UInt8](repeating: 0, count: 4096)
            while stream.hasBytesAvailable {
                let n = stream.read(&buffer, maxLength: buffer.count)
                if n <= 0 { break }
                data.append(buffer, count: n)
            }
            stream.close()
            body = data
        }
        let seen = Seen(method: request.httpMethod ?? "", path: url.path, body: body,
                        authorization: request.value(forHTTPHeaderField: "Authorization"))
        let (status, data) = Self.lock.withLock { () -> (Int, Data) in
            Self.requests[host] = seen
            return Self.answers[host] ?? (500, Data())
        }
        let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: data)
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}

struct AppRouteTests {
    private func api(host: String) throws -> HTTPJuneAPI {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AppsStubProtocol.self]
        return try HTTPJuneAPI(serverAddress: "https://\(host)", token: "test-token", session: URLSession(configuration: config))
    }

    private let view = #"{"id":"app_a","title":"Budget","pebble":"ochre","updated_at":"2026-11-30T08:15:00Z","blocks":[{"type":"divider"}]}"#

    @Test func listsAndOpensApps() async throws {
        let host = "apps-list.example.com"
        let api = try api(host: host)
        AppsStubProtocol.answer(host: host, status: 200, body: #"[{"id":"app_a","title":"Budget","pebble":"ochre","updated_at":"2026-11-30T08:15:00Z"}]"#)
        #expect(try await api.apps().map(\.id) == ["app_a"])
        #expect(AppsStubProtocol.seen(host: host)?.path == "/v1/apps")
        #expect(AppsStubProtocol.seen(host: host)?.method == "GET")
        #expect(AppsStubProtocol.seen(host: host)?.authorization == "Bearer test-token")

        AppsStubProtocol.answer(host: host, status: 200, body: view)
        #expect(try await api.app(id: "app_a").title == "Budget")
        #expect(AppsStubProtocol.seen(host: host)?.path == "/v1/apps/app_a")

        #expect(try await api.refreshApp(id: "app_a").blocks == [.divider])
        #expect(AppsStubProtocol.seen(host: host)?.path == "/v1/apps/app_a/refresh")
        #expect(AppsStubProtocol.seen(host: host)?.method == "POST")
    }

    @Test func sendsFormValuesAsTyped() async throws {
        let host = "apps-action.example.com"
        let api = try api(host: host)
        AppsStubProtocol.answer(host: host, status: 200, body: #"{"view":\#(view),"message":"Added $12 for coffee"}"#)
        let result = try await api.runAppAction(appId: "app_a", actionId: "add_expense",
                                                values: ["expenseName": "Coffee", "amount": "12.00", "card": "true"])
        #expect(result.message == "Added $12 for coffee")
        let seen = try #require(AppsStubProtocol.seen(host: host))
        #expect(seen.path == "/v1/apps/app_a/actions/add_expense")
        #expect(seen.method == "POST")
        let sentBody = try #require(seen.body)
        let body = try #require(JSONSerialization.jsonObject(with: sentBody) as? [String: [String: String]])
        // The ids are the app's own: they are not turned into snake_case.
        #expect(body["values"] == ["expenseName": "Coffee", "amount": "12.00", "card": "true"])

        _ = try await api.runAppAction(appId: "app_a", actionId: "clear", values: nil)
        let bareBody = try #require(AppsStubProtocol.seen(host: host)?.body)
        let bare = try #require(JSONSerialization.jsonObject(with: bareBody) as? [String: Any])
        #expect(bare.isEmpty)
    }

    @Test func aBadValueNamesItsField() async throws {
        let host = "apps-422.example.com"
        let api = try api(host: host)
        AppsStubProtocol.answer(host: host, status: 422, body: #"{"error":{"code":"invalid_request","message":"Enter an amount","field":"amount"}}"#)
        await #expect(throws: JuneAPIError.invalid(field: "amount", message: "Enter an amount")) {
            try await api.runAppAction(appId: "app_a", actionId: "add_expense", values: ["amount": ""])
        }
        // A 422 with no field is an ordinary server error.
        AppsStubProtocol.answer(host: host, status: 422, body: #"{"error":{"code":"invalid_request","message":"Not allowed"}}"#)
        await #expect(throws: JuneAPIError.server(status: 422, code: "invalid_request", message: "Not allowed")) {
            try await api.runAppAction(appId: "app_a", actionId: "add_expense", values: nil)
        }
    }

    @Test func deletesAnAppAndReportsAnUnknownOne() async throws {
        let host = "apps-delete.example.com"
        let api = try api(host: host)
        AppsStubProtocol.answer(host: host, status: 204)
        try await api.deleteApp(id: "app_a")
        #expect(AppsStubProtocol.seen(host: host)?.method == "DELETE")
        #expect(AppsStubProtocol.seen(host: host)?.path == "/v1/apps/app_a")

        AppsStubProtocol.answer(host: host, status: 404, body: #"{"error":{"code":"not_found","message":"App not found"}}"#)
        await #expect(throws: JuneAPIError.server(status: 404, code: "not_found", message: "App not found")) {
            try await api.deleteApp(id: "app_gone")
        }
    }
}

// MARK: The sample apps and the store

@MainActor
struct AppsStoreTests {
    /// A store on the sample server, with its own fresh sample apps.
    /// `AppsStore` doesn't own its `AppStore`, so the tests keep every one alive until the run ends.
    private static var alive: [AppStore] = []

    private func makeStore() -> (AppStore, AppsStore) {
        let app = AppStore(defaults: UserDefaults(suiteName: "AppsStoreTests-\(UUID().uuidString)")!)
        app.useSampleData = true
        Self.alive.append(app)
        return (app, AppsStore(app: app))
    }

    private func stat(_ view: AppView?, _ label: String) -> String? {
        for block in view?.blocks ?? [] {
            if case .stats(let tiles) = block, let tile = tiles.first(where: { $0.label == label }) { return tile.value }
        }
        return nil
    }

    private let goodExpense = ["name": "Coffee beans", "amount": "25", "category": "Groceries", "date": "2026-11-30", "card": "false"]

    @Test func listsTheSampleApps() async throws {
        let (_, store) = makeStore()
        await store.loadList()
        #expect(store.summaries.map(\.title).sorted() == ["Budget", "Coffee spending", "Plants"])
        #expect(store.summaries.filter { $0.status == .suggested }.map(\.id) == [MockApps.coffeeID])
        #expect(store.listError == nil)
    }

    @Test func theSampleBudgetShowsSpendingAgainstLimitsAFormAndRecentSpending() async throws {
        let (_, store) = makeStore()
        await store.load(MockApps.budgetID)
        let view = try #require(store.views[MockApps.budgetID])
        var progress: [String] = [], forms = 0, recent = 0
        for block in view.blocks {
            switch block {
            case .progress(let label, _, _, _, _): progress.append(label)
            case .form(_, let fields, let submit): forms += 1; #expect(submit.actionId == "add_expense"); #expect(fields.contains { $0.kind == .money && $0.isRequired })
            case .list(let rows, let empty): if empty == "No spending yet" { recent = rows.count }
            default: break
            }
        }
        #expect(progress == ["Groceries", "Eating out", "Transport", "Fun", "Home"])
        #expect(forms == 1)
        #expect(recent == 5)
        #expect(stat(view, "Spent") == "$919")
        #expect(stat(view, "Left") == "$361")
    }

    @Test func addingAnExpenseMovesTheTotals() async throws {
        let (_, store) = makeStore()
        await store.load(MockApps.budgetID)
        let outcome = await store.run(MockApps.budgetID, action: "add_expense", values: goodExpense)
        #expect(outcome == .done(message: "Added $25.00 for Coffee beans"))
        let view = try #require(store.views[MockApps.budgetID])
        #expect(stat(view, "Spent") == "$944")
        #expect(stat(view, "Left") == "$336")
        #expect(stat(view, "Entries") == "17")
        // It is the newest line in Recent, and Groceries went up by $25.
        let rows = view.blocks.compactMap { block -> [Block.Row]? in
            if case .list(let rows, let empty) = block, empty == "No spending yet" { return rows } else { return nil }
        }.first
        #expect(rows?.first?.title == "Coffee beans" && rows?.first?.value == "$25.00")
        let groceries = view.blocks.compactMap { block -> Double? in
            if case .progress("Groceries", let value, _, _, _) = block { return value } else { return nil }
        }.first
        #expect(groceries == 437.5)
    }

    @Test func aBadFormValueIsAnErrorOnItsField() async throws {
        let (_, store) = makeStore()
        func run(_ change: (String, String)) async -> AppsStore.Outcome {
            var values = goodExpense
            values[change.0] = change.1
            return await store.run(MockApps.budgetID, action: "add_expense", values: values)
        }
        #expect(await run(("name", "  ")) == .invalid(field: "name", message: "Enter a name"))
        #expect(await run(("amount", "")) == .invalid(field: "amount", message: "Enter an amount"))
        #expect(await run(("amount", "12,5")) == .invalid(field: "amount", message: "Enter an amount"))
        #expect(await run(("amount", "0")) == .invalid(field: "amount", message: "Enter an amount"))
        #expect(await run(("category", "Boats")) == .invalid(field: "category", message: "Choose a category"))
        #expect(await run(("date", "yesterday")) == .invalid(field: "date", message: "Enter a date"))
        // Nothing was added by any of them.
        await store.load(MockApps.budgetID)
        #expect(stat(store.views[MockApps.budgetID], "Entries") == "16")
    }

    @Test func rowsButtonsAndPlantsRunTheirActions() async throws {
        let (_, store) = makeStore()
        #expect(await store.run(MockApps.budgetID, action: "quick_coffee") == .done(message: "Added $4.50 for Coffee"))
        #expect(stat(store.views[MockApps.budgetID], "Entries") == "17")
        #expect(await store.run(MockApps.budgetID, action: "clear_expenses") == .done(message: "Cleared 17 expenses"))
        #expect(stat(store.views[MockApps.budgetID], "Spent") == "$0")
        #expect(stat(store.views[MockApps.budgetID], "Entries") == "0")
        #expect(await store.run(MockApps.plantsID, action: "water_fern") == .done(message: "Watered the fern"))
        #expect(stat(store.views[MockApps.plantsID], "Need water") == "0")
        #expect(await store.run(MockApps.plantsID, action: "nope") == .failed("Action not found"))
        #expect(await store.run("app_missing", action: "x") == .failed("App not found"))
    }

    @Test func anActionOutsideTheAppComesBackAsAProposal() async throws {
        let (_, store) = makeStore()
        var received: Proposal?
        store.onProposal = { received = $0 }
        #expect(await store.run(MockApps.budgetID, action: "set_aside") == .done(message: nil))
        let proposal = try #require(received)
        #expect(proposal.title == "Move $50 to Savings" && proposal.status == .waiting)
        #expect(proposal.cost == Money(amount: "50.00"))
        // The sample server knows it, so the proposal sheet can open it.
        #expect(MockState.shared.proposal(proposal.id) != nil)
    }

    @Test func aSuggestedAppShowsItsViewButWontRunUntilKept() async throws {
        let (_, store) = makeStore()
        await store.loadList()
        let offer = try #require(store.summaries.first { $0.id == MockApps.coffeeID })
        #expect(offer.status == .suggested && offer.why == "You buy coffee most mornings" && offer.proposalId != nil)
        await store.load(MockApps.coffeeID)
        let view = try #require(store.views[MockApps.coffeeID])
        #expect(view.status == .suggested && view.proposalId == offer.proposalId && !view.blocks.isEmpty)
        // Its actions are 409 until you keep it.
        #expect(await store.run(MockApps.coffeeID, action: "log_coffee") == .failed("Keep this app first"))

        #expect(await store.decide(MockApps.coffeeID, keep: true))
        #expect(store.views[MockApps.coffeeID]?.status == .ready)
        #expect(store.views[MockApps.coffeeID]?.proposalId == nil)
        #expect(store.summaries.first { $0.id == MockApps.coffeeID }?.status == .ready)
        #expect(await store.run(MockApps.coffeeID, action: "log_coffee") == .done(message: "Added $4.50 for coffee"))
    }

    @Test func turningDownASuggestedAppRemovesIt() async throws {
        let (_, store) = makeStore()
        await store.loadList()
        #expect(await store.decide(MockApps.coffeeID, keep: false))
        #expect(!store.summaries.contains { $0.id == MockApps.coffeeID })
        await store.loadList()
        #expect(!store.summaries.contains { $0.id == MockApps.coffeeID })
        await store.load(MockApps.coffeeID)
        #expect(store.views[MockApps.coffeeID] == nil)
        #expect(store.loadErrors[MockApps.coffeeID] == "App not found")
    }

    @Test func anExpenseFromAnotherMonthIsKeptButNotCounted() async throws {
        let (_, store) = makeStore()
        var october = goodExpense
        october["date"] = "2026-10-10"
        #expect(await store.run(MockApps.budgetID, action: "add_expense", values: october) == .done(message: "Added $25.00 for Coffee beans"))
        let view = try #require(store.views[MockApps.budgetID])
        #expect(stat(view, "Spent") == "$919" && stat(view, "Entries") == "16")
        let week2 = view.blocks.compactMap { block -> Double? in
            if case .chart(_, let points, _) = block { return points.first { $0.label == "Nov 8" }?.value } else { return nil }
        }.first
        #expect(week2 == 168.8)
        // It is not lost: Recent shows it first, though Biggest and the totals stay on November.
        let recent = view.blocks.compactMap { block -> [String]? in
            if case .list(let rows, _) = block, rows.first?.value == "$25.00" { return rows.map(\.title) } else { return nil }
        }.first
        #expect(recent?.first == "Coffee beans")
        // It is kept: clearing the budget clears it too.
        #expect(await store.run(MockApps.budgetID, action: "clear_expenses") == .done(message: "Cleared 17 expenses"))
    }

    @Test func theCoffeeChartCountsWhatIsLogged() async throws {
        let (_, store) = makeStore()
        func lastWeek() -> Double? {
            store.views[MockApps.coffeeID]?.blocks.compactMap { block -> Double? in
                if case .chart(_, let points, _) = block { return points.last?.value } else { return nil }
            }.first
        }
        await store.load(MockApps.coffeeID)
        #expect(lastWeek() == 19.0)
        #expect(await store.decide(MockApps.coffeeID, keep: true))
        #expect(await store.run(MockApps.coffeeID, action: "log_coffee") == .done(message: "Added $4.50 for coffee"))
        #expect(lastWeek() == 23.5)
    }

    @Test func deletingAnAppRemovesItFromTheList() async throws {
        let (_, store) = makeStore()
        await store.loadList()
        #expect(await store.delete(MockApps.budgetID))
        #expect(Set(store.summaries.map(\.id)) == [MockApps.plantsID, MockApps.coffeeID])
        #expect(store.views[MockApps.budgetID] == nil)
        await store.load(MockApps.budgetID)
        #expect(store.views[MockApps.budgetID] == nil)
        #expect(store.loadErrors[MockApps.budgetID] == "App not found")
        #expect(await store.delete(MockApps.budgetID) == false)
    }

    @Test func aFailedRefreshKeepsTheLastView() async throws {
        let (app, store) = makeStore()
        await store.load(MockApps.budgetID)
        let before = try #require(store.views[MockApps.budgetID])
        // The server loses the app; the page keeps what it had and says why.
        try await app.api?.deleteApp(id: MockApps.budgetID)
        await store.refresh(MockApps.budgetID)
        #expect(store.views[MockApps.budgetID] == before)
        #expect(store.loadErrors[MockApps.budgetID] == "App not found")
    }
}

// MARK: Links

@MainActor
struct AppsLinkTests {
    private func makeApp() -> AppStore {
        let app = AppStore(defaults: UserDefaults(suiteName: "AppsLinkTests-\(UUID().uuidString)")!)
        app.showWelcome = false
        return app
    }

    @Test func appsLinkOpensTheList() {
        let app = makeApp()
        app.open(URL(string: "june://apps")!)
        #expect(app.appsRoute == AppsRoute(app: nil))
        #expect(app.detail == .apps(AppsRoute(app: nil)))
    }

    @Test func theRouteKeepsTheAppYouAreOn() {
        let app = makeApp()
        app.openApps()
        // Moving into an app keeps its place in the route, so a sheet built after folding shows the same page.
        app.appsRoute = AppsRoute(app: "app_budget")
        #expect(app.appsRoute?.app == "app_budget" && app.detail == .apps(AppsRoute(app: "app_budget")))
    }

    @Test func appLinkOpensThatApp() {
        let app = makeApp()
        app.open(URL(string: "june://apps/app_budget")!)
        #expect(app.appsRoute == AppsRoute(app: "app_budget"))
        app.closeDetail()
        #expect(app.appsRoute == nil)
    }

    @Test func aLinkActionOpensAnAppToo() {
        let app = makeApp()
        app.perform(Action(id: "act_open_app", label: "Open", kind: .link, target: "june://apps/app_plants"))
        #expect(app.appsRoute == AppsRoute(app: "app_plants"))
    }

    @Test func anIdThatIsNotAnIdOpensTheList() {
        let app = makeApp()
        for bad in ["..", "a%2Fb", "a.b", "x%20y"] {
            app.appsRoute = nil
            app.open(URL(string: "june://apps/\(bad)")!)
            #expect(app.appsRoute == AppsRoute(app: nil), "\(bad) should open the list")
        }
    }

    @Test func switchingConnectionsClosesTheApps() {
        let app = makeApp()
        app.openApps("app_budget")
        app.useSampleData = false
        #expect(app.appsRoute == nil)
    }
}

// MARK: Charts

struct AppChartDescriptorTests {
    @Test func theAudioGraphFollowsAChartThatChangesInPlace() throws {
        let before = AppChartDescriptor(kind: .bar, points: [.init(label: "A", value: 10), .init(label: "B", value: 20)], unit: "$")
        let descriptor = before.makeChartDescriptor()
        #expect(descriptor.series.first?.dataPoints.compactMap { $0.yValue?.__number } == [10, 20])

        let after = AppChartDescriptor(kind: .bar, points: [.init(label: "A", value: 10), .init(label: "B", value: 24.5), .init(label: "C", value: 3)], unit: "$")
        after.updateChartDescriptor(descriptor)
        #expect(descriptor.series.first?.dataPoints.compactMap { $0.yValue?.__number } == [10, 24.5, 3])
        #expect(descriptor.series.first?.dataPoints.map { $0.xValue.__category } == ["A", "B", "C"])
        #expect(descriptor.summary == after.summary)
    }
}

// MARK: Values

struct AppValueTests {
    @Test func decimalsUseAPoint() {
        #expect(AppValue.decimal("12.50") == "12.50")
        #expect(AppValue.decimal("12,50") == "12.50")
        #expect(AppValue.decimal(" 25 ") == "25")
        #expect(AppValue.decimal("1,234.50") == "1234.50")
        #expect(AppValue.decimal("1.234,50") == "1234.50")
        #expect(AppValue.decimal("1,234,567") == "1234567")
        #expect(AppValue.decimal("1\u{202F}234,5") == "1234.5")
        #expect(AppValue.decimal("") == "")
        #expect(AppValue.decimal("abc") == "abc")   // the server decides what is valid
    }

    @Test func chartNumbersReadWithTheirUnit() {
        #expect(AppUnit.format(412, unit: "$") == "$412")
        #expect(AppUnit.format(1_250, unit: "$") == "$1.3K" || AppUnit.format(1_250, unit: "$") == "$1.2K")
        #expect(AppUnit.format(35, unit: "%") == "35%")
        #expect(AppUnit.format(12, unit: "km") == "12 km")
        #expect(AppUnit.format(41.25, unit: nil, compact: false) == "41.25")
        #expect(AppUnit.format(1_234.5, unit: "$", compact: false) == "$1,234.5")
    }

    @Test func theMockParsesAmountsAsWholeCents() {
        #expect(MockApps.cents("12") == 1_200)
        #expect(MockApps.cents("12.5") == 1_250)
        #expect(MockApps.cents("12.05") == 1_205)
        #expect(MockApps.cents("0.99") == 99)
        for bad in ["", ".5", "12.", "12.345", "1e3", "-4", "12,5", "$12", "twelve"] { #expect(MockApps.cents(bad) == nil, "\(bad)") }
        #expect(MockApps.dollars(91_870) == "$918.70")
        #expect(MockApps.dollars(128_000, whole: true) == "$1,280")
    }
}
