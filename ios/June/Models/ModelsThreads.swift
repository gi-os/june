import Foundation

// Threads, the queue and steer, and the pinned profile and instructions (contract 0.11).

// MARK: Pinned profile and instructions

/// One of the two texts you write and June always has in view.
struct PinnedText: Codable, Hashable, Sendable {
    var text: String
    var max: Int
    var origin: String?
    var updatedAt: Date?

    init(text: String = "", max: Int = 2000, origin: String? = "yours", updatedAt: Date? = nil) {
        self.text = text; self.max = max; self.origin = origin; self.updatedAt = updatedAt
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        text = try c.decodeIfPresent(String.self, forKey: .text) ?? ""
        max = (try? c.decodeIfPresent(Int.self, forKey: .max)) ?? 2000
        origin = try? c.decodeIfPresent(String.self, forKey: .origin)
        updatedAt = try? c.decodeIfPresent(Date.self, forKey: .updatedAt)
    }
}

/// `GET /settings/pinned`.
struct Pinned: Codable, Hashable, Sendable {
    var profile: PinnedText
    var instructions: PinnedText
    /// `pinned.write` proposals waiting for your OK (a change that didn't come from this app).
    var proposals: [Proposal]?
}

/// `PATCH /settings/pinned`: only what changes.
struct PinnedPatch: Encodable, Sendable, Equatable {
    var profile: String?
    var instructions: String?
}

// MARK: Threads

/// A short side conversation about one message or one card (`Thread` is taken by Foundation).
struct ChatThread: Codable, Hashable, Sendable, Identifiable {
    var id: String
    var title: String
    var from: From
    var createdAt: Date?
    var updatedAt: Date?
    var count: Int?
    var archived: Bool?

    struct From: Codable, Hashable, Sendable {
        enum Kind: String, LenientEnum, Sendable {
            case message, card
            static var fallback: Kind { .message }
        }
        var kind: Kind
        var id: String
        var title: String?
    }

    /// What the list shows: June's title, or what it started from.
    var shownTitle: String {
        if !title.isEmpty { return title }
        if let from = from.title, !from.isEmpty { return from }
        return "Thread"
    }
}

/// `threads` on a message in main: which threads started from it.
struct ThreadLink: Codable, Hashable, Sendable, Identifiable {
    var id: String
    var title: String?
    var count: Int?

    /// "1 message", "3 messages": the same count the thread list shows, yours included. A thread with no count yet says "Thread".
    var messagesText: String {
        guard let count, count > 0 else { return "Thread" }
        return count == 1 ? "1 message" : "\(count) messages"
    }
}

/// The body of `POST /chat/threads`.
struct NewThreadRequest: Encodable, Sendable, Equatable {
    var from: ChatThread.From

    private enum CodingKeys: String, CodingKey { case from }
    private enum FromKeys: String, CodingKey { case kind, id }

    /// The contract's body is `{ "from": { "kind", "id" } }`; the title is only a hint for the sample server.
    func encode(to encoder: Encoder) throws {
        var outer = encoder.container(keyedBy: CodingKeys.self)
        var inner = outer.nestedContainer(keyedBy: FromKeys.self, forKey: .from)
        try inner.encode(from.kind, forKey: .kind)
        try inner.encode(from.id, forKey: .id)
    }
}

// MARK: Queue and steer

/// `GET /chat/queue`: whether June is working in a thread, and what waits.
struct ChatQueue: Codable, Hashable, Sendable {
    var thread: String?
    var working: Bool
    var replyTo: String?
    var items: [Item]

    struct Item: Codable, Hashable, Sendable, Identifiable {
        var id: String
        var text: String
        var images: [ImageRef]?
        var createdAt: Date?
        var position: Int?
    }

    init(thread: String? = nil, working: Bool = false, replyTo: String? = nil, items: [Item] = []) {
        self.thread = thread; self.working = working; self.replyTo = replyTo; self.items = items
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        thread = try? c.decodeIfPresent(String.self, forKey: .thread)
        working = (try? c.decodeIfPresent(Bool.self, forKey: .working)) ?? false
        replyTo = try? c.decodeIfPresent(String.self, forKey: .replyTo)
        items = (try? c.decodeIfPresent([Item].self, forKey: .items)) ?? []
    }
}

/// A word to June while she works.
struct Steer: Codable, Hashable, Sendable, Identifiable {
    enum Status: String, LenientEnum, Sendable {
        case waiting, read, sent, missed
        static var fallback: Status { .waiting }
    }
    var id: String
    var text: String
    var status: Status
    var at: Date?
    var messageId: String?

    /// What the chip under your note says.
    var statusText: String {
        switch status {
        case .waiting: "Waiting for June to read it"
        case .read: "June read it"
        case .sent: "Sent as a message"
        case .missed: "June finished before she read it"
        }
    }
}

struct SteerRequest: Encodable, Sendable, Equatable {
    var text: String
    var thread: String?
}

enum SteerLimits {
    /// A note is at most this long (contract 0.11).
    static let longest = 2000
    /// At most this many wait at once.
    static let mostWaiting = 5
    /// At most this many messages wait in one thread.
    static let mostQueued = 10
}
