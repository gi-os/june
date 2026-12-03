import Foundation

// Types from docs/api.md (v0.3). Keys are snake_case on the wire; the decoder
// converts them, so properties are plain camelCase.

// MARK: Shared

/// A string enum that decodes values it doesn't know to `fallback`, so a newer server
/// can add a value without failing the whole response.
protocol LenientEnum: RawRepresentable, Codable where RawValue == String {
    static var fallback: Self { get }
}

extension LenientEnum {
    init(from decoder: Decoder) throws {
        let raw = try decoder.singleValueContainer().decode(String.self)
        self = Self(rawValue: raw) ?? .fallback
    }
}

enum Pebble: String, LenientEnum, Sendable, CaseIterable {
    case clay, ochre, sage, mist, lilac
    static var fallback: Pebble { .clay }
}

struct SourceRef: Codable, Hashable, Sendable {
    enum Kind: String, LenientEnum, Sendable {
        case mail, chat, calendar, note, photo, message, file, task, web, meeting, app, activity, other
        static var fallback: Kind { .other }
    }
    var kind: Kind
    var id: String
    var title: String
    var at: Date?
    var url: String?
}

struct MemoryRef: Codable, Hashable, Sendable {
    var pageId: String
    var title: String
    var date: String
}

struct Action: Codable, Hashable, Identifiable, Sendable {
    enum Kind: String, LenientEnum, Sendable {
        case open, draft, run, link, approve, server, unknown
        static var fallback: Kind { .unknown }
    }
    var id: String
    var label: String
    var kind: Kind
    var target: String
}

/// A reference to an uploaded image. The bytes come from `GET /uploads/{id}`.
struct ImageRef: Codable, Hashable, Identifiable, Sendable {
    var id: String
    var width: Int
    var height: Int
    var alt: String?
}

/// `?size=` on `GET /uploads/{id}`: `thumb` is 480 px on the longest side.
enum ImageSize: String, Sendable { case thumb, full }

// MARK: Pairing and status

struct PairRequest: Codable, Sendable {
    var code: String
    var deviceName: String
    /// The public halves of this phone's keys (since 0.10). Older servers ignore them.
    var keys: DeviceKeys?
}

struct PairResponse: Codable, Sendable {
    var token: String
    /// Since 0.10. An older server sends only the token, and then it didn't take the keys either.
    var deviceId: String?
    var scope: String?
    /// False while a device that signs has to let this one in, with that `device.add` proposal in `proposalId`.
    var canApprove: Bool?
    var proposalId: String?
}

enum Place: String, LenientEnum, Sendable {
    case local, cloud
    static var fallback: Place { .cloud }
}

struct ServerStatus: Codable, Sendable {
    struct Machine: Codable, Hashable, Sendable {
        enum Role: String, LenientEnum, Sendable {
            case gpu, server, mac
            static var fallback: Role { .server }
        }
        var role: Role
        var online: Bool
        var detail: String
    }
    struct Model: Codable, Hashable, Sendable {
        var id: String
        var `where`: Place
        var ready: Bool
    }
    /// Which model answers by default (contract 0.7). Older servers leave it out: they run at home.
    struct Brain: Codable, Hashable, Sendable {
        var `where`: Place
        var model: String
    }
    var version: String
    var brain: Brain?
    var machines: [Machine]
    var models: [Model]
}

// MARK: Today

struct Card: Codable, Hashable, Identifiable, Sendable {
    enum Kind: String, LenientEnum, Sendable {
        case homeLab = "home_lab", promise, overnight, reminder, people, travel, money, other
        static var fallback: Kind { .other }
    }
    var id: String
    var kind: Kind
    var tag: String
    var pebble: Pebble
    var title: String
    var body: String?
    var actions: [Action]
    var sources: [SourceRef]
    var createdAt: Date
    var image: ImageRef?
    /// A richer drawing of the card (`docs/api.md`, Live cards). Nil for a plain card.
    var view: CardView?
    /// The proposal this card asks you to approve.
    var proposalId: String?
    /// Set on a card June brought up herself (contract 0.11, The stream): Keep and Not now, and what it rests on.
    var stream: StreamInfo?
    /// The side thread you opened from this card, if any (contract 0.11, Threads).
    var threadId: String?
}

struct TodayResponse: Codable, Sendable {
    var date: String
    var greeting: String
    var summary: String
    var cards: [Card]
}

enum Rating: String, Codable, Sendable { case up, down }

struct FeedbackRequest: Codable, Sendable {
    enum TargetType: String, Codable, Sendable { case card, message }
    var targetType: TargetType
    var targetId: String
    var rating: Rating?

