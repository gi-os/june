import Foundation

// Signed approvals, devices and keys (contract 0.10).

/// Which of the phone's keys must sign. `auth` needs Face ID, Touch ID or the passcode; `tap` doesn't.
enum ApprovalTier: String, Codable, Hashable, Sendable {
    case tap, auth
}

/// How far an approval reaches: this action only, the rest of the task, or until a time.
enum ApprovalGrant: String, Codable, Hashable, Sendable, CaseIterable {
    case once, task, until
}

/// `DeviceKeys`: the public halves of the phone's two keys, each the uncompressed P-256 point in base64url (87 characters).
struct DeviceKeys: Codable, Hashable, Sendable {
    var tap: String
    var auth: String
}

/// `Device`: a phone, tablet or program that holds a token (`GET /devices`, and `PUT /devices/keys` for this phone).
/// Every field but `id` is optional, since older servers send fewer.
struct Device: Codable, Hashable, Sendable, Identifiable {
    var id: String
    var name: String?
    /// `app`, `mcp` or `read`.
    var scope: String?
    var pairedAt: Date?
    var lastSeenAt: Date?
    var signs: Bool?
    var canApprove: Bool?
    var thisDevice: Bool?
    var proposalId: String?
    /// `pairing` or `sign_in`.
    var via: String?
    var returnsTo: String?
    /// `ios` or `web`.
    var client: String?
    var access: Access?

    /// What an outside app (`mcp`) may read and write.
    struct Access: Codable, Hashable, Sendable {
        /// `all`, `some` or `none`.
        var read: String?
        var kinds: [String]?
        var write: Bool?
    }
}

/// Who approved a proposal, and with which key (`none`: a device without keys).
struct ApprovedBy: Codable, Hashable, Sendable {
    var deviceId: String?
    var name: String?
    var signedWith: String?
    var at: Date?
}

/// Exactly what a proposal will do, as the server made it. The phone signs these fields, byte for byte, so they are
/// kept as the server sent them: strings as strings (`expires_at` is never parsed and written again) and whole numbers
/// as numbers. A field or a `v` this app doesn't know goes in `problems`, and the app won't sign it.
struct Intent: Hashable, Sendable {
    enum Value: Hashable, Sendable {
        case string(String)
        case number(Int)

        var string: String? { if case .string(let s) = self { s } else { nil } }
        var number: Int? { if case .number(let n) = self { n } else { nil } }
    }

    /// The one version of the intent this app can sign.
    static let version = 1
    /// Every field of a version 1 intent, by its contract name, and whether it must be there.
    static let fieldNames: [String: (number: Bool, required: Bool)] = [
        "v": (true, true), "proposal_id": (false, true), "revision": (true, true), "kind": (false, true),
        "tier": (false, true), "target": (false, true), "origin": (false, false), "amount": (false, false),
        "currency": (false, false), "digest": (false, true), "expires_at": (false, true), "nonce": (false, true),
        "trigger": (false, false), "source": (false, false),
    ]

    /// The fields as sent, by their contract names.
    let fields: [String: Value]
    /// Why this app can't sign it. Empty when it can.
    let problems: [String]

    init(fields: [String: Value]) {
        self.fields = fields
        self.problems = Self.problems(in: fields)
    }

    private init(fields: [String: Value], problems: [String]) {
        self.fields = fields
        self.problems = problems
    }

    var v: Int? { fields["v"]?.number }
    var proposalId: String? { fields["proposal_id"]?.string }
    var revision: Int? { fields["revision"]?.number }
    /// The gate's name for the action, such as `mail.send`.
    var kind: String { fields["kind"]?.string ?? "" }
    var tier: ApprovalTier? { fields["tier"]?.string.flatMap(ApprovalTier.init(rawValue:)) }
    var target: String { fields["target"]?.string ?? "" }
    var origin: String? { fields["origin"]?.string }
    var amount: String? { fields["amount"]?.string }
    var currency: String? { fields["currency"]?.string }
    /// SHA-256 of `GET /proposals/{id}/content`, lowercase hex.
    var digest: String { fields["digest"]?.string ?? "" }
    var expiresAt: String? { fields["expires_at"]?.string }
    var nonce: String? { fields["nonce"]?.string }
    /// `you` when left out.
    var trigger: String { fields["trigger"]?.string ?? "you" }
    var source: String? { fields["source"]?.string }

