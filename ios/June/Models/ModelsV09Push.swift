import Foundation

// Contract 0.9: Notifications and What June did. Keys are snake_case on the wire; the decoder converts them.

// MARK: Notifications

/// Where the push goes through: Apple's sandbox for builds run from Xcode, the real service for TestFlight and the App Store.
enum PushEnvironment: String, Codable, Sendable {
    case development, production

    static var current: PushEnvironment {
        #if DEBUG
        .development
        #else
        .production
        #endif
    }
}

/// `PUT /devices/push`.
struct PushRegistration: Codable, Equatable, Sendable {
    /// The APNs device token, as lowercase hex.
    var token: String
    var environment: PushEnvironment
    /// True when this app can fetch the words of a private notification from the home server (contract 0.10). Left out
    /// otherwise: a server with `private` on then sends this device the plain alert, with no words.
    var fetches: Bool?

    init(token: String, environment: PushEnvironment, fetches: Bool? = nil) {
        self.token = token; self.environment = environment; self.fetches = fetches
    }

    /// Apple hands the token over as bytes; the server wants hex.
    static func hex(_ token: Data) -> String {
        token.map { String(format: "%02x", $0) }.joined()
    }
}

struct NotificationSettings: Codable, Hashable, Sendable {
    struct Kinds: Codable, Hashable, Sendable {
        var needsYou: Bool
        var reminders: Bool
        var done: Bool
        var suggestions: Bool
        var recap: Bool

        init(needsYou: Bool = true, reminders: Bool = true, done: Bool = true, suggestions: Bool = true, recap: Bool = true) {
            self.needsYou = needsYou; self.reminders = reminders; self.done = done
            self.suggestions = suggestions; self.recap = recap
        }

        /// The name each kind has on the wire.
        static var wireNames: [WritableKeyPath<Kinds, Bool>: String] {
            [\.needsYou: "needs_you", \.reminders: "reminders", \.done: "done", \.suggestions: "suggestions", \.recap: "recap"]
        }

        /// Applies the kinds of a `PATCH` (by wire name); a name this app doesn't know is left out.
        mutating func apply(_ changes: [String: Bool]) {
            for (path, name) in Self.wireNames { if let on = changes[name] { self[keyPath: path] = on } }
        }

        /// A kind the server leaves out counts as on, so a newer or older server doesn't switch things off by accident.
        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            needsYou = try c.decodeIfPresent(Bool.self, forKey: .needsYou) ?? true
            reminders = try c.decodeIfPresent(Bool.self, forKey: .reminders) ?? true
            done = try c.decodeIfPresent(Bool.self, forKey: .done) ?? true
            suggestions = try c.decodeIfPresent(Bool.self, forKey: .suggestions) ?? true
            recap = try c.decodeIfPresent(Bool.self, forKey: .recap) ?? true
        }
    }

    /// Local wall-clock times, `HH:MM`. Only reminders come through between them.
    struct Quiet: Codable, Hashable, Sendable {
        var from: String
        var to: String

        static let standard = Quiet(from: "22:00", to: "07:00")

        /// `HH:MM` as minutes after midnight; nil when it isn't a time.
        static func minutes(_ text: String) -> Int? {
            let parts = text.split(separator: ":")
            guard parts.count == 2, let h = Int(parts[0]), let m = Int(parts[1]),
                  (0..<24).contains(h), (0..<60).contains(m) else { return nil }
            return h * 60 + m
        }

        static func text(minutes: Int) -> String {
            let clamped = ((minutes % 1440) + 1440) % 1440
            return String(format: "%02d:%02d", clamped / 60, clamped % 60)
        }
    }

    var on: Bool
    var kinds: Kinds
    var quiet: Quiet?
    /// Contract 0.10: a push carries no words, and the app fetches them. Left out by older servers.
    var isPrivate: Bool?

    private enum CodingKeys: String, CodingKey { case on, kinds, quiet, isPrivate = "private" }

    init(on: Bool = true, kinds: Kinds = Kinds(), quiet: Quiet? = nil, isPrivate: Bool? = nil) {
        self.on = on; self.kinds = kinds; self.quiet = quiet; self.isPrivate = isPrivate
    }
}

