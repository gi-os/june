import Foundation

/// Sample state for the v0.3 areas, kept in memory so changes show until the app restarts.
final class MockState: @unchecked Sendable {
    static let shared = MockState()
    private let lock = NSLock()

    private func locked<T>(_ body: () throws -> T) rethrows -> T { lock.lock(); defer { lock.unlock() }; return try body() }

    private var cards: [Card] = MockState.seedCards()
    private var proposals: [Proposal] = MockState.seedProposals()
    private var drafts: [String: Draft] = MockState.seedDrafts()
    private var privacy = Privacy(cloud: .ask, neverSend: ["messages", "health", "money", "location"],
                                remembered: [RememberedConsent(id: "cns_sample", agent: "claude", shares: ["1 photo"],
                                                               at: Date.now.addingTimeInterval(-3 * 86_400))],
                                spaces: [.init(id: "work", label: "Work", cloud: .never, keepActionItems: false,
                                               sources: [MockJuneAPI.sampleWorkSource.id])])
    private var proposalEvents: [Proposal] = []
    /// Card changes waiting to go out on the Today stream (a connector's card settling or going away).
    private var cardEvents: [TodayEvent] = []
    private var setup = MockState.seedSetup()
    private var connectors = MockState.seedConnectors()
    /// Sign-ins that come back to the app link (contract 0.11), by the `state` the server made for each, with whether it was used.
    private var signIns: [String: (source: String, used: Bool)] = [:]
    private var signInCount = 0
    private var questions = MockState.seedQuestions()
    private var profile = MockState.seedProfile()
    private var styleItems: [StyleItem] = [
        .init(id: "style_general", text: "Lead with the point and keep the rest short.", scope: .general, status: .learned),
        .init(id: "style_place", text: "Give updates as a short list, with next steps last.", scope: .place,
              label: "Workshop", status: .learned),
        .init(id: "style_person", text: "Use a warm greeting and a simple sign-off.", scope: .person,
              label: "Avery", status: .learned)
    ]
    private var styleCheck: StyleCheck? = .init(id: "style_check_sample", choices: [
        .init(id: "short", text: "Sounds good. See you at two."),
        .init(id: "warm", text: "Thanks for setting it up! Looking forward to seeing you at two.")
    ])
    private var consents: [String: Bool] = [:]
    private var orderStep = 1
    private var fromChat: Set<String> = []
    private var said: [Message] = []

    // MARK: Cards

    func allCards() -> [Card] { locked { cards } }

    func updateCard(_ id: String, _ change: (inout Card) -> Void) -> Card? {
        locked {
            guard let i = cards.firstIndex(where: { $0.id == id }) else { return nil }
            change(&cards[i])
            return cards[i]
        }
    }

    /// Once a suggested connector is connected, its Today card says so and drops its buttons.
    func settleConnectCard(for connector: Source) {
        let card = updateCard("card_connect_\(connector.id)") { card in
            card.title = "\(connector.name) is connected"
            card.body = nil
            card.actions = []
        }
        if let card { locked { cardEvents.append(.card(card)) } }
    }

    /// Disconnecting takes the card that said it was connected off Today, and the stream says so. No new suggestion comes back.
    func dropConnectCard(for connectorID: String) {
        let id = "card_connect_\(connectorID)"
        locked {
            guard cards.contains(where: { $0.id == id }) else { return }
            cards.removeAll { $0.id == id }
            cardEvents.append(.remove(id))
        }
    }

    /// "Not now" on a connector's card: it is not suggested again, in Today or in Sources. It stays under More to connect.
    func dismissConnectSuggestion(cardID: String) {
        let prefix = "card_connect_"
        guard cardID.hasPrefix(prefix) else { return }
        _ = updateSource(String(cardID.dropFirst(prefix.count))) { $0.suggested = nil }
    }

    /// Keep and Not now, the two choices on every stream card.
    static let streamChoices = [Action(id: StreamAction.keep, label: "Keep", kind: .server, target: ""),
                                Action(id: StreamAction.notNow, label: "Not now", kind: .server, target: "")]

    /// Adds a card made after the seeds (tests).
    func adoptCard(_ card: Card) { locked { if !cards.contains(where: { $0.id == card.id }) { cards.append(card) } } }

    /// Takes a card off Today, as the server does when one is done (a reminder ticked off) or Not now is chosen (June doesn't
    /// bring up the same thing for 90 days).
    func removeCard(_ id: String) { locked { cards.removeAll { $0.id == id } } }

    /// Moves the sample order one step; nil once it is ready.
    func advanceOrder() -> Card? {
        locked {
            guard let i = cards.firstIndex(where: { $0.id == "card_order" }),
                  case .order(var order) = cards[i].view, order.step < order.steps.count - 1 else { return nil }
            orderStep += 1
            order.step = orderStep
            order.eta = order.step == order.steps.count - 1 ? "Ready now" : order.eta
            cards[i].view = .order(order)
            cards[i].title = order.step == order.steps.count - 1 ? "Your latte is ready" : "Your latte is being made"
            return cards[i]
        }
    }

    // MARK: Proposals and drafts

