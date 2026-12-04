import Foundation

/// Sample apps (contract 0.9): a budget and a plant list, with invented numbers. Actions change what the
/// sample server keeps in memory, so the screens can be tried without a server.
extension MockJuneAPI {
    private static let notFound = JuneAPIError.server(status: 404, code: "not_found", message: "App not found")

    private func wait() async { try? await Task.sleep(nanoseconds: 80_000_000) }

    func apps() async throws -> [AppSummary] {
        await wait()
        return sampleApps.summaries()
    }

    func app(id: String) async throws -> AppView {
        await wait()
        guard let view = sampleApps.view(id) else { throw Self.notFound }
        return view
    }

    func refreshApp(id: String) async throws -> AppView {
        try await app(id: id)
    }

    func runAppAction(appId: String, actionId: String, values: [String: String]?) async throws -> ActionResult {
        await wait()
        return try sampleApps.run(appId, action: actionId, values: values ?? [:])
    }

    func deleteApp(id: String) async throws {
        await wait()
        guard sampleApps.delete(id) else { throw Self.notFound }
    }
}

/// The sample apps' data, kept in memory. Money is whole cents, never a float.
final class MockApps: @unchecked Sendable {
    static let budgetID = "app_budget"
    static let plantsID = "app_plants"
    /// The month the sample budget reports on. An expense dated in another month is kept but not counted.
    static let month = "2026-11"
    /// An app June made on her own and offers (contract 0.9). Keeping it is approving its proposal.
    static let coffeeID = "app_coffee"
    /// Its own for each sample server, so one run's answer never decides another's.
    let coffeeProposalID = "prop_keep_coffee_" + String(UUID().uuidString.prefix(8)).lowercased()

    private struct Expense {
        var id: Int
        var name: String
        var category: String
        var cents: Int
        var date: String
        var card: Bool
    }

    private struct Plant {
        var id: String
        var name: String
        var every: Int          // days between watering
        var daysSince: Int      // days since it was watered
    }

    private static let limits: [(category: String, cents: Int)] = [
        ("Groceries", 60_000), ("Eating out", 16_000), ("Transport", 15_000), ("Fun", 12_000), ("Home", 25_000)
    ]

    private let lock = NSLock()
    private var gone: Set<String> = []
    private var changed = MockJuneAPI.at(MockJuneAPI.todayKey, 8, 15)
    private var plantsChanged = MockJuneAPI.at(MockJuneAPI.todayKey, 7, 30)
    private var nextExpense = 100
    private var nextProposal = 0
    /// Cups of coffee, as (week of the month, cents). The chart and the totals are made from these.
    private var coffee: [(week: Int, cents: Int)] = [
        (1, 450), (1, 520), (1, 450), (1, 480), (2, 450), (2, 590), (2, 450),
        (3, 410), (3, 450), (3, 520), (3, 450), (4, 480), (4, 450), (4, 520), (4, 450)
    ]
    private var expenses: [Expense] = [
        .init(id: 1, name: "Market", category: "Groceries", cents: 8_640, date: "2026-11-02", card: true),
        .init(id: 2, name: "Noodle bar", category: "Eating out", cents: 2_800, date: "2026-11-05", card: true),
        .init(id: 3, name: "Bus pass", category: "Transport", cents: 5_500, date: "2026-11-03", card: false),
        .init(id: 4, name: "Light bulbs", category: "Home", cents: 1_280, date: "2026-11-04", card: true),
        .init(id: 5, name: "Movie", category: "Fun", cents: 1_800, date: "2026-11-08", card: true),
        .init(id: 6, name: "Supermarket", category: "Groceries", cents: 11_230, date: "2026-11-09", card: true),
        .init(id: 7, name: "Cafe", category: "Eating out", cents: 1_450, date: "2026-11-12", card: false),
        .init(id: 8, name: "Plant pot", category: "Home", cents: 2_400, date: "2026-11-11", card: true),
        .init(id: 9, name: "Market", category: "Groceries", cents: 9_425, date: "2026-11-16", card: true),
        .init(id: 10, name: "Train", category: "Transport", cents: 3_840, date: "2026-11-17", card: true),
        .init(id: 11, name: "Dinner out", category: "Eating out", cents: 7_650, date: "2026-11-19", card: true),
        .init(id: 12, name: "Shelf", category: "Home", cents: 8_900, date: "2026-11-20", card: true),
        .init(id: 13, name: "Concert", category: "Fun", cents: 6_400, date: "2026-11-22", card: true),
        .init(id: 14, name: "Supermarket", category: "Groceries", cents: 11_955, date: "2026-11-23", card: true),
        .init(id: 15, name: "Bike repair", category: "Transport", cents: 6_200, date: "2026-11-26", card: false),
        .init(id: 16, name: "Lunch", category: "Eating out", cents: 2_400, date: "2026-11-27", card: true)
    ]
    private var plants: [Plant] = [
        .init(id: "fern", name: "Fern", every: 3, daysSince: 3),
        .init(id: "basil", name: "Basil", every: 2, daysSince: 1),
        .init(id: "cactus", name: "Cactus", every: 14, daysSince: 5)
    ]