/// `PATCH /notifications`. Only what changed goes out. That includes the kinds: one entry for the kind you flipped, so
/// another phone's change to a different kind isn't undone by this one's older picture of it.
struct NotificationSettingsPatch: Encodable, Equatable, Sendable {
    enum Quiet: Equatable, Sendable {
        case set(NotificationSettings.Quiet)
        /// Sent as `null`: the contract has no other way to say "no quiet hours".
        case clear
    }
    var on: Bool?
    /// By the wire name: `needs_you`, `reminders`, `done`, `suggestions`, `recap`.
    var kinds: [String: Bool]?
    var quiet: Quiet?
    var isPrivate: Bool?

    enum CodingKeys: String, CodingKey { case on, kinds, quiet, isPrivate = "private" }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encodeIfPresent(on, forKey: .on)
        try c.encodeIfPresent(isPrivate, forKey: .isPrivate)
        try c.encodeIfPresent(kinds, forKey: .kinds)
        switch quiet {
        case .set(let value): try c.encode(value, forKey: .quiet)
        case .clear: try c.encodeNil(forKey: .quiet)
        case nil: break
        }
    }
}

// MARK: What June did

struct Activity: Codable, Hashable, Identifiable, Sendable {
    enum Kind: String, LenientEnum, Sendable {
        case made, changed, removed, sent, filed, scheduled, connected, remembered, ran, bought, other
        static var fallback: Kind { .other }
    }

    struct Undo: Codable, Hashable, Sendable {
        /// What undoing does, in a word or two: "Remove", "Put back".
        var label: String
        /// After this the change can't be undone.
        var until: Date?

        /// Words that take something away. These ask first.
        private static let destructive: Set<String> = ["remove", "delete", "forget", "cancel", "disconnect", "discard"]

        var isDestructive: Bool {
            guard let first = label.lowercased().split(whereSeparator: { !$0.isLetter }).first else { return false }
            return Self.destructive.contains(String(first))
        }
    }

    var id: String
    var at: Date
    var kind: Kind
    var title: String
    var detail: String?
    var why: String?
    /// True when June did it without being asked.
    var onHerOwn: Bool
    var link: String?
    var undo: Undo?
    var undoneAt: Date?

    init(id: String, at: Date, kind: Kind, title: String, detail: String? = nil, why: String? = nil,
         onHerOwn: Bool = false, link: String? = nil, undo: Undo? = nil, undoneAt: Date? = nil) {
        self.id = id; self.at = at; self.kind = kind; self.title = title; self.detail = detail; self.why = why
        self.onHerOwn = onHerOwn; self.link = link; self.undo = undo; self.undoneAt = undoneAt
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        at = try c.decode(Date.self, forKey: .at)
        kind = try c.decodeIfPresent(Kind.self, forKey: .kind) ?? .other
        title = try c.decode(String.self, forKey: .title)
        detail = try c.decodeIfPresent(String.self, forKey: .detail)
        why = try c.decodeIfPresent(String.self, forKey: .why)
        onHerOwn = try c.decodeIfPresent(Bool.self, forKey: .onHerOwn) ?? false
        link = try c.decodeIfPresent(String.self, forKey: .link)
        undo = try c.decodeIfPresent(Undo.self, forKey: .undo)
        undoneAt = try c.decodeIfPresent(Date.self, forKey: .undoneAt)
    }

    var isUndone: Bool { undoneAt != nil }
}

/// `GET /activity`: newest first. `more` is there while older items are left.
struct ActivityPage: Codable, Hashable, Sendable {
    var items: [Activity]
    var more: Bool?
}