    func allProposals() -> [Proposal] { locked { proposals } }
    func proposal(_ id: String) -> Proposal? { locked { proposals.first { $0.id == id } } }
    /// Adds a proposal made after the seeds, such as one a sample app's action returns.
    func adopt(_ proposal: Proposal) { locked { if !proposals.contains(where: { $0.id == proposal.id }) { proposals.append(proposal) } } }

    func updateProposal(_ id: String, _ change: (inout Proposal) -> Void) -> Proposal? {
        locked {
            guard let i = proposals.firstIndex(where: { $0.id == id }) else { return nil }
            change(&proposals[i])
            return proposals[i]
        }
    }

    // MARK: What June says by herself

    /// A card raised in a chat reply. Once it's answered, June says how it went in chat, as the server does.
    func raisedInChat(_ id: String) { locked { _ = fromChat.insert(id) } }
    func wasRaisedInChat(_ id: String) -> Bool { locked { fromChat.contains(id) } }

    /// A message June sends by herself (a `msg_say_` id): it answers nothing, so the app brings it in on its own.
    func say(_ text: String) {
        locked {
            said.append(Message(id: "msg_say_\(UUID().uuidString.prefix(8))", role: .june, text: text, createdAt: .now,
                                memory: [], tools: [], skills: [], model: "local-model"))
        }
    }

    func saidByHerself() -> [Message] { locked { said } }

    /// Outcomes waiting to go out on the Today stream.
    func queue(event proposal: Proposal) { locked { proposalEvents.append(proposal) } }
    func drainProposalEvents() -> [Proposal] { locked { let out = proposalEvents; proposalEvents = []; return out } }
    func drainCardEvents() -> [TodayEvent] { locked { let out = cardEvents; cardEvents = []; return out } }

    func draft(_ id: String) -> Draft? { locked { drafts[id] } }

    func updateDraft(_ id: String, _ change: (inout Draft) -> Void) -> Draft? {
        locked {
            guard var d = drafts[id] else { return nil }
            change(&d)
            d.updatedAt = .now
            drafts[id] = d
            return d
        }
    }

    // MARK: Privacy and consent

    func currentPrivacy() -> Privacy { locked { privacy } }
    func setPrivacy(_ change: (inout Privacy) -> Void) -> Privacy { locked { change(&privacy); return privacy } }
    func answer(consent id: String, allow: Bool) { locked { consents[id] = allow } }
    func forget(consent id: String) -> Bool {
        locked {
            let before = privacy.remembered.count
            privacy.remembered.removeAll { $0.id == id }
            return privacy.remembered.count < before
        }
    }
    func consentAnswer(_ id: String) -> Bool? { locked { consents[id] } }
    func clearConsent(_ id: String) { locked { consents[id] = nil } }

    // MARK: Setup

    /// The sources the server reports: connectors June suggests come first, then the others, then the connectors in use.
    func currentSetup() -> Setup {
        locked {
            var value = setup
            let shown = connectors.filter { $0.status != .off || $0.suggested == true }
            value.sources = shown.filter(\.isSuggestion) + setup.sources + shown.filter { !$0.isSuggestion }
            return value
        }
    }
    func allConnectors() -> [Source] { locked { connectors } }
    /// Back to the seeds (tests).
    func resetConnectors() { locked { connectors = MockState.seedConnectors(); cardEvents = []; signIns = [:]; signInCount = 0 } }

    /// Starts a sign-in as the server does: it makes the `state` that the callback has to carry.
    func startSignIn(for sourceID: String) -> String {
        locked {
            signInCount += 1
            let state = "st_\(sourceID)_\(signInCount)"
            signIns[state] = (sourceID, false)
            return state
        }
    }

    enum SignInOutcome: Equatable { case unknown, used, taken(source: String) }

    /// A callback with this `state`: the source it finishes, or why it does not. A state works once.
    func finishSignIn(state: String) -> SignInOutcome {
        locked {
            guard let entry = signIns[state] else { return .unknown }
            if entry.used { return .used }
            signIns[state] = (entry.source, true)
            return .taken(source: entry.source)
        }
    }

    func signInWasUsed(_ state: String) -> Bool { locked { signIns[state]?.used == true } }
    /// Puts the connector's own Today card back as seeded (tests start from it).
    func resetCards() { locked { cards = MockState.seedCards(); cardEvents = [] } }
    func currentQuestions() -> [Question] { locked { questions } }
    func removeQuestion(_ id: String) { locked { questions.removeAll { $0.id == id } } }
    func currentProfile() -> [ProfileItem] { locked { profile } }
    func currentStyleItems() -> [StyleItem] { locked { styleItems } }
    func currentStyleCheck() -> StyleCheck? { locked { styleCheck } }

    func updateStyleItem(_ id: String, _ decision: StyleDecision) throws -> StyleItem? {
        try locked {
            guard let i = styleItems.firstIndex(where: { $0.id == id }) else { return nil }
            switch decision.decision {
            case .fix:
                let text = decision.text?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                guard !text.isEmpty, text.unicodeScalars.count <= StyleDecision.maxTextLength else {
                    throw JuneAPIError.server(status: 422, code: "invalid_request", message: "Write a replacement up to 240 characters.")
                }
                styleItems[i].text = text
                styleItems[i].status = .fixed
            case .hide:
                styleItems[i].status = .hidden
            }
            return styleItems[i]
        }
    }

