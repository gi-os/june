import Foundation

// Types new in docs/api.md v0.3. Every new enum is a `LenientEnum`, so a value from a newer
// server falls back instead of failing the whole response.

// MARK: Money

/// An amount as a decimal string (never a float) and its currency code.
struct Money: Codable, Hashable, Sendable {
    var amount: String
    var currency: String

    init(amount: String, currency: String = "USD") {
        self.amount = amount
        self.currency = currency
    }

    private enum CodingKeys: String, CodingKey { case amount, currency }

    /// Reads `{amount, currency}`. An older server sent a plain string for a balance, and a number is
    /// accepted too; both mean US dollars.
    init(from decoder: Decoder) throws {
        if let c = try? decoder.container(keyedBy: CodingKeys.self) {
            if let text = try? c.decode(String.self, forKey: .amount) {
                amount = text
            } else if let number = try? c.decode(Double.self, forKey: .amount) {
                amount = String(number)
            } else {
                throw DecodingError.dataCorruptedError(forKey: .amount, in: c, debugDescription: "No amount")
            }
            currency = (try? c.decodeIfPresent(String.self, forKey: .currency)) ?? "USD"
            return
        }
        let single = try decoder.singleValueContainer()
        if let text = try? single.decode(String.self) { amount = text }
        else { amount = String(try single.decode(Double.self)) }
        currency = "USD"
    }

    var decimal: Decimal? { Decimal(string: amount, locale: Locale(identifier: "en_US_POSIX")) }

    /// "$6.75", in the phone's own format ("6,75 $" in some regions). Falls back to the raw text when the amount isn't a number.
    var formatted: String { text(in: .autoupdatingCurrent) }

    func text(in locale: Locale) -> String {
        guard let value = decimal else { return "\(amount) \(currency)" }
        return value.formatted(.currency(code: currency).locale(locale))
    }
}

/// One point on a balance chart.
struct BalancePoint: Codable, Hashable, Identifiable, Sendable {
    var date: String
    /// A `Money` in the current contract; `Money` also reads the old plain string.
    var balance: Money
    var id: String { date }
    var value: Decimal? { balance.decimal }
}

struct Transaction: Codable, Hashable, Identifiable, Sendable {
    var id: String
    var name: String
    var amount: Money
    var date: String
    var accountId: String
    var category: String?
}

struct Account: Codable, Hashable, Identifiable, Sendable {
    enum Kind: String, LenientEnum, Sendable {
        case checking, savings, card, other
        static var fallback: Kind { .other }
    }
    var id: String
    var name: String
    var kind: Kind
    var balance: Money
    var asOf: String
}

struct MoneyResponse: Codable, Hashable, Sendable {
    var accounts: [Account]
    var series: [BalancePoint]
    var recent: [Transaction]

    init(accounts: [Account], series: [BalancePoint], recent: [Transaction]) {
        self.accounts = accounts; self.series = series; self.recent = recent
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        accounts = try c.decodeIfPresent([Account].self, forKey: .accounts) ?? []
        series = try c.decodeIfPresent([BalancePoint].self, forKey: .series) ?? []
        recent = try c.decodeIfPresent([Transaction].self, forKey: .recent) ?? []
    }
}

// MARK: Setup

struct StyleCheck: Codable, Hashable, Identifiable, Sendable {
    struct Choice: Codable, Hashable, Identifiable, Sendable {
        var id: String
        var text: String
    }
    var id: String
    var choices: [Choice]
}

struct Setup: Codable, Hashable, Sendable {
    enum Stage: String, LenientEnum, Sendable {
        case connect, reading, review, done
        static var fallback: Stage { .done }
    }
    struct Phase: Codable, Hashable, Identifiable, Sendable {
        enum Status: String, LenientEnum, Sendable {
            case waiting, running, done
            static var fallback: Status { .waiting }
        }
        var id: String          // recent | history | ongoing | forgetting
        var label: String
        var status: Status
    }
    struct Progress: Codable, Hashable, Sendable {
        var itemsRead: Int
        var itemsTotal: Int?
        var pagesMade: Int
        var etaMinutes: Int?
    }
    var stage: Stage
    var sources: [Source]
    var phases: [Phase]
    var progress: Progress?

