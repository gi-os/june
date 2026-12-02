import Foundation

// Contract 0.9: Apps. Small apps June makes in chat; the phone draws each one from a fixed set of blocks.

/// How a value reads: a plain number, good news, a warning, or a problem.
enum Tone: String, LenientEnum, Sendable {
    case neutral, good, warn, bad
    static var fallback: Tone { .neutral }
}

/// `suggested` is an app June made on her own and offers to you. It stays out of your apps until you keep it.
enum AppStatus: String, LenientEnum, Sendable {
    case ready, suggested
    static var fallback: AppStatus { .ready }
}

struct AppSummary: Codable, Hashable, Identifiable, Sendable {
    var id: String
    var title: String
    var pebble: Pebble
    var status: AppStatus
    var summary: String?
    /// For a suggested app: why June made it.
    var why: String?
    /// For a suggested app: the proposal that keeps it when approved, and removes the app when denied.
    var proposalId: String?
    var updatedAt: Date

    init(id: String, title: String, pebble: Pebble, status: AppStatus = .ready, summary: String? = nil,
         why: String? = nil, proposalId: String? = nil, updatedAt: Date) {
        self.id = id; self.title = title; self.pebble = pebble; self.status = status; self.summary = summary
        self.why = why; self.proposalId = proposalId; self.updatedAt = updatedAt
    }

    private enum CodingKeys: String, CodingKey { case id, title, pebble, status, summary, why, proposalId, updatedAt }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        title = try c.decode(String.self, forKey: .title)
        pebble = try c.decodeIfPresent(Pebble.self, forKey: .pebble) ?? .clay
        // A server older than this field has only kept apps.
        status = try c.decodeIfPresent(AppStatus.self, forKey: .status) ?? .ready
        summary = try c.decodeIfPresent(String.self, forKey: .summary)
        why = try c.decodeIfPresent(String.self, forKey: .why)
        proposalId = try c.decodeIfPresent(String.self, forKey: .proposalId)
        updatedAt = try c.decode(Date.self, forKey: .updatedAt)
    }
}

/// One app, ready to draw. `problem` is set when the app failed to run and this is its last good view.
struct AppView: Codable, Hashable, Identifiable, Sendable {
    var id: String
    var title: String
    var pebble: Pebble
    var updatedAt: Date
    var blocks: [Block]
    var problem: String?
    var status: AppStatus
    var why: String?
    var proposalId: String?

    /// The most blocks the contract allows.
    static let blockLimit = 200

    init(id: String, title: String, pebble: Pebble, updatedAt: Date, blocks: [Block], problem: String? = nil,
         status: AppStatus = .ready, why: String? = nil, proposalId: String? = nil) {
        self.id = id; self.title = title; self.pebble = pebble; self.updatedAt = updatedAt
        self.blocks = blocks; self.problem = problem
        self.status = status; self.why = why; self.proposalId = proposalId
    }

    private enum CodingKeys: String, CodingKey { case id, title, pebble, updatedAt, blocks, problem, status, why, proposalId }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        title = try c.decode(String.self, forKey: .title)
        pebble = try c.decodeIfPresent(Pebble.self, forKey: .pebble) ?? .clay
        updatedAt = try c.decode(Date.self, forKey: .updatedAt)
        problem = try c.decodeIfPresent(String.self, forKey: .problem)
        status = try c.decodeIfPresent(AppStatus.self, forKey: .status) ?? .ready
        why = try c.decodeIfPresent(String.self, forKey: .why)
        proposalId = try c.decodeIfPresent(String.self, forKey: .proposalId)
        // A block this app doesn't know (or can't read) is skipped, so a newer server can add types.
        let all = try c.decodeIfPresent([Block.Lenient].self, forKey: .blocks) ?? []
        blocks = Array(all.compactMap(\.block).prefix(Self.blockLimit))
    }
}

struct ActionResult: Codable, Hashable, Sendable {
    var view: AppView
    /// A short line to show after the action, like "Added $12 for coffee".
    var message: String?
    /// Something that reaches outside the app (spending, sending, booking). It waits for your approval.
    var proposal: Proposal?
}

/// The body of `POST /apps/{id}/actions/{action_id}`.
struct AppActionRequest: Codable, Sendable {
    var values: [String: String]?
}

struct Field: Codable, Hashable, Identifiable, Sendable {
    enum Kind: String, LenientEnum, Sendable {
        case text, number, money, date, choice, toggle
        static var fallback: Kind { .text }
    }
    var id: String
    var label: String
    var kind: Kind
    var choices: [String]?
    var value: String?
    var required: Bool?

    init(id: String, label: String, kind: Kind, choices: [String]? = nil, value: String? = nil, required: Bool? = nil) {
        self.id = id; self.label = label; self.kind = kind
        self.choices = choices; self.value = value; self.required = required
    }

    var isRequired: Bool { required ?? false }
}

enum Block: Hashable, Sendable {
    struct Stat: Codable, Hashable, Sendable {
        var label: String
        var value: String
        var detail: String?
        var tone: Tone?
    }

    struct Row: Codable, Hashable, Sendable {
        var title: String
        var detail: String?
        var value: String?
        var tone: Tone?
        var actionId: String?
    }

    struct Point: Codable, Hashable, Sendable {
        var label: String
        var value: Double
    }

    struct Submit: Codable, Hashable, Sendable {
        var actionId: String
        var label: String
    }