    func answerStyleCheck(_ id: String, _ choiceID: String) -> Bool {
        locked {
            guard let styleCheck, styleCheck.id == id, styleCheck.choices.contains(where: { $0.id == choiceID }) else {
                return false
            }
            self.styleCheck = nil
            return true
        }
    }

    func updateSource(_ id: String, _ change: (inout Source) -> Void) -> Source? {
        locked {
            if let i = connectors.firstIndex(where: { $0.id == id }) {
                change(&connectors[i])
                return connectors[i]
            }
            guard let i = setup.sources.firstIndex(where: { $0.id == id }) else { return nil }
            change(&setup.sources[i])
            return setup.sources[i]
        }
    }

    func updateProfile(_ id: String, _ change: (inout ProfileItem) -> Void) -> ProfileItem? {
        locked {
            guard let i = profile.firstIndex(where: { $0.id == id }) else { return nil }
            change(&profile[i])
            return profile[i]
        }
    }

    // MARK: Seeds

    private static func at(_ hour: Int, _ minute: Int = 0) -> Date { MockJuneAPI.at(MockJuneAPI.todayKey, hour, minute) }

    private static func seedSetup() -> Setup {
        Setup(stage: .reading,
              sources: [
                Source(id: "mail", name: "Mail", where: .server, status: .on, detail: "Reading 2023", items: 18400),
                Source(id: "calendar", name: "Calendar", where: .phone, status: .on, detail: "Up to date", items: 1240),
                Source(id: "contacts", name: "Contacts", where: .phone, status: .connecting, detail: nil, items: nil),
                Source(id: "photos", name: "Photos", where: .phone, status: .on, detail: "Reading 2024", items: 6200),
                Source(id: "health", name: "Health", where: .phone, status: .off, detail: nil, items: nil),
                Source(id: "messages", name: "Messages", where: .mac, status: .error, detail: "Needs Full Disk Access", items: nil),
                Source(id: "notes", name: "Notes", where: .mac, status: .off, detail: nil, items: nil),
                MockJuneAPI.sampleWorkSource
              ],
              phases: [
                .init(id: "recent", label: "Last 90 days", status: .done),
                .init(id: "history", label: "Older history", status: .running),
                .init(id: "ongoing", label: "New things as they come", status: .waiting)
              ],
              progress: .init(itemsRead: 1840, itemsTotal: 52000, pagesMade: 212, etaMinutes: 95))
    }

    private static func seedQuestions() -> [Question] {
        [Question(id: "q_1", text: "Who do you email most?", choices: nil),
         Question(id: "q_2", text: "When does your day usually start?", choices: ["Before 6", "6 to 8", "8 to 10", "Later"]),
         Question(id: "q_3", text: "Which project matters most right now?", choices: ["Home lab", "Work", "Travel", "Something else"])]
    }

    private static func seedProfile() -> [ProfileItem] {
        func src(_ kind: SourceRef.Kind, _ title: String) -> SourceRef {
            SourceRef(kind: kind, id: "src_profile_\(title)", title: title, at: nil)
        }
        return [
            ProfileItem(id: "pi_1", text: "You run on weekday mornings", kind: .routine, source: src(.calendar, "Calendar"), status: .new),
            ProfileItem(id: "pi_2", text: "Sam is your closest collaborator", kind: .person, source: src(.mail, "Mail"), status: .new),
            ProfileItem(id: "pi_3", text: "You are setting up a home lab", kind: .project, source: src(.chat, "Chats"), status: .confirmed),
            ProfileItem(id: "pi_4", text: "You like short answers", kind: .preference, source: nil, status: .new),
            ProfileItem(id: "pi_5", text: "You go to the same cafe on Saturdays", kind: .place, source: src(.photo, "Photos"), status: .new),
            ProfileItem(id: "pi_6", text: "You pay invoices on Fridays", kind: .routine, source: src(.mail, "Mail"), status: .new)
        ]
    }

    private static func seedDrafts() -> [String: Draft] {
        let body = "Hi, thanks for the invoice. I'll pay it by Friday. Could you confirm the account number is unchanged? Best, Sam"
        return ["draft_1": Draft(id: "draft_1", kind: .email, to: MockJuneAPI.billingRecipients, subject: "Re: Invoice 1042",
                                 text: body, updatedAt: at(7, 45),
                                 styleNote: MockJuneAPI.billingStyleNote)]
    }

    private static func seedProposals() -> [Proposal] {
        [Proposal(id: "prop_latte", kind: .order, title: "Order a latte", summary: "From Corner Cafe, ready at 8:10",
                  details: [.init(id: "item", label: "Item", value: "Latte, medium", editable: true),
                            .init(id: "pickup", label: "Pickup", value: "8:10", editable: true),
                            .init(id: "shop", label: "Shop", value: "Corner Cafe")],
                  revision: 1,
                  cost: Money(amount: "6.75", currency: "USD"), paysFrom: "Card ending 4242", canUndo: false,
                  // Relative to now, so the sample never shows as already expired.
                  expiresAt: Date.now.addingTimeInterval(45 * 60)),
         Proposal(id: "prop_table", kind: .booking, title: "Book a table for two", summary: "Fig & Olive, Friday at 7:30 pm",
                  details: [.init(id: "people", label: "People", value: "2", editable: true),
                            .init(id: "time", label: "Time", value: "Fri 7:30 pm", editable: true)],
                  revision: 1,
                  canUndo: true, expiresAt: Date.now.addingTimeInterval(8 * 3600)),
         Proposal(id: "prop_email", kind: .email, title: "Send the invoice reply", summary: "To billing@example.com",
                  details: [.init(id: "to", label: "To", value: "billing@example.com"),
                            .init(id: "subject", label: "Subject", value: "Re: Invoice 1042")],
                  revision: 1,
                  canUndo: false)].map { MockSigning.withIntent($0) } + MockSigning.extraProposals
    }