    init() {
        MockState.shared.adopt(Proposal(id: coffeeProposalID, kind: .other, title: "Keep the Coffee spending app?",
                                        summary: "June made it from your card spending. Nothing is shared.",
                                        details: [], revision: 1))
    }

    /// Where the offered app stands, from its proposal: waiting, kept (approved) or removed (denied).
    private enum Offer { case waiting, kept, removed }
    private func offer() -> Offer {
        switch MockState.shared.proposal(coffeeProposalID)?.status {
        case .approved, .done: .kept
        case .denied, .expired, .failed: .removed
        default: .waiting
        }
    }

    /// The expenses that count for the month the budget shows.
    private var monthly: [Expense] { expenses.filter { $0.date.hasPrefix(Self.month) } }

    private func locked<T>(_ body: () throws -> T) rethrows -> T { lock.lock(); defer { lock.unlock() }; return try body() }

    // MARK: Reading

    func summaries() -> [AppSummary] {
        locked {
            var out: [AppSummary] = []
            if !gone.contains(Self.budgetID) {
                let left = Self.limits.reduce(0) { $0 + $1.cents } - monthly.reduce(0) { $0 + $1.cents }
                out.append(AppSummary(id: Self.budgetID, title: "Budget", pebble: .ochre,
                                      summary: left >= 0 ? "\(Self.dollars(left, whole: true)) left this month"
                                                         : "\(Self.dollars(-left, whole: true)) over this month",
                                      updatedAt: changed))
            }
            if !gone.contains(Self.coffeeID), offer() != .removed {
                let kept = offer() == .kept
                out.append(AppSummary(id: Self.coffeeID, title: "Coffee spending", pebble: .clay,
                                      status: kept ? .ready : .suggested,
                                      summary: "\(Self.dollars(coffee.reduce(0) { $0 + $1.cents }, whole: true)) this month",
                                      why: kept ? nil : "You buy coffee most mornings",
                                      proposalId: kept ? nil : coffeeProposalID, updatedAt: plantsChanged.addingTimeInterval(-3_600)))
            }
            if !gone.contains(Self.plantsID) {
                let due = plants.filter { $0.daysSince >= $0.every }.count
                out.append(AppSummary(id: Self.plantsID, title: "Plants", pebble: .sage,
                                      summary: due == 0 ? "All watered" : "\(due) need\(due == 1 ? "s" : "") water",
                                      updatedAt: plantsChanged))
            }
            return out.sorted { $0.updatedAt > $1.updatedAt }
        }
    }

    func view(_ id: String) -> AppView? {
        locked {
            guard !gone.contains(id) else { return nil }
            switch id {
            case Self.budgetID: return budgetView()
            case Self.plantsID: return plantsView()
            case Self.coffeeID: return offer() == .removed ? nil : coffeeView()
            default: return nil
            }
        }
    }