    init(stage: Stage, sources: [Source], phases: [Phase], progress: Progress?) {
        self.stage = stage; self.sources = sources; self.phases = phases; self.progress = progress
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        stage = try c.decode(Stage.self, forKey: .stage)
        sources = try c.decodeIfPresent([Source].self, forKey: .sources) ?? []
        phases = try c.decodeIfPresent([Phase].self, forKey: .phases) ?? []
        progress = try c.decodeIfPresent(Progress.self, forKey: .progress)
    }
}

struct Source: Codable, Hashable, Identifiable, Sendable {
    enum Host: String, LenientEnum, Sendable {
        case server, phone, mac
        static var fallback: Host { .server }
    }
    enum Status: String, LenientEnum, Sendable {
        case off, connecting, on, error
        static var fallback: Status { .off }
    }
    var id: String          // mail, calendar, photos …
    var name: String
    var `where`: Host
    var status: Status
    var detail: String?
    var items: Int?
    var kind: String?
    var space: String?
    /// Connectors only (contract 0.9): June thinks you could use it. `why` says why, `does` what June does with it.
    var suggested: Bool?
    var why: String?
    var does: String?

    init(id: String, name: String, where host: Host, status: Status, detail: String? = nil, items: Int? = nil,
         kind: String? = nil, space: String? = nil, suggested: Bool? = nil, why: String? = nil, does: String? = nil) {
        self.id = id; self.name = name; self.where = host; self.status = status
        self.detail = detail; self.items = items; self.kind = kind; self.space = space
        self.suggested = suggested; self.why = why; self.does = does
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        name = try c.decode(String.self, forKey: .name)
        self.where = try c.decode(Host.self, forKey: .where)
        status = try c.decode(Status.self, forKey: .status)
        detail = try c.decodeIfPresent(String.self, forKey: .detail)
        items = try c.decodeIfPresent(Int.self, forKey: .items)
        // A field of the wrong type is left out, so one bad value doesn't drop the whole source.
        kind = try? c.decode(String.self, forKey: .kind)
        space = try? c.decode(String.self, forKey: .space)
        suggested = try? c.decode(Bool.self, forKey: .suggested)
        why = try? c.decode(String.self, forKey: .why)
        does = try? c.decode(String.self, forKey: .does)
    }

    /// An app or service June uses as you, through its own sign-in.
    var isConnector: Bool { kind == "connector" }
    /// A connector June suggests and you haven't connected yet.
    var isSuggestion: Bool { isConnector && suggested == true && status != .on }
    /// What the server says while a signed-in connector waits for the owner's yes (0.10: `connecting`, and June uses none of its
    /// tools until the approval on Today is answered). Starting the sign-in again would make that approval useless.
    static let waitingForApproval = "Waiting for your OK"
    var isWaitingForApproval: Bool { isConnector && status == .connecting && detail == Self.waitingForApproval }
    /// What the server says for a source it cannot read yet (Notes, Documents). Connecting it fails, so the list offers nothing.
    static let notBuiltYet = "Not built yet"
    var isNotBuiltYet: Bool { detail == Self.notBuiltYet }
    /// The list shows "Coming later" and no Connect button: the server cannot read it yet, or the phone has no reader (Health).
    var isComingLater: Bool { id == "health" || isNotBuiltYet }
    /// A connected or connecting connector can be disconnected, and so can one that waits for your OK even when it is still a
    /// suggestion: an approval that expired leaves it waiting, and this is the way out.
    var canDisconnect: Bool { (status != .off && !isSuggestion) || isWaitingForApproval }
}

/// Answer to `POST /sources/{id}/connect`.
struct ConnectResponse: Codable, Hashable, Sendable {
    enum Next: String, LenientEnum, Sendable {
        case done, openUrl = "open_url", onPhone = "on_phone", onMac = "on_mac"
        static var fallback: Next { .done }
    }
    var next: Next
    var url: String?
}

/// A free-form JSON value, for `IngestItem.data`.
enum JSONValue: Codable, Hashable, Sendable {
    case string(String), number(Double), bool(Bool), array([JSONValue]), object([String: JSONValue]), null