    private static func seedCards() -> [Card] {
        let created = at(7, 45)
        func src(_ kind: SourceRef.Kind, _ title: String) -> SourceRef {
            SourceRef(kind: kind, id: "src_card_\(title)", title: title, at: nil)
        }
        let existing: [Card] = [
            Card(id: "card_1", kind: .homeLab, tag: "Home lab", pebble: .sage,
                 title: "The Mac mini dropped off Wi-Fi six times overnight.", body: nil,
                 actions: [Action(id: "act_1", label: "Show me", kind: .open, target: "pg_mac_mini")],
                 sources: [], createdAt: created),
            Card(id: "card_2", kind: .promise, tag: "Promise", pebble: .clay,
                 title: "You said you'd reply to the invoice email by Friday.",
                 body: "Hi, thanks for the invoice. I'll pay it by Friday. Could you confirm the account number is unchanged? Best, Sam",
                 actions: [Action(id: "act_2", label: "Draft reply", kind: .draft, target: "draft_1")],
                 sources: [], createdAt: created,
                 image: MockJuneAPI.sampleRef("img_sample_bridge", alt: "Postcard of a footbridge")),
            Card(id: "card_3", kind: .overnight, tag: "Overnight", pebble: .lilac,
                 title: "Training finished. Your test score went from 71 to 76.", body: nil,
                 actions: [Action(id: "act_3", label: "See what changed", kind: .link, target: "june://learned")],
                 sources: [], createdAt: created),
            Card(id: "card_recap", kind: .other, tag: "Recap", pebble: .ochre,
                 title: "Today I filed 12 emails and made a budget app.", body: nil,
                 actions: [Action(id: "act_recap", label: "See what I did", kind: .link, target: "june://activity")],
                 sources: [], createdAt: created)
        ]
        let series = moneySeries()
        let recent = moneyTransactions()
        let live: [Card] = [
            Card(id: "card_media", kind: .other, tag: "Now playing", pebble: .lilac, title: "Morning Light", body: nil,
                 actions: [Action(id: "act_media_toggle", label: "Pause", kind: .server, target: ""),
                           Action(id: "act_media_next", label: "Next", kind: .server, target: "")],
                 sources: [], createdAt: created,
                 view: .media(.init(title: "Morning Light", artist: "The Quiet Hours",
                                    image: MockJuneAPI.sampleRef("img_sample_sunrise", alt: "Morning light on the shelf"),
                                    playing: true, positionS: 42, positionAt: .now, lengthS: 210))),
            Card(id: "card_order", kind: .other, tag: "Order", pebble: .ochre, title: "Your latte is being made", body: nil,
                 actions: [], sources: [], createdAt: created,
                 view: .order(.init(merchant: "Corner Cafe", items: ["Latte, medium"],
                                    steps: ["Ordered", "Making", "Ready"], step: 1, eta: "Ready at 8:10"))),
            Card(id: "card_ticket", kind: .travel, tag: "Ticket", pebble: .mist, title: "Your train leaves at 6:12 pm", body: nil,
                 actions: [], sources: [src(.mail, "Mail")], createdAt: created,
                 view: .ticket(.init(event: "Harbor Express", when: "Today, 6:12 pm", location: "Central Station, platform 4",
                                     seat: "Car 3, seat 14A", code: "JUNE-SAMPLE-TICKET-0001", codeKind: .qr))),
            Card(id: "card_money", kind: .money, tag: "Money", pebble: .sage, title: "Checking is steady this month", body: nil,
                 actions: [Action(id: "act_money", label: "See money", kind: .link, target: "june://today")],
                 sources: [], createdAt: created,
                 view: .money(.init(account: "Checking", balance: Money(amount: "2840.12", currency: "USD"),
                                    series: series, recent: Array(recent.prefix(3))))),
            Card(id: "card_docs", kind: .other, tag: "For your 10:00", pebble: .clay, title: "Three files for the planning meeting", body: nil,
                 actions: [], sources: [src(.meeting, "Home lab planning")], createdAt: created,
                 view: .docs(.init(files: [
                    .init(title: "Home lab plan", kind: .doc, source: src(.file, "Home lab plan")),
                    .init(title: "Budget", kind: .sheet, source: src(.file, "Budget")),
                    .init(title: "Rack photos", kind: .pdf, source: src(.file, "Rack photos"))]))),
            Card(id: "card_place", kind: .other, tag: "Dinner", pebble: .ochre, title: "Fig & Olive has a table for two on Friday", body: nil,
                 actions: [Action(id: "act_place_book", label: "Review booking", kind: .approve, target: "prop_table")],
                 sources: [], createdAt: created,
                 view: .place(.init(name: "Fig & Olive", address: "12 Market Street", rating: 4.6, price: "$$", image: nil,
                                    url: "https://example.com/fig-and-olive")),
                 proposalId: "prop_table"),
            Card(id: "card_photos", kind: .other, tag: "Photos", pebble: .lilac, title: "Two photos look like duplicates", body: nil,
                 actions: [Action(id: "act_photos_drop", label: "Drop it", kind: .server, target: ""),
                           Action(id: "act_photos_ok", label: "Sounds good", kind: .server, target: "")],
                 sources: [], createdAt: created,
                 view: .photos(.init(images: [MockJuneAPI.sampleRef("img_sample_lilies", alt: "Water lilies on a pond"),
                                              MockJuneAPI.sampleRef("img_sample_sunset", alt: "Setting sun")])))
        ]
        let work = MockJuneAPI.sampleWorkMeeting
        let meetingSource = SourceRef(kind: .meeting, id: work.id, title: work.title, at: work.startsAt, url: work.service?.url)
        let meetingAction = Action(id: "act_work_meeting", label: "Open meeting", kind: .link, target: "june://meetings/\(work.id)")
        let workCards = [
            // A follow-up June brought up herself, checked against its source: Keep and Not now.
            Card(id: "card_work_owed", kind: .promise, tag: "Promise", pebble: .clay,
                 title: "You owe Robin the quote by Friday.", body: nil,
                 actions: [meetingAction] + MockState.streamChoices, sources: [meetingSource], createdAt: created,
                 stream: StreamInfo(from: .followUp, priority: .normal, checked: true)),
            // One she couldn't check: the app says so and draws only Keep and Not now.
            Card(id: "card_work_decisions", kind: .other, tag: "Decisions", pebble: .sage,
                 title: "Project check-in decisions", body: work.notes?.decisions.joined(separator: "\n"),
                 actions: [meetingAction] + MockState.streamChoices, sources: [meetingSource], createdAt: created,
                 stream: StreamInfo(from: .overnight, priority: .low, checked: false))
        ]
        let checkIn = MockJuneAPI.checkInMessage
        let checkIns = MockJuneAPI.checkInDemo ? [
            Card(id: "card_checkin_morning", kind: .other, tag: "From June", pebble: .mist,
                 title: "The model server is still offline.", body: "Want the SSH steps before tonight?",
                 actions: [Action(id: "act_checkin_reply_\(checkIn.id)", label: "Reply", kind: .link, target: "june://chat")],
                 sources: [], createdAt: checkIn.createdAt)
        ] : []
        return checkIns + workCards + existing + MockReminders.cards(created: created) + [connectCard(created: created)] + live
    }