    // The contract wants an explicit `"rating": null` to clear a rating.
    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(targetType, forKey: .targetType)
        try c.encode(targetId, forKey: .targetId)
        try c.encode(rating, forKey: .rating)
    }
}

// MARK: Days

struct DaySummary: Codable, Hashable, Sendable {
    var date: String
    var entryCount: Int
    var mood: Pebble?
}

struct DayPage: Codable, Hashable, Sendable {
    enum Moon: String, LenientEnum, Sendable {
        case new, waxing, full, waning
        static var fallback: Moon { .new }
    }
    struct Entry: Codable, Hashable, Identifiable, Sendable {
        var time: String
        var text: String
        var source: SourceRef?
        var ink: Pebble
        var id: String { time + text }
    }
    struct Next: Codable, Hashable, Identifiable, Sendable {
        var time: String?
        var text: String
        var id: String { (time ?? "") + text }
    }
    struct Mood: Codable, Hashable, Sendable {
        var label: String
        var pebble: Pebble
    }
    var date: String
    var weekday: String
    var moon: Moon
    var entries: [Entry]
    var next: [Next]
    var mood: Mood?
    var note: String
    var photos: [ImageRef]?
}

// MARK: Chat

struct Message: Codable, Hashable, Identifiable, Sendable {
    enum Role: String, LenientEnum, Sendable {
        case you, june
        static var fallback: Role { .june }
    }
    struct Tool: Codable, Hashable, Sendable { var summary: String }
    struct Skill: Codable, Hashable, Sendable {
        enum Event: String, LenientEnum, Sendable {
            case new, used
            static var fallback: Event { .used }
        }
        var name: String
        var event: Event
    }
    var id: String
    var role: Role
    var text: String
    var createdAt: Date
    var memory: [MemoryRef]
    var tools: [Tool]
    var skills: [Skill]
    var model: String?
    var images: [ImageRef]?
    /// Where June's reply ran, and what it used.
    var `where`: Place?
    var sources: [SourceRef]?
    var proposals: [Proposal]?
    /// Contract 0.11: `main` or a side thread's id; left out by older servers.
    var thread: String?
    /// Side threads that started from this message, so the chat can say "3 messages".
    var threads: [ThreadLink]?
    /// A note you sent while June was working, which she read there.
    var steer: Bool?
}

extension Card {
    /// Actions this app knows how to run; one from a newer server is hidden.
    var usableActions: [Action] { actions.filter { $0.kind != .unknown } }
}

extension Message {
    // Lists and `model` may be missing in streamed or minimal payloads.
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        role = try c.decode(Role.self, forKey: .role)
        text = try c.decode(String.self, forKey: .text)
        createdAt = try c.decode(Date.self, forKey: .createdAt)
        memory = try c.decodeIfPresent([MemoryRef].self, forKey: .memory) ?? []
        tools = try c.decodeIfPresent([Tool].self, forKey: .tools) ?? []
        skills = try c.decodeIfPresent([Skill].self, forKey: .skills) ?? []
        model = try c.decodeIfPresent(String.self, forKey: .model)
        images = try c.decodeIfPresent([ImageRef].self, forKey: .images)
        `where` = try c.decodeIfPresent(Place.self, forKey: .where)
        sources = try c.decodeIfPresent([SourceRef].self, forKey: .sources)
        proposals = try c.decodeIfPresent([Proposal].self, forKey: .proposals)
        thread = try? c.decodeIfPresent(String.self, forKey: .thread)
        threads = try? c.decodeIfPresent([ThreadLink].self, forKey: .threads)
        steer = try? c.decodeIfPresent(Bool.self, forKey: .steer)
    }
}

struct SendMessageRequest: Codable, Sendable {
    enum Agent: String, LenientEnum, Sendable {
        case auto, local, claude
        static var fallback: Agent { .auto }
    }
    var text: String
    var agent: Agent?
    var images: [String]?
    /// A side thread's id; left out for main (contract 0.11).
    var thread: String?
}

/// Events on the `POST /chat/messages` stream.
enum ChatEvent: Sendable {
    /// The server took the message: the response came back with a success status, before any of the reply. Not an event of
    /// the contract; the client makes it so the next message can go as soon as this one is safe on the server.
    case accepted
    case delta(String)
    case memory(MemoryRef)
    case tool(String)
    case skill(name: String, event: Message.Skill.Event)
    case proposal(Proposal)
    case consent(Consent)
    /// The message waits its turn (contract 0.11): `position` 1 is next.
    case queued(id: String, position: Int)
    /// A steer note was added, or its status changed.
    case steer(Steer)
    case done(Message)
    case error(code: String, message: String)
}