    func delete(_ id: String) -> Bool {
        locked {
            guard [Self.budgetID, Self.plantsID, Self.coffeeID].contains(id), !gone.contains(id) else { return false }
            gone.insert(id)
            return true
        }
    }

    // MARK: Actions

    func run(_ id: String, action: String, values: [String: String]) throws -> ActionResult {
        try locked {
            guard [Self.budgetID, Self.plantsID, Self.coffeeID].contains(id), !gone.contains(id), offer() != .removed || id != Self.coffeeID else {
                throw JuneAPIError.server(status: 404, code: "not_found", message: "App not found")
            }
            // A suggested app only shows its view until it is kept.
            if id == Self.coffeeID, offer() == .waiting {
                throw JuneAPIError.server(status: 409, code: "conflict", message: "Keep this app first")
            }
            switch (id, action) {
            case (Self.budgetID, "add_expense"):
                let expense = try newExpense(values)
                return ActionResult(view: budgetView(), message: "Added \(Self.dollars(expense.cents)) for \(expense.name)")
            case (Self.budgetID, "quick_coffee"):
                return quick("Coffee", "Eating out", 450)
            case (Self.budgetID, "quick_lunch"):
                return quick("Lunch", "Eating out", 1_200)
            case (Self.budgetID, "quick_bus"):
                return quick("Bus", "Transport", 290)
            case (Self.budgetID, "set_aside"):
                // Moving money is outside the app, so it comes back as a proposal to approve.
                nextProposal += 1
                let proposal = Proposal(id: "prop_savings_\(nextProposal)", kind: .payment, title: "Move $50 to Savings",
                                        summary: "From Checking to Savings.",
                                        details: [.init(label: "From", value: "Checking"), .init(label: "To", value: "Savings")],
                                        cost: Money(amount: "50.00"), paysFrom: "Checking")
                MockState.shared.adopt(proposal)
                return ActionResult(view: budgetView(), message: nil, proposal: proposal)
            case (Self.budgetID, "clear_expenses"):
                let count = expenses.count
                expenses = []
                changed = .now
                return ActionResult(view: budgetView(), message: "Cleared \(count) expense\(count == 1 ? "" : "s")")
            case (Self.coffeeID, "log_coffee"):
                coffee.append((4, 450))
                return ActionResult(view: coffeeView(), message: "Added $4.50 for coffee")
            case (Self.plantsID, let water) where water.hasPrefix("water_"):
                let plantID = String(water.dropFirst("water_".count))
                guard let i = plants.firstIndex(where: { $0.id == plantID }) else { throw JuneAPIError.server(status: 404, code: "not_found", message: "Action not found") }
                plants[i].daysSince = 0
                plantsChanged = .now
                return ActionResult(view: plantsView(), message: "Watered the \(plants[i].name.lowercased())")
            default:
                throw JuneAPIError.server(status: 404, code: "not_found", message: "Action not found")
            }
        }
    }

    private func quick(_ name: String, _ category: String, _ cents: Int) -> ActionResult {
        add(name, category, cents, date: MockJuneAPI.todayKey, card: true)
        return ActionResult(view: budgetView(), message: "Added \(Self.dollars(cents)) for \(name)")
    }

    @discardableResult
    private func add(_ name: String, _ category: String, _ cents: Int, date: String, card: Bool) -> Expense {
        let expense = Expense(id: nextExpense, name: name, category: category, cents: cents, date: date, card: card)
        nextExpense += 1
        expenses.append(expense)
        changed = .now
        return expense
    }