    static func moneySeries() -> [BalancePoint] {
        let today = MockJuneAPI.todayKey
        return (0..<30).map { i in
            let day = DayKey.shift(today, days: i - 29)
            let wobble = Double((i * 37) % 11) * 18 - 80
            let balance = 2500 + Double(i) * 12 + wobble
            return BalancePoint(date: day, balance: Money(amount: String(format: "%.2f", balance), currency: "USD"))
        }
    }

    static func moneyTransactions() -> [Transaction] {
        let today = MockJuneAPI.todayKey
        func tx(_ id: String, _ name: String, _ amount: String, _ back: Int, _ account: String, _ category: String?) -> Transaction {
            Transaction(id: id, name: name, amount: Money(amount: amount, currency: "USD"),
                        date: DayKey.shift(today, days: -back), accountId: account, category: category)
        }
        return [tx("tx_1", "Corner Cafe", "-6.75", 0, "acct_checking", "Coffee"),
                tx("tx_2", "Groceries", "-54.30", 1, "acct_checking", "Food"),
                tx("tx_3", "Payroll", "2400.00", 3, "acct_checking", "Income"),
                tx("tx_4", "Streaming", "-12.99", 4, "acct_checking", "Subscriptions"),
                tx("tx_5", "Transfer to savings", "-300.00", 6, "acct_checking", nil),
                tx("tx_6", "Hardware store", "-23.40", 8, "acct_checking", "Home")]
    }
}

extension MockJuneAPI {
    private func wait(_ ms: UInt64 = 120) async { try? await Task.sleep(nanoseconds: ms * 1_000_000) }

    private static let notFound = JuneAPIError.server(status: 404, code: "not_found", message: "Not found")

    // MARK: Setup

    func setup() async throws -> Setup { await wait(); return MockState.shared.currentSetup() }

    func styleItems() async throws -> [StyleItem] { await wait(); return MockState.shared.currentStyleItems() }

    func decideStyle(id: String, decision: StyleDecision) async throws -> StyleItem {
        await wait()
        guard let item = try MockState.shared.updateStyleItem(id, decision) else { throw Self.notFound }
        return item
    }

    func styleCheck() async throws -> StyleCheck? { await wait(); return MockState.shared.currentStyleCheck() }

    func answerStyleCheck(id: String, choiceID: String) async throws {
        await wait()
        guard MockState.shared.answerStyleCheck(id, choiceID) else { throw Self.notFound }
    }