// MARK: Wiki

struct WikiPageSummary: Codable, Hashable, Identifiable, Sendable {
    var id: String
    var title: String
    var summary: String
    var updatedAt: Date
    var linkCount: Int
}

struct WikiPage: Codable, Hashable, Identifiable, Sendable {
    struct Fact: Codable, Hashable, Identifiable, Sendable {
        enum SetBy: String, LenientEnum, Sendable {
            case june, you
            static var fallback: SetBy { .june }
        }
        var id: String
        var date: String
        var text: String
        var source: SourceRef?
        var setBy: SetBy
        var image: ImageRef?
    }
    struct HistoryItem: Codable, Hashable, Sendable {
        var date: String
        var text: String
        var replacedBy: String?
    }
    struct Link: Codable, Hashable, Identifiable, Sendable {
        var id: String
        var title: String
    }
    var id: String
    var title: String
    var summary: String
    var facts: [Fact]
    var history: [HistoryItem]
    var links: [Link]
    var updatedAt: Date
    var images: [ImageRef]?
}

struct WikiPatch: Codable, Sendable {
    struct NewFact: Codable, Sendable {
        var text: String
        var date: String?
        var imageId: String?
    }
    var summary: String?
    var addFacts: [NewFact]?
    var removeFactIds: [String]?
    var addImageIds: [String]?
    var removeImageIds: [String]?
}

// MARK: Map

struct MapResponse: Codable, Sendable {
    var boards: [Board]
}

struct Board: Codable, Hashable, Identifiable, Sendable {
    struct Item: Codable, Hashable, Identifiable, Sendable {
        enum Status: String, LenientEnum, Sendable {
            case ok, warn
            static var fallback: Status { .ok }
        }
        var pageId: String
        var title: String
        var subtitle: String
        var status: Status?
        var x: Double
        var y: Double
        var image: ImageRef?
        /// True when the item's page is also in `GET /map/places` (contract 0.12): an app that draws places leaves it out.
        var onMap: Bool?
        var id: String { pageId }
    }
    struct Link: Codable, Hashable, Sendable {
        var from: String
        var to: String
    }
    struct Note: Codable, Hashable, Sendable {
        var text: String
        var x: Double
        var y: Double
    }
    var id: String
    var title: String
    var pebble: Pebble
    var count: Int
    var items: [Item]
    var links: [Link]
    var notes: [Note]
}

// MARK: Learned

struct Night: Codable, Hashable, Identifiable, Sendable {
    struct Change: Codable, Hashable, Identifiable, Sendable {
        enum Kind: String, LenientEnum, Sendable {
            case habit, style, skill, model, wiki
            static var fallback: Kind { .habit }
        }
        var id: String
        var kind: Kind
        var text: String
        var undoLabel: String   // "Undo" | "Remove" | "Roll back"
    }
    /// What the night learned from: counts of your edits, ratings, chats and approvals.
    struct Signals: Codable, Hashable, Sendable {
        var edits: Int?
        var ratings: Int?
        var chats: Int?
        var approvals: Int?
    }
    struct Score: Codable, Hashable, Sendable {
        var before: Int
        var after: Int
        var questions: Int
    }
    /// How often June sounded like a bot that day, by the "Never like a bot" check in SOUL.md (contract 0.3.1).
    struct Voice: Codable, Hashable, Sendable {
        /// Replies, cards and drafts checked; how many failed; how many were rewritten before sending.
        var checked: Int
        var flagged: Int
        var rewritten: Int
        /// The same check on the night's test set. Left out until the server has one.
        var testFlagged: Int?
        var testQuestions: Int?

        /// One line for Learned, or nil when there's nothing to say.
        var summary: String? {
            var parts: [String] = []
            if checked > 0 {
                if flagged == 0 {
                    parts.append("Never sounded like a bot · \(checked) checked")
                } else {
                    let things = checked == 1 ? "thing" : "things"
                    let rewrote = rewritten == 0 ? "none" : "\(rewritten)"
                    parts.append("\(flagged) of \(checked) \(things) June wrote sounded like a bot, and she rewrote \(rewrote)")
                }
            }
            if let tf = testFlagged, let tq = testQuestions, tq > 0 {
                let answers = tq == 1 ? "answer" : "answers"
                parts.append(parts.isEmpty ? "\(tf) of \(tq) test \(answers) sounded like a bot" : "\(tf) of \(tq) test \(answers) did")
            }
            return parts.isEmpty ? nil : parts.joined(separator: " · ")
        }
    }
    var date: String
    var pebble: Pebble
    var note: String
    var changes: [Change]
    var score: Score?
    var signals: Signals?
    var voice: Voice?
    var draftEditScore: DraftEditScore?
    var id: String { date }
}