    init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if c.decodeNil() { self = .null }
        else if let v = try? c.decode(Bool.self) { self = .bool(v) }
        else if let v = try? c.decode(Double.self) { self = .number(v) }
        else if let v = try? c.decode(String.self) { self = .string(v) }
        else if let v = try? c.decode([JSONValue].self) { self = .array(v) }
        else { self = .object(try c.decode([String: JSONValue].self)) }
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.singleValueContainer()
        switch self {
        case .string(let v): try c.encode(v)
        case .number(let v): try c.encode(v)
        case .bool(let v): try c.encode(v)
        case .array(let v): try c.encode(v)
        case .object(let v): try c.encode(v)
        case .null: try c.encodeNil()
        }
    }
}

/// Phone sources that send their items with `POST /ingest`.
enum IngestSource: String, LenientEnum, Sendable, CaseIterable {
    case calendar, contacts, photos, health, location, reminders
    static var fallback: IngestSource { .calendar }
}

struct IngestItem: Codable, Hashable, Sendable {
    enum Kind: String, LenientEnum, Sendable {
        case event, contact, photo, workout, visit, reminder
        static var fallback: Kind { .event }
    }
    var id: String
    var kind: Kind
    /// Left out where the item has no time (a contact).
    var at: Date?
    /// The item was deleted on the phone; the server drops it.
    var deleted: Bool?
    var title: String?
    var text: String?
    var place: String?
    var people: [String]?
    var imageId: String?
    var data: [String: JSONValue]?
}

struct IngestRequest: Codable, Sendable {
    var source: IngestSource
    var items: [IngestItem]
}

struct IngestResponse: Codable, Sendable {
    struct Refused: Codable, Hashable, Sendable {
        var id: String
        var reason: String
    }
    var accepted: Int
    var refused: [Refused]?

    init(accepted: Int, refused: [Refused]? = nil) { self.accepted = accepted; self.refused = refused }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        accepted = try c.decodeIfPresent(Int.self, forKey: .accepted) ?? 0
        refused = try? c.decodeIfPresent([Refused].self, forKey: .refused)
    }

    var refusedCount: Int { refused?.count ?? 0 }
}

struct Question: Codable, Hashable, Identifiable, Sendable {
    var id: String
    var text: String
    var choices: [String]?
}

struct AnswerRequest: Codable, Sendable {
    var answer: String
}

struct ProfileItem: Codable, Hashable, Identifiable, Sendable {
    enum Kind: String, LenientEnum, Sendable {
        case person, place, routine, preference, project, other
        static var fallback: Kind { .other }
    }
    enum Status: String, LenientEnum, Sendable {
        case new, confirmed, fixed, hidden
        static var fallback: Status { .new }
    }
    var id: String
    var text: String
    var kind: Kind
    var source: SourceRef?
    /// The wiki page the item came from, if any.
    var pageId: String?
    var status: Status
}

struct ProfileDecisionRequest: Codable, Sendable {
    enum Decision: String, LenientEnum, Sendable {
        case confirm, hide, fix
        static var fallback: Decision { .confirm }
    }
    var decision: Decision
    var text: String?
}

// MARK: Actions

struct Proposal: Codable, Hashable, Identifiable, Sendable {
    enum Kind: String, LenientEnum, Sendable {
        case order, booking, purchase, email, message, calendar, reminder, payment, other
        static var fallback: Kind { .other }
    }
    enum Status: String, LenientEnum, Sendable {
        case waiting, approved, denied, done, failed, expired
        static var fallback: Status { .waiting }
        /// Nothing more will happen to it.
        var isFinished: Bool { self == .done || self == .failed || self == .expired || self == .denied }
    }
    struct Detail: Codable, Hashable, Identifiable, Sendable {
        /// Names the detail in `PATCH /proposals/{id}`. Falls back to the label if the server sends none.
        var id: String
        var label: String
        var value: String
        /// Only details marked editable can change before you approve.
        var editable: Bool