    func connectSource(id: String) async throws -> ConnectResponse {
        await wait(300)
        let signsIn = signInPages
        guard let source = MockState.shared.updateSource(id, {
            let waits = $0.where == .mac || ($0.isConnector && signsIn)
            $0.status = waits ? .connecting : .on
            if $0.isConnector, !signsIn { $0.suggested = nil }
        }) else { throw Self.notFound }
        if source.isConnector {
            // A real server answers with the service's own sign-in page. Sample mode is connected at once and needs none.
            if signsIn {
                let state = MockState.shared.startSignIn(for: id)
                return ConnectResponse(next: .openUrl, url: "https://example.com/sign-in/\(id)?state=\(state)")
            }
            MockState.shared.settleConnectCard(for: source)
            return ConnectResponse(next: .done, url: nil)
        }
        if source.kind == "meetings" { return ConnectResponse(next: .done, url: nil) }
        switch source.where {
        case .server: return ConnectResponse(next: .openUrl, url: "https://example.com/sign-in")
        case .phone: return ConnectResponse(next: .onPhone, url: nil)
        case .mac: return ConnectResponse(next: .onMac, url: nil)
        }
    }

    func disconnectSource(id: String, forget: Bool) async throws {
        await wait(200)
        _ = MockState.shared.updateSource(id) { $0.status = .off; $0.detail = nil; $0.items = nil; $0.suggested = nil }
        MockState.shared.dropConnectCard(for: id)
    }

    func ingest(source: IngestSource, items: [IngestItem]) async throws -> IngestResponse {
        await wait(200)
        return IngestResponse(accepted: items.count)
    }

    func setupQuestions() async throws -> [Question] { await wait(); return MockState.shared.currentQuestions() }

    func answerQuestion(id: String, answer: String) async throws {
        await wait(150)
        MockState.shared.removeQuestion(id)
    }

    func profile() async throws -> [ProfileItem] { await wait(); return MockState.shared.currentProfile() }

    func decideProfile(id: String, decision: ProfileDecisionRequest.Decision, text: String?) async throws -> ProfileItem {
        await wait(150)
        let item = MockState.shared.updateProfile(id) { item in
            switch decision {
            case .confirm: item.status = .confirmed
            case .hide: item.status = .hidden
            case .fix:
                item.status = .fixed
                if let text, !text.isEmpty { item.text = text }
            }
        }
        guard let item else { throw Self.notFound }
        return item
    }

    // MARK: Actions

    func proposals(status: Proposal.Status?) async throws -> [Proposal] {
        await wait()
        return MockState.shared.allProposals().filter { status == nil || $0.status == status }
    }

    func proposal(id: String) async throws -> Proposal {
        await wait(60)
        guard let p = MockState.shared.proposal(id) else { throw Self.notFound }
        return p
    }

    func editProposal(id: String, edits: [ProposalEdit]) async throws -> Proposal {
        await wait(150)
        guard let current = MockState.shared.proposal(id) else { throw Self.notFound }
        guard current.status == .waiting else {
            throw JuneAPIError.server(status: 409, code: "conflict", message: "Already decided")
        }
        for edit in edits where current.details.first(where: { $0.id == edit.detailId })?.editable != true {
            throw JuneAPIError.server(status: 422, code: "invalid_request", message: "That can't be changed")
        }
        let updated = MockState.shared.updateProposal(id) { p in
            for edit in edits {
                guard let i = p.details.firstIndex(where: { $0.id == edit.detailId }), p.details[i].value != edit.value else { continue }
                p.details[i].value = edit.value
                p.revision = (p.revision ?? 0) + 1
                // A bigger drink costs more.
                if p.id == "prop_latte", edit.detailId == "item", p.cost != nil {
                    p.cost = Money(amount: edit.value.lowercased().contains("large") ? "7.75" : "6.75", currency: "USD")
                }
            }
            if p.intent != nil { p = MockSigning.withIntent(p) }   // a new revision has a new intent
        }
        guard let updated else { throw Self.notFound }
        return updated
    }

    func decideProposal(id: String, decision: ProposalDecisionRequest.Decision, revision: Int?) async throws -> Proposal {
        await wait(250)
        guard let current = MockState.shared.proposal(id) else { throw Self.notFound }
        guard current.status == .waiting else {
            throw JuneAPIError.server(status: 409, code: "conflict", message: "Already decided")
        }
        // While June is paused nothing ordinary is approved. A policy change (like resuming) still is, and denying always works.
        if decision == .approve, MockGateState.shared.currentGate().paused, !id.hasPrefix("prop_policy_") {
            throw JuneAPIError.server(status: 409, code: "paused", message: "June is paused")
        }
        if let revision, revision != current.revision {
            throw JuneAPIError.server(status: 409, code: "conflict", message: "This changed")
        }
        let updated = MockState.shared.updateProposal(id) { p in
            p.status = decision == .approve ? .approved : .denied
        }
        guard let updated else { throw Self.notFound }
        if decision == .approve { MockJobsState.shared.approved(id) }   // a job change takes effect
        if decision == .approve { MockGateState.shared.approved(id) }   // a policy change takes effect
        let fromChat = MockState.shared.wasRaisedInChat(id)
        if decision == .approve {
            // The answer comes back at once; the outcome arrives later as a `proposal` event on the Today stream.
            Task.detached {
                try? await Task.sleep(nanoseconds: 2_500_000_000)
                if let done = MockState.shared.updateProposal(id, { p in
                    p.status = .done
                    p.result = MockJuneAPI.result(for: p)
                }) {
                    MockState.shared.queue(event: done)
                    // A card from chat: June carries on and says how it went, a moment later.
                    if fromChat {
                        try? await Task.sleep(nanoseconds: 1_500_000_000)
                        MockState.shared.say("Done. \(done.result ?? "It went through").")
                    }
                }
            }
        } else if fromChat {
            Task.detached {
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                MockState.shared.say("OK, I won't.")
            }
        }
        return updated
    }

