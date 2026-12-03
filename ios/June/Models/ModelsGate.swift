import Foundation

// The gate, devices and autonomy (contract 0.10: Devices, The gate, Autonomy).

/// `GET /gate`: the one door every action of June's goes through.
struct Gate: Codable, Hashable, Sendable {
    var paused: Bool
    var since: Date?
    var why: String?
    /// A device's name, `server` or `June`.
    var by: String?
    var spentToday: Money?
    var caps: Caps?
    var signedOnly: Bool?
    /// How many devices can approve without a signature. Left out when none can.
    var unsignedApprovers: Int?
    var log: Log?
    /// Set while the gate paused itself because something is wrong. Resuming is refused until it is fixed.
    var problem: String?

    struct Caps: Codable, Hashable, Sendable {
        var perDay: Money?
        var perPurchase: Money?
        var justDoIt: Money?
    }

    struct Log: Codable, Hashable, Sendable {
        var entries: Int?
        var head: String?
    }

    /// True when the gate paused itself and can't be resumed from here.
    var hasProblem: Bool { !(problem ?? "").isEmpty }
}

/// What `POST /gate/resume` answers: the gate, still paused, and the `policy.change` proposal that resuming waits on.
struct GateResume: Codable, Hashable, Sendable {
    var gate: Gate
    var proposal: Proposal?
}

/// How much June does on her own, for one group of actions.
enum AutonomyChoice: String, LenientEnum, Sendable, CaseIterable, Comparable {
    case deny, ask, allow
    static var fallback: AutonomyChoice { .ask }

    /// What the screen says: `allow` is Just do it, `ask` is Ask me, `deny` is Never.
    var label: String {
        switch self {
        case .allow: "Just do it"
        case .ask: "Ask me"
        case .deny: "Never"
        }
    }

    /// Never is the strictest, Just do it the loosest.
    private var rank: Int { switch self { case .deny: 0; case .ask: 1; case .allow: 2 } }
    static func < (a: AutonomyChoice, b: AutonomyChoice) -> Bool { a.rank < b.rank }
}

struct AutonomyGroup: Codable, Hashable, Sendable, Identifiable {
    var id: String
    var label: String
    var detail: String?
    var choice: AutonomyChoice
    /// The loosest choice allowed. With `ask`, Just do it isn't offered.
    var floor: AutonomyChoice?
    var kinds: [String]?
    /// Actions that stay on your own devices and accounts and can be undone.
    var staysHome: Bool?

    /// The choices to offer, strictest first: none looser than the floor.
    var choices: [AutonomyChoice] {
        AutonomyChoice.allCases.filter { floor == nil || $0 <= floor! }
    }
}

/// `GET /settings/autonomy`.
struct Autonomy: Codable, Hashable, Sendable {
    var groups: [AutonomyGroup]
    var money: MoneySettings?
    var signedOnly: Bool?
    var sendMail: Bool?

    struct MoneySettings: Codable, Hashable, Sendable {
        var perDay: Money?
        var perPurchase: Money?
        var justDoIt: Money?
        var savedCard: Bool?
        var issuer: String?
    }
}

/// The body of `PATCH /settings/autonomy`. Only what changes is sent.
struct AutonomyPatch: Encodable, Sendable, Equatable {
    struct Group: Encodable, Sendable, Equatable {
        var id: String
        var choice: AutonomyChoice
    }
    var groups: [Group]?
    var signedOnly: Bool?
    var sendMail: Bool?
}

/// What `PATCH /settings/autonomy` answers: the settings as they are now, and a `policy.change` proposal to sign when
/// something got looser.
struct AutonomyChange: Codable, Hashable, Sendable {
    var autonomy: Autonomy
    var proposal: Proposal?
}

/// A list that keeps the elements it can read and skips the rest, so one odd device doesn't hide the others.
struct TolerantList<Element: Decodable>: Decodable {
    var elements: [Element]

    init(from decoder: Decoder) throws {
        var container = try decoder.unkeyedContainer()
        var items: [Element] = []
        while !container.isAtEnd {
            if let item = try? container.decode(Element.self) { items.append(item) } else { _ = try? container.decode(Skip.self) }
        }
        elements = items
    }

    private struct Skip: Decodable {}
}