        init(id: String? = nil, label: String, value: String, editable: Bool = false) {
            self.id = id ?? label; self.label = label; self.value = value; self.editable = editable
        }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            label = try c.decode(String.self, forKey: .label)
            value = try c.decodeIfPresent(String.self, forKey: .value) ?? ""
            id = try c.decodeIfPresent(String.self, forKey: .id) ?? label
            editable = try c.decodeIfPresent(Bool.self, forKey: .editable) ?? false
        }
    }
    var id: String
    var kind: Kind
    var title: String
    var summary: String
    var details: [Detail]
    /// Goes up by one each time an edit changes the proposal. The decision names the one you saw.
    var revision: Int?
    var cost: Money?
    var paysFrom: String?
    var canUndo: Bool
    var expiresAt: Date?
    var image: ImageRef?
    var status: Status
    var result: String?
    /// Since 0.10: which key must sign (see `ProposalCheck.tier`).
    var tier: ApprovalTier?
    /// Since 0.10: exactly what it will do, which the phone signs. Without it (an older server), approving works the 0.9 way.
    var intent: Intent?
    /// The grants the server offers under Approve. Left out: once.
    var grantOptions: [ApprovalGrant]?
    /// June raised it after the task read outside text: it can't be approved from a notification.
    var readOutside: Bool?
    var approvedBy: ApprovedBy?

    init(id: String, kind: Kind, title: String, summary: String, details: [Detail] = [], revision: Int? = nil,
         cost: Money? = nil,
         paysFrom: String? = nil, canUndo: Bool = false, expiresAt: Date? = nil, image: ImageRef? = nil,
         status: Status = .waiting, result: String? = nil) {
        self.id = id; self.kind = kind; self.title = title; self.summary = summary; self.details = details
        self.revision = revision
        self.cost = cost; self.paysFrom = paysFrom; self.canUndo = canUndo; self.expiresAt = expiresAt
        self.image = image; self.status = status; self.result = result
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        kind = try c.decode(Kind.self, forKey: .kind)
        title = try c.decode(String.self, forKey: .title)
        summary = try c.decodeIfPresent(String.self, forKey: .summary) ?? ""
        details = try c.decodeIfPresent([Detail].self, forKey: .details) ?? []
        revision = try? c.decodeIfPresent(Int.self, forKey: .revision)
        cost = try c.decodeIfPresent(Money.self, forKey: .cost)
        paysFrom = try c.decodeIfPresent(String.self, forKey: .paysFrom)
        canUndo = try c.decodeIfPresent(Bool.self, forKey: .canUndo) ?? false
        expiresAt = try c.decodeIfPresent(Date.self, forKey: .expiresAt)
        image = try c.decodeIfPresent(ImageRef.self, forKey: .image)
        status = try c.decodeIfPresent(Status.self, forKey: .status) ?? .waiting
        result = try c.decodeIfPresent(String.self, forKey: .result)
        // Contract 0.10. A value of the wrong type is left out; an intent is always kept, even one this app can't sign.
        tier = try? c.decodeIfPresent(ApprovalTier.self, forKey: .tier)
        intent = try? c.decodeIfPresent(Intent.self, forKey: .intent)
        grantOptions = (try? c.decodeIfPresent([String].self, forKey: .grantOptions))?.compactMap(ApprovalGrant.init(rawValue:))
        readOutside = try? c.decodeIfPresent(Bool.self, forKey: .readOutside)
        approvedBy = try? c.decodeIfPresent(ApprovedBy.self, forKey: .approvedBy)
    }
}

struct ProposalDecisionRequest: Codable, Sendable {
    enum Decision: String, LenientEnum, Sendable {
        case approve, deny
        static var fallback: Decision { .deny }
    }
    var decision: Decision
    /// The revision you saw. Left out when the server doesn't send one.
    var revision: Int?
    /// Since 0.10, for a proposal with an intent: the signature (`r ‖ s`, base64url), the key that made it, and the grant.
    var signature: String?
    var signedWith: ApprovalTier?
    var grant: ApprovalGrant?
    var grantUntil: String?
}

/// One change in `PATCH /proposals/{id}`.
struct ProposalEdit: Codable, Hashable, Sendable {
    var detailId: String
    var value: String
}

struct ProposalEditRequest: Codable, Sendable {
    var edits: [ProposalEdit]
}

struct Draft: Codable, Hashable, Identifiable, Sendable {
    enum Kind: String, LenientEnum, Sendable {
        case email, message, post, note
        static var fallback: Kind { .note }
    }
    var id: String
    var kind: Kind
    var to: [String]?
    var subject: String?
    var text: String
    var updatedAt: Date
    var styleNote: String?
}

struct DraftPatch: Codable, Sendable {
    var text: String?
    var subject: String?
    var to: [String]?
}