    private static func result(for p: Proposal) -> String {
        switch p.kind {
        case .order: "Order 1234 placed"
        case .booking: "Table booked"
        case .email, .message: "Sent"
        default: "Done"
        }
    }

    // MARK: Live cards

    func todayStream() -> AsyncThrowingStream<TodayEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                // Like the real stream: every current card first, then changes.
                for card in MockState.shared.allCards() { continuation.yield(.card(card)) }
                continuation.yield(.ready)
                // The order moves one step every few seconds; proposal outcomes go out as they happen.
                // The stream stays open until the screen stops listening.
                var tick = 0
                while !Task.isCancelled {
                    try? await Task.sleep(nanoseconds: 1_000_000_000)
                    if Task.isCancelled { break }
                    tick += 1
                    for proposal in MockState.shared.drainProposalEvents() { continuation.yield(.proposal(proposal)) }
                    for event in MockState.shared.drainCardEvents() { continuation.yield(event) }
                    if tick % 4 == 0, let card = MockState.shared.advanceOrder() { continuation.yield(.card(card)) }
                }
                continuation.finish()
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    func cardAction(cardId: String, actionId: String) async throws -> Card {
        await wait(150)
        // Outside the card's own update: both take the sample state's lock.
        if actionId == "act_connect_notnow" { MockState.shared.dismissConnectSuggestion(cardID: cardId) }
        // Done on a reminder: the card leaves Today and the phone is asked to tick the reminder in the Reminders app.
        if actionId.hasPrefix("act_reminder_done_") {
            guard let card = MockState.shared.allCards().first(where: { $0.id == cardId }) else { throw Self.notFound }
            if let id = card.sources.first(where: { $0.kind == .task })?.id { MockPhoneState.shared.queueDone(externalID: id) }
            MockState.shared.removeCard(cardId)
            return card
        }
        let card = MockState.shared.updateCard(cardId) { card in
            switch actionId {
            case StreamAction.keep:
                // Nothing to accept: the card stays until you remove it, and drops its Keep.
                card.stream?.kept = true
                card.actions.removeAll { $0.id == StreamAction.keep }
            case StreamAction.notNow:
                break   // removed below
            case "act_photos_drop":
                card.title = "Dropped the duplicate"
                card.actions = []
            case "act_photos_ok":
                card.title = "Kept both photos"
                card.actions = []
            case "act_connect_notnow":
                card.title = "Okay, I won't suggest it again"
                card.body = nil
                card.actions = []
            case "act_media_toggle":
                if case .media(var m) = card.view {
                    m.playing.toggle()
                    card.view = .media(m)
                    card.actions = card.actions.map { $0.id == actionId
                        ? Action(id: $0.id, label: m.playing ? "Pause" : "Play", kind: .server, target: "") : $0 }
                }
            case "act_media_next":
                if case .media(var m) = card.view {
                    m.title = "Slow Tide"; m.artist = "Harbor Lights"; m.positionS = 0; m.lengthS = 188
                    card.view = .media(m)
                    card.title = m.title
                }
            default: break
            }
        }
        guard let card else { throw Self.notFound }
        if actionId == StreamAction.notNow { MockState.shared.removeCard(cardId) }
        return card
    }

    // MARK: Drafts

    static let billingRecipients = ["billing@example.com"]
    static let billingStyleNote = "A short reply that leads with the answer."

    func draft(id: String) async throws -> Draft {
        await wait(60)
        guard let d = draftState.draft(id) else { throw Self.notFound }
        return d
    }

    func patchDraft(id: String, patch: DraftPatch) async throws -> Draft {
        await wait(100)
        let d = draftState.updateDraft(id) { d in
            if let text = patch.text { d.text = text }
            if let subject = patch.subject { d.subject = subject }
            if let to = patch.to {
                d.to = to
                d.styleNote = to == Self.billingRecipients ? Self.billingStyleNote : nil
            }
        }
        guard let d else { throw Self.notFound }
        return d
    }

    func sendDraft(id: String) async throws -> Proposal {
        await wait(200)
        guard draftState.draft(id) != nil else { throw Self.notFound }
        guard let p = MockState.shared.proposal("prop_email") else { throw Self.notFound }
        return p
    }

    // MARK: Privacy

    func privacy() async throws -> Privacy { await wait(60); return MockState.shared.currentPrivacy() }