    var canSign: Bool { problems.isEmpty }

    private static func problems(in fields: [String: Value]) -> [String] {
        var found: [String] = []
        for (name, value) in fields {
            guard let spec = fieldNames[name] else { found.append("unknown field \(name)"); continue }
            switch value {
            case .number(let n) where spec.number:
                if n < 0 { found.append("\(name) is negative") }
            case .string(let s) where !spec.number:
                if s.unicodeScalars.contains(where: { $0.value < 0x20 }) { found.append("\(name) has a control character") }
            default:
                found.append("\(name) has the wrong type")
            }
        }
        for (name, spec) in fieldNames where spec.required && fields[name] == nil { found.append("no \(name)") }
        if let v = fields["v"]?.number, v != version { found.append("version \(v)") }
        if let tier = fields["tier"]?.string, ApprovalTier(rawValue: tier) == nil { found.append("tier \(tier)") }
        if let digest = fields["digest"]?.string, !ApprovalBytes.isDigest(digest) { found.append("digest is not SHA-256 hex") }
        return found.sorted()
    }
}

extension Intent: Decodable {
    private struct AnyKey: CodingKey {
        var stringValue: String
        var intValue: Int? { nil }
        init(stringValue: String) { self.stringValue = stringValue }
        init?(intValue: Int) { nil }
    }

    /// The app's decoder turns `proposal_id` into `proposalId`; this maps either spelling back to the contract's name.
    private static let names: [String: String] = {
        var out: [String: String] = [:]
        for name in fieldNames.keys {
            out[name] = name
            let parts = name.split(separator: "_")
            out[parts.enumerated().map { $0.offset == 0 ? String($0.element) : $0.element.capitalized }.joined()] = name
        }
        return out
    }()

    /// Never throws: an intent this app can't read is still an intent, with its `problems`, so the app refuses to sign it
    /// instead of treating the proposal as one from an older server.
    init(from decoder: Decoder) throws {
        guard let c = try? decoder.container(keyedBy: AnyKey.self) else {
            self.init(fields: [:], problems: ["not an object"])
            return
        }
        var fields: [String: Value] = [:]
        var problems: [String] = []
        for key in c.allKeys {
            guard let name = Self.names[key.stringValue] else { problems.append("unknown field \(key.stringValue)"); continue }
            if let s = try? c.decode(String.self, forKey: key) {
                fields[name] = .string(s)
            } else if (try? c.decode(Bool.self, forKey: key)) != nil {
                problems.append("\(name) has the wrong type")
            } else if let n = try? c.decode(Int.self, forKey: key) {
                fields[name] = .number(n)
            } else {
                problems.append("\(name) has the wrong type")
            }
        }
        let checked = Intent(fields: fields)
        self.init(fields: fields, problems: (checked.problems + problems).sorted())
    }
}

extension Intent: Encodable {
    /// For the sample server and tests: the fields as they are.
    func encode(to encoder: Encoder) throws {
        var c = encoder.singleValueContainer()
        try c.encode(fields.mapValues { value -> EncodedValue in
            switch value {
            case .string(let s): .string(s)
            case .number(let n): .number(n)
            }
        })
    }

    private enum EncodedValue: Encodable {
        case string(String), number(Int)
        func encode(to encoder: Encoder) throws {
            var c = encoder.singleValueContainer()
            switch self {
            case .string(let s): try c.encode(s)
            case .number(let n): try c.encode(n)
            }
        }
    }
}