// MARK: Live cards

enum CardView: Codable, Hashable, Sendable {
    struct Media: Codable, Hashable, Sendable {
        var title: String
        var artist: String
        var image: ImageRef?
        var playing: Bool
        /// Where the track was at `positionAt`. While playing, the bar moves on from there.
        var positionS: Int?
        var positionAt: Date?
        var lengthS: Int?
    }
    struct Ticket: Codable, Hashable, Sendable {
        enum CodeKind: String, LenientEnum, Sendable {
            case qr, barcode
            static var fallback: CodeKind { .qr }
        }
        var event: String
        var when: String
        /// A place name. Older servers called it `where`.
        var location: String
        var seat: String?
        var code: String
        var codeKind: CodeKind

        init(event: String, when: String, location: String, seat: String? = nil, code: String, codeKind: CodeKind) {
            self.event = event; self.when = when; self.location = location; self.seat = seat
            self.code = code; self.codeKind = codeKind
        }

        private enum LegacyKeys: String, CodingKey { case `where` }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            event = try c.decode(String.self, forKey: .event)
            when = try c.decodeIfPresent(String.self, forKey: .when) ?? ""
            let old = try decoder.container(keyedBy: LegacyKeys.self)
            location = try c.decodeIfPresent(String.self, forKey: .location)
                ?? old.decodeIfPresent(String.self, forKey: .where) ?? ""
            seat = try c.decodeIfPresent(String.self, forKey: .seat)
            code = try c.decode(String.self, forKey: .code)
            codeKind = try c.decodeIfPresent(CodeKind.self, forKey: .codeKind) ?? .qr
        }
    }
    struct Order: Codable, Hashable, Sendable {
        var merchant: String
        var items: [String]
        var steps: [String]
        var step: Int
        var eta: String?
    }
    struct MoneyCard: Codable, Hashable, Sendable {
        var account: String
        var balance: Money
        var series: [BalancePoint]
        var recent: [Transaction]
    }
    struct Docs: Codable, Hashable, Sendable {
        struct File: Codable, Hashable, Identifiable, Sendable {
            enum Kind: String, LenientEnum, Sendable {
                case doc, sheet, slides, pdf, image, other
                static var fallback: Kind { .other }
            }
            var title: String
            var kind: Kind
            var source: SourceRef
            var id: String { source.id + title }
        }
        var files: [File]
    }
    struct PlaceCard: Codable, Hashable, Sendable {
        var name: String
        var address: String
        var rating: Double?
        var price: String?
        var image: ImageRef?
        var url: String?
    }
    struct Photos: Codable, Hashable, Sendable {
        var images: [ImageRef]
    }

    case media(Media)
    case ticket(Ticket)
    case order(Order)
    case money(MoneyCard)
    case docs(Docs)
    case place(PlaceCard)
    case photos(Photos)
    /// A `type` this app doesn't know, or one that didn't read; the card draws as plain text.
    case unknown

    private enum CodingKeys: String, CodingKey { case type }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let type = (try? c.decode(String.self, forKey: .type)) ?? ""
        do {
            switch type {
            case "media": self = .media(try Media(from: decoder))
            case "ticket": self = .ticket(try Ticket(from: decoder))
            case "order": self = .order(try Order(from: decoder))
            case "money": self = .money(try MoneyCard(from: decoder))
            case "docs": self = .docs(try Docs(from: decoder))
            case "place": self = .place(try PlaceCard(from: decoder))
            case "photos": self = .photos(try Photos(from: decoder))
            default: self = .unknown
            }
        } catch {
            self = .unknown
        }
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        switch self {
        case .media(let v): try c.encode("media", forKey: .type); try v.encode(to: encoder)
        case .ticket(let v): try c.encode("ticket", forKey: .type); try v.encode(to: encoder)
        case .order(let v): try c.encode("order", forKey: .type); try v.encode(to: encoder)
        case .money(let v): try c.encode("money", forKey: .type); try v.encode(to: encoder)
        case .docs(let v): try c.encode("docs", forKey: .type); try v.encode(to: encoder)
        case .place(let v): try c.encode("place", forKey: .type); try v.encode(to: encoder)
        case .photos(let v): try c.encode("photos", forKey: .type); try v.encode(to: encoder)
        case .unknown: try c.encode("unknown", forKey: .type)
        }
    }
}