    func patchPrivacy(_ patch: PrivacyPatch) async throws -> Privacy {
        await wait(100)
        let spaceIDs = Set(MockState.shared.currentPrivacy().spaces?.map(\.id) ?? [])
        guard (patch.spaces ?? []).allSatisfy({ spaceIDs.contains($0.id) }) else {
            throw JuneAPIError.server(status: 422, code: "validation", message: "Unknown privacy space")
        }
        return MockState.shared.setPrivacy { p in
            if let cloud = patch.cloud { p.cloud = cloud }
            if let never = patch.neverSend { p.neverSend = never }
            for change in patch.spaces ?? [] {
                guard let index = p.spaces?.firstIndex(where: { $0.id == change.id }) else { continue }
                if let cloud = change.cloud { p.spaces?[index].cloud = cloud }
                if let keep = change.keepActionItems { p.spaces?[index].keepActionItems = keep }
            }
        }
    }

    func answerConsent(id: String, allow: Bool, remember: Bool) async throws {
        MockState.shared.answer(consent: id, allow: allow)
        if remember, allow {
            _ = MockState.shared.setPrivacy { $0.remembered.append(RememberedConsent(id: "cns_\(id)", agent: "claude", shares: ["Your message"], at: .now)) }
        }
    }

    func deleteConsent(id: String) async throws {
        await wait(100)
        guard MockState.shared.forget(consent: id) else { throw Self.notFound }
    }

    // MARK: Meetings

    fileprivate static let sampleWorkSource = Source(id: "svc_notes", name: "Notes", where: .server, status: .on,
                                                      kind: "meetings", space: "work")

    fileprivate static var sampleWorkMeeting: Meeting {
        let previous = SourceRef(kind: .meeting, id: "mtg_previous_checkin", title: "Previous project check-in",
                                 at: nil, url: "https://example.com/meetings/previous-checkin")
        return Meeting(
            id: "mtg_work_checkin", title: "Project check-in", startsAt: at(todayKey, 8), endsAt: at(todayKey, 8, 30),
            people: [.init(name: "Robin", pageId: nil)],
            prep: .init(summary: "Last time, you and Robin agreed to get a quote before setting a date.",
                        docs: [.init(title: previous.title, source: previous)], openItems: ["Confirm the budget."]),
            notes: .init(summary: "You and Robin reviewed the schedule.", decisions: ["Start with a small pilot."],
                         actionItems: [], owed: [.init(text: "Send the quote", due: fridayKey, to: "Robin")]),
            space: sampleWorkSource.space,
            service: .init(sourceId: sampleWorkSource.id, name: sampleWorkSource.name,
                           url: "https://example.com/meetings/project-checkin"))
    }

    private static var fridayKey: String {
        let weekday = DayKey.calendar.component(.weekday, from: DayKey.date(todayKey) ?? .now)
        return DayKey.shift(todayKey, days: (6 - weekday + 7) % 7)
    }

    private static func sampleMeetings() -> [Meeting] {
        let key = todayKey
        func src(_ title: String) -> SourceRef { SourceRef(kind: .file, id: "src_meeting_\(title)", title: title, at: nil) }
        let planning = Meeting(
            id: "mtg_planning", title: "Home lab planning", startsAt: at(key, 10), endsAt: at(key, 10, 30),
            location: "Video call", people: [.init(name: "Sam", pageId: nil), .init(name: "Alex", pageId: nil)],
            prep: .init(summary: "You want to move the model to the model server and keep the Mac mini as a backup.",
                        docs: [.init(title: "Home lab plan", source: src("Home lab plan")),
                               .init(title: "Budget", source: src("Budget"))],
                        openItems: ["Ethernet for the Mac mini", "Where the model server sits"]),
            notes: nil, recording: .none)
        let checkin = Meeting(
            id: "mtg_checkin", title: "Weekly check-in", startsAt: at(key, 8, 30), endsAt: at(key, 9),
            location: "Kitchen table", people: [.init(name: "Sam", pageId: nil)], prep: nil,
            notes: .init(summary: "Short check-in. The invoice goes out on Friday and the trip is booked.",
                         decisions: ["Pay the invoice on Friday", "Book the train for the 6:12 pm"],
                         actionItems: ["Send the invoice reply", "Check the train seats"]),
            recording: .done)
        return [sampleWorkMeeting, checkin, planning]
    }

    func meetings(date: String?) async throws -> [Meeting] {
        await wait()
        guard date == nil || date == Self.todayKey else { return [] }
        return Self.sampleMeetings().map { item in
            var meeting = item
            if meeting.service != nil { meeting.notes = nil }
            return meeting
        }
    }

    func meeting(id: String) async throws -> Meeting {
        await wait(80)
        guard let m = Self.sampleMeetings().first(where: { $0.id == id }) else { throw Self.notFound }
        return m
    }

    func uploadRecording(meetingId: String, fileURL: URL) async throws { await wait(500) }

    // MARK: Money

    func money() async throws -> MoneyResponse {
        await wait()
        return MoneyResponse(
            accounts: [Account(id: "acct_checking", name: "Checking", kind: .checking,
                               balance: Money(amount: "2840.12", currency: "USD"), asOf: Self.todayKey),
                       Account(id: "acct_savings", name: "Savings", kind: .savings,
                               balance: Money(amount: "9120.00", currency: "USD"), asOf: Self.todayKey)],
            series: MockState.moneySeries(), recent: MockState.moneyTransactions())
    }
}