    /// Checks the form like the server would: a bad value is a 422 that names the field.
    private func newExpense(_ values: [String: String]) throws -> Expense {
        func invalid(_ field: String, _ message: String) -> JuneAPIError { .invalid(field: field, message: message) }
        let name = (values["name"] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty else { throw invalid("name", "Enter a name") }
        guard let cents = Self.cents(values["amount"] ?? ""), cents > 0 else { throw invalid("amount", "Enter an amount") }
        let category = values["category"] ?? ""
        guard Self.limits.contains(where: { $0.category == category }) else { throw invalid("category", "Choose a category") }
        let date = values["date"] ?? ""
        guard DayKey.date(date) != nil else { throw invalid("date", "Enter a date") }
        return add(name, category, cents, date: date, card: values["card"] == "true")
    }

    // MARK: Budget

    private func budgetView() -> AppView {
        let spent = monthly.reduce(0) { $0 + $1.cents }
        let limit = Self.limits.reduce(0) { $0 + $1.cents }
        let left = limit - spent
        var blocks: [Block] = [
            .heading("November"),
            .stats([
                .init(label: "Spent", value: Self.dollars(spent, whole: true), detail: "of \(Self.dollars(limit, whole: true))", tone: nil),
                .init(label: left >= 0 ? "Left" : "Over", value: Self.dollars(abs(left), whole: true), detail: nil,
                      tone: left < 0 ? .bad : (left * 10 < limit ? .warn : .good)),
                .init(label: "Entries", value: "\(monthly.count)", detail: "this month", tone: nil)
            ]),
            .heading("By category")
        ]
        for (category, cap) in Self.limits {
            let used = monthly.filter { $0.category == category }.reduce(0) { $0 + $1.cents }
            let ratio = Double(used) / Double(cap)
            let detail = used <= cap ? "\(Self.dollars(cap - used, whole: true)) left" : "\(Self.dollars(used - cap, whole: true)) over"
            blocks.append(.progress(label: category, value: Double(used) / 100, max: Double(cap) / 100, detail: detail,
                                    tone: ratio > 1 ? .bad : (ratio >= 0.85 ? .warn : (ratio < 0.4 ? .good : .neutral))))
        }
        blocks += [.heading("By week"), .chart(kind: .bar, points: weeks(), unit: "$")]
        blocks += [
            .heading("Add expense"),
            .form(id: "add_expense", fields: [
                Field(id: "name", label: "Name", kind: .text, required: true),
                Field(id: "amount", label: "Amount", kind: .money, required: true),
                Field(id: "category", label: "Category", kind: .choice, choices: Self.limits.map(\.category), value: "Groceries"),
                Field(id: "date", label: "Date", kind: .date, value: MockJuneAPI.todayKey),
                Field(id: "card", label: "Paid by card", kind: .toggle, value: "false")
            ], submit: .init(actionId: "add_expense", label: "Add")),
            .heading("Quick add"),
            .list([
                .init(title: "Coffee", detail: "Eating out", value: "$4.50", actionId: "quick_coffee"),
                .init(title: "Lunch", detail: "Eating out", value: "$12.00", actionId: "quick_lunch"),
                .init(title: "Bus", detail: "Transport", value: "$2.90", actionId: "quick_bus")
            ], empty: nil),
            .heading("Recent"),
            // Newest entry first, whatever its date, so an expense added for another month still shows up here.
            .list(expenses.sorted { $0.id > $1.id }.prefix(5).map { e in
                .init(title: e.name, detail: "\(e.category) · \(DayKey.short(e.date))\(e.card ? " · Card" : "")",
                      value: Self.dollars(e.cents), tone: nil, actionId: nil)
            }, empty: "No spending yet")
        ]
        let biggest = monthly.sorted { $0.cents > $1.cents }.prefix(3)
        if !biggest.isEmpty {
            blocks += [.heading("Biggest"),
                       .table(columns: ["Item", "Category", "Amount"],
                              rows: biggest.map { [$0.name, $0.category, Self.dollars($0.cents)] })]
        }
        blocks += [
            .divider,
            .text("Sample numbers, kept on this phone.", style: .caption),
            .buttons([.init(actionId: "set_aside", label: "Move $50 to Savings", style: .plain),
                      .init(actionId: "clear_expenses", label: "Clear expenses", style: .destructive)])
        ]
        return AppView(id: Self.budgetID, title: "Budget", pebble: .ochre, updatedAt: changed, blocks: blocks)
    }

    /// Spending in each week of the month, as dollars.
    private func weeks() -> [Block.Point] {
        let starts = [(1, "Nov 1"), (8, "Nov 8"), (15, "Nov 15"), (22, "Nov 22")]
        return starts.enumerated().map { i, start in
            let end = i + 1 < starts.count ? starts[i + 1].0 : 32
            let cents = monthly.filter {
                let day = Int($0.date.suffix(2)) ?? 0
                return day >= start.0 && day < end
            }.reduce(0) { $0 + $1.cents }
            return Block.Point(label: start.1, value: Double(cents) / 100)
        }
    }

    // MARK: Coffee spending (offered)

    private func coffeeView() -> AppView {
        let total = coffee.reduce(0) { $0 + $1.cents }
        let kept = offer() == .kept
        let blocks: [Block] = [
            .heading("Coffee"),
            .stats([.init(label: "This month", value: Self.dollars(total, whole: true), detail: "\(coffee.count) cups", tone: nil),
                    .init(label: "Per cup", value: Self.dollars(coffee.isEmpty ? 0 : total / coffee.count), detail: nil, tone: nil)]),
            .chart(kind: .line, points: (1...4).map { week in
                Block.Point(label: "Wk \(week)", value: Double(coffee.filter { $0.week == week }.reduce(0) { $0 + $1.cents }) / 100)
            }, unit: "$"),
            .buttons([.init(actionId: "log_coffee", label: "Add a Coffee", style: .plain)])
        ]
        return AppView(id: Self.coffeeID, title: "Coffee spending", pebble: .clay, updatedAt: plantsChanged.addingTimeInterval(-3_600),
                       blocks: blocks, status: kept ? .ready : .suggested, why: kept ? nil : "You buy coffee most mornings",
                       proposalId: kept ? nil : coffeeProposalID)
    }

    // MARK: Plants

    private func plantsView() -> AppView {
        let due = plants.filter { $0.daysSince >= $0.every }
        var blocks: [Block] = [
            .heading("Watering"),
            .stats([.init(label: "Need water", value: "\(due.count)", detail: due.isEmpty ? "All watered" : "today", tone: due.isEmpty ? .good : .warn)]),
            .text("Tap a plant after you water it.", style: .caption)
        ]
        blocks.append(.list(plants.map { p in
            let next = p.every - p.daysSince
            return Block.Row(title: p.name, detail: "Every \(p.every) days",
                             value: next <= 0 ? "Today" : (next == 1 ? "Tomorrow" : "In \(next) days"),
                             tone: next <= 0 ? .warn : .good, actionId: "water_\(p.id)")
        }, empty: nil))
        return AppView(id: Self.plantsID, title: "Plants", pebble: .sage, updatedAt: plantsChanged, blocks: blocks)
    }

    // MARK: Money text

    /// "$918.70", or "$919" with `whole`. Always US dollars, with a thousands separator.
    static func dollars(_ cents: Int, whole: Bool = false) -> String {
        let formatter = NumberFormatter()
        formatter.numberStyle = .currency
        formatter.currencyCode = "USD"
        formatter.locale = Locale(identifier: "en_US")
        formatter.minimumFractionDigits = whole ? 0 : 2
        formatter.maximumFractionDigits = whole ? 0 : 2
        return formatter.string(from: NSNumber(value: Double(cents) / 100)) ?? "$\(cents / 100)"
    }

    /// A decimal string as whole cents: "12", "12.5" and "12.50" only. Nil for anything else.
    static func cents(_ text: String) -> Int? {
        let parts = text.trimmingCharacters(in: .whitespaces).split(separator: ".", omittingEmptySubsequences: false)
        func digits(_ text: Substring) -> Bool { !text.isEmpty && text.allSatisfy { ("0"..."9").contains($0) } }
        guard (1...2).contains(parts.count), digits(parts[0]), let whole = Int(parts[0]) else { return nil }
        var fraction = 0
        if parts.count == 2 {
            guard parts[1].count <= 2, digits(parts[1]), let f = Int(parts[1]) else { return nil }
            fraction = parts[1].count == 1 ? f * 10 : f
        }
        return whole * 100 + fraction
    }
}