/// Events on the `GET /today/stream` stream.
enum TodayEvent: Sendable {
    /// A new or changed card, matched by `id`.
    case card(Card)
    case remove(String)
    /// A proposal changed status (`approved`, `done`, `failed`, `expired`). Sent for every proposal, not only those on a card.
    case proposal(Proposal)
    /// Sent once after the current cards on connect; everything after it is a change.
    case ready
}

// MARK: Privacy

struct Privacy: Codable, Hashable, Sendable {
    enum Cloud: String, LenientEnum, Sendable, CaseIterable {
        case never, ask, allowed
        static var fallback: Cloud { .ask }
    }
    struct Space: Codable, Hashable, Identifiable, Sendable {
        var id: String
        var label: String
        var cloud: Cloud
        var keepActionItems: Bool
        var sources: [String]

        init(id: String, label: String, cloud: Cloud, keepActionItems: Bool, sources: [String]) {
            self.id = id; self.label = label; self.cloud = cloud
            self.keepActionItems = keepActionItems; self.sources = sources
        }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            id = try c.decode(String.self, forKey: .id)
            label = try c.decode(String.self, forKey: .label)
            cloud = (try? c.decode(String.self, forKey: .cloud)).flatMap(Cloud.init(rawValue:)) ?? .never
            keepActionItems = (try? c.decode(Bool.self, forKey: .keepActionItems)) ?? false
            sources = (try? c.decode([String].self, forKey: .sources)) ?? []
        }
    }
    var cloud: Cloud
    /// What stays on the home server: `messages`, `health`, `money`, `location`.
    var neverSend: [String]
    /// Clouds you said yes to and told June to remember. Read-only; take one back with `DELETE /consents/{id}`.
    var remembered: [RememberedConsent]
    var spaces: [Space]?

    static let categories = ["messages", "health", "money", "location"]

    init(cloud: Cloud, neverSend: [String], remembered: [RememberedConsent] = [], spaces: [Space]? = nil) {
        self.cloud = cloud; self.neverSend = neverSend; self.remembered = remembered; self.spaces = spaces
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        cloud = try c.decodeIfPresent(Cloud.self, forKey: .cloud) ?? .ask
        neverSend = try c.decodeIfPresent([String].self, forKey: .neverSend) ?? []
        remembered = (try? c.decodeIfPresent([RememberedConsent].self, forKey: .remembered)) ?? []
        spaces = try? c.decode([Space].self, forKey: .spaces)
    }
}

struct RememberedConsent: Codable, Hashable, Identifiable, Sendable {
    var id: String
    var agent: String
    var shares: [String]
    var at: Date?

    init(id: String, agent: String, shares: [String], at: Date? = nil) {
        self.id = id; self.agent = agent; self.shares = shares; self.at = at
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        agent = try c.decodeIfPresent(String.self, forKey: .agent) ?? ""
        shares = try c.decodeIfPresent([String].self, forKey: .shares) ?? []
        at = try? c.decodeIfPresent(Date.self, forKey: .at)
    }
}

struct PrivacyPatch: Codable, Sendable {
    struct SpacePatch: Codable, Sendable {
        var id: String
        var cloud: Privacy.Cloud?
        var keepActionItems: Bool?
    }
    var cloud: Privacy.Cloud?
    var neverSend: [String]?
    var spaces: [SpacePatch]?
}

/// The `consent` chat event: June asks before a message goes to a cloud agent.
struct Consent: Codable, Hashable, Identifiable, Sendable {
    var id: String
    var agent: String
    var reason: String
    var shares: [String]

    init(id: String, agent: String, reason: String, shares: [String]) {
        self.id = id; self.agent = agent; self.reason = reason; self.shares = shares
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        agent = try c.decodeIfPresent(String.self, forKey: .agent) ?? ""
        reason = try c.decodeIfPresent(String.self, forKey: .reason) ?? ""
        shares = try c.decodeIfPresent([String].self, forKey: .shares) ?? []
    }
}

struct ConsentAnswer: Codable, Sendable {
    var allow: Bool
    var remember: Bool
}

// MARK: Meetings