struct DraftEditScore: Codable, Hashable, Sendable {
    var percent: Int
    var drafts: Int
}

struct StyleItem: Codable, Hashable, Identifiable, Sendable {
    enum Scope: String, Codable, Sendable { case general, place, person }
    enum Status: String, Codable, Sendable { case learned, fixed, hidden }
    var id: String
    var text: String
    var scope: Scope
    var label: String?
    var status: Status
}

struct StyleDecision: Encodable, Sendable {
    enum Decision: String, Encodable, Sendable { case fix, hide }
    static let maxTextLength = 240
    var decision: Decision
    var text: String?
}

// MARK: Desk

struct Agent: Codable, Hashable, Identifiable, Sendable {
    var id: String
    var name: String
    var model: String
    var `where`: Place
    var ready: Bool
}

struct DeskTask: Codable, Hashable, Identifiable, Sendable {
    enum Status: String, LenientEnum, Sendable {
        case working, needsYou = "needs_you", done, failed
        static var fallback: Status { .working }
    }
    var id: String
    var title: String
    var agentId: String
    var status: Status
    var updatedAt: Date
    /// While a task in `needs_you` waits for something other than an approval (new in 0.13): `browser` means for you,
    /// in June's browser. Other values may come, and a value this app doesn't know reads as a plain `needs_you`.
    var waitingFor: String?
    /// When a task that waits for you stops waiting and finishes without you.
    var until: Date?
}

struct CreateTaskRequest: Codable, Sendable {
    var title: String
    var agentId: String
    var prompt: String
    var images: [String]?
}

struct ApprovalRequest: Codable, Sendable {
    enum Decision: String, Codable, Sendable { case approve, deny }
    var decision: Decision
}

/// Events on the `GET /tasks/{id}/events` stream.
enum TaskEvent: Sendable {
    case step(String)
    case message(Message)
    case approval(id: String, title: String, command: String, explain: String)
    case change(label: String, before: String, after: String)
    case status(DeskTask.Status, waitingFor: String? = nil, until: Date? = nil)
}

// MARK: Errors

struct APIErrorBody: Codable, Sendable {
    struct Detail: Codable, Sendable {
        var code: String
        var message: String
        /// The form field a `422` is about (contract 0.9, Apps).
        var field: String?
    }
    var error: Detail
}

enum JuneAPIError: Error, LocalizedError, Sendable, Equatable {
    case notConfigured
    case notPaired
    case insecureAddress
    case server(status: Int, code: String, message: String)
    /// A `422` that names the form field it is about, so the screen can show the message on that field.
    case invalid(field: String, message: String)
    case badResponse

    /// What a person reads when the server's answer cannot be understood.
    static let unreadableAnswer = "Could not read the server's answer. Update June on this phone, or try again."

    /// The server no longer accepts this phone's token.
    var isUnauthorized: Bool {
        if case .server(_, let code, _) = self { return code == "unauthorized" }
        return false
    }

    var errorDescription: String? {
        switch self {
        case .notConfigured: "Add a server address in Settings."
        case .notPaired: "Pair this phone in Settings."
        case .insecureAddress: "Use https or a Tailscale address."
        case .server(_, _, let message):
            isUnauthorized ? "Pair this phone in Settings." : message
        case .invalid(_, let message): message
        case .badResponse: Self.unreadableAnswer
        }
    }
}

// MARK: Coding

enum JuneCoding {
    static func makeDecoder() -> JSONDecoder {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        decoder.dateDecodingStrategy = .custom { decoder in
            let raw = try decoder.singleValueContainer().decode(String.self)
            let plain = ISO8601DateFormatter()
            if let date = plain.date(from: raw) { return date }
            let fractional = ISO8601DateFormatter()
            fractional.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
            if let date = fractional.date(from: raw) { return date }
            throw DecodingError.dataCorrupted(.init(codingPath: decoder.codingPath,
                                                    debugDescription: "Bad date: \(raw)"))
        }
        return decoder
    }

    static func makeEncoder() -> JSONEncoder {
        let encoder = JSONEncoder()
        encoder.keyEncodingStrategy = .convertToSnakeCase
        encoder.dateEncodingStrategy = .iso8601
        return encoder
    }
}