    struct ButtonItem: Codable, Hashable, Sendable {
        enum Style: String, LenientEnum, Sendable {
            case primary, plain, destructive
            static var fallback: Style { .plain }
        }
        var actionId: String
        var label: String
        var style: Style?

        var resolvedStyle: Style { style ?? .primary }
    }

    enum TextStyle: String, LenientEnum, Sendable {
        case body, caption
        static var fallback: TextStyle { .body }
    }

    enum ChartKind: String, LenientEnum, Sendable {
        case bar, line
        static var fallback: ChartKind { .bar }
    }

    case heading(String)
    case text(String, style: TextStyle)
    /// One to three tiles.
    case stats([Stat])
    case progress(label: String, value: Double, max: Double, detail: String?, tone: Tone?)
    case list([Row], empty: String?)
    case table(columns: [String], rows: [[String]])
    case chart(kind: ChartKind, points: [Point], unit: String?)
    case form(id: String, fields: [Field], submit: Submit)
    case buttons([ButtonItem])
    case divider
}

extension Block {
    private enum CodingKeys: String, CodingKey {
        case type, text, style, items, label, value, max, detail, tone, empty
        case columns, rows, kind, points, unit, id, fields, submit
    }

    /// Reads one block by its `type`. Throws for a type this app doesn't know, which `Lenient` turns into a skip.
    fileprivate static func read(from decoder: Decoder) throws -> Block {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let type = try c.decode(String.self, forKey: .type)
        switch type {
        case "heading":
            return .heading(try c.decode(String.self, forKey: .text))
        case "text":
            return .text(try c.decode(String.self, forKey: .text),
                         style: try c.decodeIfPresent(TextStyle.self, forKey: .style) ?? .body)
        case "stats":
            // The contract holds 1 to 3 tiles; more than that is cut, and none is no block.
            let items = Array(try c.decode([Stat].self, forKey: .items).prefix(3))
            guard !items.isEmpty else { throw DecodingError.dataCorruptedError(forKey: .items, in: c, debugDescription: "No tiles") }
            return .stats(items)
        case "progress":
            return .progress(label: try c.decode(String.self, forKey: .label),
                             value: try c.decode(Double.self, forKey: .value),
                             max: try c.decode(Double.self, forKey: .max),
                             detail: try c.decodeIfPresent(String.self, forKey: .detail),
                             tone: try c.decodeIfPresent(Tone.self, forKey: .tone))
        case "list":
            return .list(try c.decode([Row].self, forKey: .items), empty: try c.decodeIfPresent(String.self, forKey: .empty))
        case "table":
            return .table(columns: try c.decode([String].self, forKey: .columns), rows: try c.decode([[String]].self, forKey: .rows))
        case "chart":
            return .chart(kind: try c.decode(ChartKind.self, forKey: .kind),
                          points: try c.decode([Point].self, forKey: .points),
                          unit: try c.decodeIfPresent(String.self, forKey: .unit))
        case "form":
            return .form(id: try c.decode(String.self, forKey: .id), fields: try c.decode([Field].self, forKey: .fields),
                         submit: try c.decode(Submit.self, forKey: .submit))
        case "buttons":
            return .buttons(try c.decode([ButtonItem].self, forKey: .items))
        case "divider":
            return .divider
        default:
            throw DecodingError.dataCorruptedError(forKey: .type, in: c, debugDescription: "Unknown block type \(type)")
        }
    }

    /// Wraps a block so that one the app can't read turns into nil instead of failing the whole view.
    struct Lenient: Decodable, Sendable {
        let block: Block?
        init(from decoder: Decoder) throws { block = try? Block.read(from: decoder) }
    }
}

extension Block: Codable {
    init(from decoder: Decoder) throws { self = try Block.read(from: decoder) }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        switch self {
        case .heading(let text):
            try c.encode("heading", forKey: .type); try c.encode(text, forKey: .text)
        case .text(let text, let style):
            try c.encode("text", forKey: .type); try c.encode(text, forKey: .text); try c.encode(style, forKey: .style)
        case .stats(let items):
            try c.encode("stats", forKey: .type); try c.encode(items, forKey: .items)
        case .progress(let label, let value, let max, let detail, let tone):
            try c.encode("progress", forKey: .type); try c.encode(label, forKey: .label); try c.encode(value, forKey: .value)
            try c.encode(max, forKey: .max); try c.encodeIfPresent(detail, forKey: .detail); try c.encodeIfPresent(tone, forKey: .tone)
        case .list(let items, let empty):
            try c.encode("list", forKey: .type); try c.encode(items, forKey: .items); try c.encodeIfPresent(empty, forKey: .empty)
        case .table(let columns, let rows):
            try c.encode("table", forKey: .type); try c.encode(columns, forKey: .columns); try c.encode(rows, forKey: .rows)
        case .chart(let kind, let points, let unit):
            try c.encode("chart", forKey: .type); try c.encode(kind, forKey: .kind); try c.encode(points, forKey: .points)
            try c.encodeIfPresent(unit, forKey: .unit)
        case .form(let id, let fields, let submit):
            try c.encode("form", forKey: .type); try c.encode(id, forKey: .id); try c.encode(fields, forKey: .fields)
            try c.encode(submit, forKey: .submit)
        case .buttons(let items):
            try c.encode("buttons", forKey: .type); try c.encode(items, forKey: .items)
        case .divider:
            try c.encode("divider", forKey: .type)
        }
    }
}