struct Meeting: Codable, Hashable, Identifiable, Sendable {
    enum Recording: String, LenientEnum, Sendable {
        case none, processing, done
        static var fallback: Recording { .none }
    }
    struct Person: Codable, Hashable, Sendable {
        var name: String
        var pageId: String?
    }
    struct Prep: Codable, Hashable, Sendable {
        struct Doc: Codable, Hashable, Sendable {
            var title: String
            var source: SourceRef
        }
        var summary: String
        var docs: [Doc]
        var openItems: [String]

        init(summary: String, docs: [Doc], openItems: [String]) {
            self.summary = summary; self.docs = docs; self.openItems = openItems
        }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            summary = try c.decodeIfPresent(String.self, forKey: .summary) ?? ""
            docs = try c.decodeIfPresent([Doc].self, forKey: .docs) ?? []
            openItems = try c.decodeIfPresent([String].self, forKey: .openItems) ?? []
        }
    }
    struct Notes: Codable, Hashable, Sendable {
        struct Owed: Codable, Hashable, Sendable {
            var text: String
            var due: String?
            var to: String?

            init(text: String, due: String? = nil, to: String? = nil) {
                self.text = text; self.due = due; self.to = to
            }

            init(from decoder: Decoder) throws {
                let c = try decoder.container(keyedBy: CodingKeys.self)
                text = try c.decode(String.self, forKey: .text)
                due = try? c.decode(String.self, forKey: .due)
                to = try? c.decode(String.self, forKey: .to)
            }
        }
        var summary: String
        var decisions: [String]
        var actionItems: [String]
        var owed: [Owed]?

        init(summary: String, decisions: [String], actionItems: [String], owed: [Owed]? = nil) {
            self.summary = summary; self.decisions = decisions; self.actionItems = actionItems; self.owed = owed
        }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            summary = try c.decodeIfPresent(String.self, forKey: .summary) ?? ""
            decisions = try c.decodeIfPresent([String].self, forKey: .decisions) ?? []
            actionItems = try c.decodeIfPresent([String].self, forKey: .actionItems) ?? []
            owed = try? c.decode([Owed].self, forKey: .owed)
        }
    }
    struct Service: Codable, Hashable, Sendable {
        var sourceId: String
        var name: String
        var url: String?

        init(sourceId: String, name: String, url: String? = nil) {
            self.sourceId = sourceId; self.name = name; self.url = url
        }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            sourceId = try c.decode(String.self, forKey: .sourceId)
            name = try c.decode(String.self, forKey: .name)
            url = try? c.decode(String.self, forKey: .url)
        }
    }
    var id: String
    var title: String
    var startsAt: Date
    var endsAt: Date
    /// Where it happens (a room or a link), not where June ran. Older servers called it `where`.
    var location: String?
    var people: [Person]
    var prep: Prep?
    var notes: Notes?
    var recording: Recording
    var space: String?
    var service: Service?

    init(id: String, title: String, startsAt: Date, endsAt: Date, location: String? = nil, people: [Person] = [],
         prep: Prep? = nil, notes: Notes? = nil, recording: Recording = .none, space: String? = nil, service: Service? = nil) {
        self.id = id; self.title = title; self.startsAt = startsAt; self.endsAt = endsAt; self.location = location
        self.people = people; self.prep = prep; self.notes = notes; self.recording = recording
        self.space = space; self.service = service
    }

    private enum LegacyKeys: String, CodingKey { case `where` }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        title = try c.decode(String.self, forKey: .title)
        startsAt = try c.decode(Date.self, forKey: .startsAt)
        endsAt = try c.decode(Date.self, forKey: .endsAt)
        let old = try decoder.container(keyedBy: LegacyKeys.self)
        location = try c.decodeIfPresent(String.self, forKey: .location)
            ?? old.decodeIfPresent(String.self, forKey: .where)
        people = try c.decodeIfPresent([Person].self, forKey: .people) ?? []
        prep = try c.decodeIfPresent(Prep.self, forKey: .prep)
        notes = try c.decodeIfPresent(Notes.self, forKey: .notes)
        recording = try c.decodeIfPresent(Recording.self, forKey: .recording) ?? .none
        space = try? c.decode(String.self, forKey: .space)
        service = try? c.decode(Service.self, forKey: .service)
    }
}
