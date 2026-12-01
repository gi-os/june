import Foundation
import UIKit

/// Remembers uploaded bytes for the sample server.
private final class MockImageStore: @unchecked Sendable {
    static let shared = MockImageStore()
    private let lock = NSLock()
    private var items: [String: Data] = [:]
    func set(_ id: String, _ data: Data) { lock.lock(); items[id] = data; lock.unlock() }
    func get(_ id: String) -> Data? { lock.lock(); defer { lock.unlock() }; return items[id] }
}

/// Invented sample data matching the design mockups. Nothing here is real.
struct MockJuneAPI: JuneAPI {
    static let todayKey = "2026-11-30"

    private static func at(_ key: String, _ hour: Int, _ minute: Int = 0) -> Date {
        var c = DayKey.calendar.dateComponents([.year, .month, .day], from: DayKey.date(key) ?? .now)
        c.hour = hour
        c.minute = minute
        return DayKey.calendar.date(from: c) ?? .now
    }

    private func pause(_ ms: UInt64 = 120) async {
        try? await Task.sleep(nanoseconds: ms * 1_000_000)
    }

    // MARK: Pairing and status

    func pair(code: String, deviceName: String) async throws -> String {
        await pause(300)
        return "sample-token"
    }

    func status() async throws -> ServerStatus {
        ServerStatus(version: "0.1.0",
                     machines: [.init(role: .gpu, online: true, detail: "Z13, model ready"),
                                .init(role: .server, online: true, detail: "Home server, up 12 days"),
                                .init(role: .mac, online: false, detail: "Mac mini, offline")],
                     models: [.init(id: "Z13", where: .local, ready: true),
                              .init(id: "Claude", where: .cloud, ready: true)])
    }

    // MARK: Images

    /// Sample image ids and the bundled asset behind each.
    private static let sampleAssets = ["img_sample_lilies": "WaterLilies", "img_sample_sunrise": "Sunrise",
                                       "img_sample_bridge": "Footbridge", "img_sample_sunset": "SettingSun"]

    static func sampleRef(_ id: String, alt: String?) -> ImageRef {
        let size = sampleAssets[id].flatMap { UIImage(named: $0)?.size } ?? CGSize(width: 4, height: 3)
        return ImageRef(id: id, width: Int(size.width), height: Int(size.height), alt: alt)
    }

    func uploadImage(_ data: Data, contentType: String) async throws -> ImageRef {
        await pause(400)
        let id = "img_local_\(UUID().uuidString.prefix(8).lowercased())"
        MockImageStore.shared.set(id, data)
        let size = UIImage(data: data)?.size ?? CGSize(width: 1, height: 1)
        return ImageRef(id: id, width: Int(size.width), height: Int(size.height), alt: nil)
    }

    func imageData(id: String, size: ImageSize) async throws -> Data {
        await pause(80)
        if let kept = MockImageStore.shared.get(id) { return kept }
        guard let name = Self.sampleAssets[id], let image = UIImage(named: name),
              let data = ImagePrep.jpeg(from: image, maxSide: size == .thumb ? 480 : ImagePrep.maxSide) else {
            throw JuneAPIError.server(status: 404, code: "not_found", message: "Could not load the photo")
        }
        return data
    }

    // MARK: Today

    func today() async throws -> TodayResponse {
        await pause()
        let created = Self.at(Self.todayKey, 7, 45)
        return TodayResponse(
            date: Self.todayKey,
            greeting: "Good morning.",
            summary: "three things worth your time",
            cards: [
                Card(id: "card_1", kind: .homeLab, tag: "Home lab", pebble: .sage,
                     title: "The Mac mini dropped off Wi-Fi six times overnight.", body: nil,
                     actions: [Action(id: "act_1", label: "Show me", kind: .open, target: "map")],
                     sources: [], createdAt: created),
                Card(id: "card_2", kind: .promise, tag: "Promise", pebble: .clay,
                     title: "You said you'd reply to the invoice email by Friday.", body: nil,
                     actions: [Action(id: "act_2", label: "Draft reply", kind: .draft, target: "mail")],
                     sources: [], createdAt: created,
                     image: Self.sampleRef("img_sample_bridge", alt: "Postcard of a footbridge")),
                Card(id: "card_3", kind: .overnight, tag: "Overnight", pebble: .lilac,
                     title: "Training finished. Your test score went from 71 to 76.", body: nil,
                     actions: [Action(id: "act_3", label: "See what changed", kind: .open, target: "learned")],
                     sources: [], createdAt: created)
            ])
    }

    func feedback(targetType: FeedbackRequest.TargetType, targetId: String, rating: Rating?) async throws {
        await pause(60)
    }

    // MARK: Days

    func day(_ date: String) async throws -> DayPage {
        await pause()
        guard date == Self.todayKey else {
            return DayPage(date: date, weekday: DayKey.weekdayWide(date), moon: .waning,
                           entries: [.init(time: "7:45", text: "Morning brief, 3 cards", source: nil, ink: .clay),
                                     .init(time: "12:30", text: "Quiet lunch, no messages", source: nil, ink: .sage),
                                     .init(time: "21:05", text: "Read about local models", source: nil, ink: .lilac)],
                           next: [], mood: .init(label: "Calm", pebble: .mist),
                           note: "A quiet day. Nothing needed you.")
        }
        func src(_ kind: SourceRef.Kind, _ title: String) -> SourceRef {
            SourceRef(kind: kind, id: "src_\(title)", title: title, at: nil)
        }
        return DayPage(
            date: date, weekday: "Monday", moon: .waning,
            entries: [
                .init(time: "7:45", text: "Morning brief, 3 cards", source: src(.message, "June"), ink: .clay),
                .init(time: "9:10", text: "Inbox, replied to 4", source: src(.mail, "Mail"), ink: .clay),
                .init(time: "13:00", text: "Lunch walk, 2.4 km", source: src(.photo, "Phone"), ink: .sage),
                .init(time: "16:20", text: "Learned how local models train", source: src(.chat, "Chats"), ink: .ochre),
                .init(time: "18:40", text: "Picked Monet for June", source: src(.chat, "Chats"), ink: .lilac),
                .init(time: "22:15", text: "Designed four screens", source: src(.chat, "Chats"), ink: .clay)
            ],
            next: [.init(time: "19:00 tomorrow", text: "Turn on SSH on the Z13")],
            mood: .init(label: "Curious", pebble: .ochre),
            note: "You spent the day dreaming up a home for me. Sleep early, the Z13 can wait.",
            photos: [Self.sampleRef("img_sample_lilies", alt: "Postcard of a pond with water lilies")])
    }

    func days(from: String, to: String) async throws -> [DaySummary] {
        var out: [DaySummary] = []
        var k = from
        while k <= to && out.count < 62 {
            out.append(DaySummary(date: k, entryCount: k == Self.todayKey ? 6 : 3, mood: k == Self.todayKey ? .ochre : .mist))
            k = DayKey.shift(k, days: 1)
        }
        return out
    }

    // MARK: Chat

    func chatMessages(before: String?, limit: Int) async throws -> [Message] {
        await pause()
        let tue = "2026-11-24", mon = Self.todayKey
        return [
            Message(id: "msg_1", role: .june, text: "So the Z13 runs the model, and the Mac mini goes on the shelf by the router.",
                    createdAt: Self.at("2026-11-23", 21, 10), memory: [], tools: [], skills: [], model: "Z13"),
            Message(id: "msg_2", role: .you, text: "Where did I leave the Z13 setup?",
                    createdAt: Self.at(tue, 9, 2), memory: [], tools: [], skills: [], model: nil),
            Message(id: "msg_3", role: .june, text: "Last Tuesday. SSH was off and its address had changed. I saved the steps.",
                    createdAt: Self.at(tue, 9, 3),
                    memory: [MemoryRef(pageId: "pg_z13_setup", title: "Z13 notes", date: tue)],
                    tools: [.init(summary: "checked the Z13"), .init(summary: "read your notes")],
                    skills: [], model: "Z13"),
            Message(id: "msg_4", role: .you, text: "Can you turn SSH on tonight?",
                    createdAt: Self.at(mon, 8, 30), memory: [], tools: [], skills: [], model: nil),
            Message(id: "msg_5", role: .june, text: "I can't reach the Z13 until SSH is on. I'll remind you at 7 pm with the steps.",
                    createdAt: Self.at(mon, 8, 31), memory: [], tools: [],
                    skills: [.init(name: "Z13 checkup", event: .new)], model: "Z13"),
            Message(id: "msg_6", role: .you, text: "Save this one for the living room",
                    createdAt: Self.at(mon, 9, 20), memory: [], tools: [], skills: [], model: nil,
                    images: [Self.sampleRef("img_sample_lilies", alt: "Postcard of a pond with water lilies")]),
            Message(id: "msg_7", role: .june, text: "Saved it to your Ideas board.",
                    createdAt: Self.at(mon, 9, 20), memory: [], tools: [], skills: [], model: "Z13")
        ]
    }

    func sendMessage(text: String, agent: SendMessageRequest.Agent?, images: [String]) -> AsyncThrowingStream<ChatEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                let reply: String
                if !images.isEmpty { reply = "Got the photo. I'll keep it with your notes." }
                else if text.hasPrefix("/remember") { reply = "Saved. I'll keep that in mind." }
                else if text.hasPrefix("/brief") { reply = "Three things today: the Mac mini Wi-Fi, an invoice reply, and last night's training." }
                else if text.hasPrefix("/map") { reply = "Opening your map. Home lab has one warning." }
                else { reply = "Got it. I'll look into that and tell you what I find." }
                try? await Task.sleep(nanoseconds: 350_000_000)
                continuation.yield(.tool("read your notes"))
                for (i, word) in reply.split(separator: " ").enumerated() {
                    if Task.isCancelled { break }
                    continuation.yield(.delta(i == 0 ? String(word) : " " + word))
                    try? await Task.sleep(nanoseconds: 60_000_000)
                }
                continuation.yield(.done(Message(id: "msg_\(UUID().uuidString.prefix(8))", role: .june, text: reply,
                                                 createdAt: .now, memory: [], tools: [.init(summary: "read your notes")],
                                                 skills: [], model: agent == .claude ? "Claude" : "Z13")))
                continuation.finish()
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    // MARK: Wiki

    func wikiPages(query: String?, limit: Int) async throws -> [WikiPageSummary] {
        [WikiPageSummary(id: "pg_z13_setup", title: "Z13 notes", summary: "Runs the model. SSH is still off.",
                         updatedAt: Self.at("2026-11-24", 9, 5), linkCount: 2)]
    }

    func wikiPage(id: String) async throws -> WikiPage {
        WikiPage(id: id, title: "Z13 notes", summary: "Runs the model. SSH is still off.",
                 facts: [.init(id: "f_1", date: "2026-11-24", text: "LM Studio is installed.", source: nil, setBy: .june)],
                 history: [], links: [.init(id: "pg_mac_mini", title: "Mac mini")], updatedAt: Self.at("2026-11-24", 9, 5))
    }

    func patchWikiPage(id: String, patch: WikiPatch) async throws -> WikiPage {
        try await wikiPage(id: id)
    }

    // MARK: Map

    func map() async throws -> MapResponse {
        await pause()
        let homeLab = Board(
            id: "board_home", title: "home lab", pebble: .sage, count: 3,
            items: [
                .init(pageId: "pg_z13", title: "Z13", subtitle: "Runs the model · 128 GB", status: .ok, x: 0, y: 0),
                .init(pageId: "pg_mac_mini", title: "Mac mini", subtitle: "Wi-Fi drops overnight", status: .warn, x: 1, y: 0.42),
                .init(pageId: "pg_server", title: "Home server", subtitle: "Always on · runs June", status: .ok, x: 0.09, y: 0.95,
                      image: Self.sampleRef("img_sample_sunrise", alt: "Morning light on the shelf"))
            ],
            links: [.init(from: "pg_z13", to: "pg_mac_mini"), .init(from: "pg_server", to: "pg_z13")],
            notes: [.init(text: "needs Ethernet!", x: 0.48, y: 0.72)])
        func empty(_ id: String, _ title: String, _ pebble: Pebble, _ count: Int) -> Board {
            Board(id: id, title: title, pebble: pebble, count: count, items: [], links: [], notes: [])
        }
        return MapResponse(boards: [homeLab, empty("board_promises", "promises", .clay, 3),
                                    empty("board_travel", "travel", .ochre, 4), empty("board_ideas", "ideas", .lilac, 9)])
    }

    func board(id: String) async throws -> Board {
        try await map().boards.first { $0.id == id } ?? Board(id: id, title: "", pebble: .sage, count: 0, items: [], links: [], notes: [])
    }

    // MARK: Learned

    func nights(limit: Int) async throws -> [Night] {
        await pause()
        return [
            Night(date: "2026-11-26", pebble: .sage, note: "I learned your Friday routine and stopped pinging you after 6 pm.",
                  changes: [.init(id: "chg_a1", kind: .habit, text: "No pings after 6 pm on Fridays.", undoLabel: "Undo")], score: nil),
            Night(date: "2026-11-27", pebble: .ochre, note: "I grouped your trip emails into one board on the map.",
                  changes: [.init(id: "chg_b1", kind: .wiki, text: "Trip emails now live on one board.", undoLabel: "Undo")], score: nil),
            Night(date: "2026-11-28", pebble: .lilac, note: "I noticed you skip weather cards, so I dropped them.",
                  changes: [.init(id: "chg_c1", kind: .habit, text: "Weather cards are off.", undoLabel: "Undo")], score: nil),
            Night(date: "2026-11-29", pebble: .clay, note: "I'll keep the morning brief short and send it before you open email.",
                  changes: [
                    .init(id: "chg_d1", kind: .habit, text: "You read email around 8. The brief now comes at 7:45.", undoLabel: "Undo"),
                    .init(id: "chg_d2", kind: .style, text: "You like short answers. Replies are shorter now.", undoLabel: "Undo"),
                    .init(id: "chg_d3", kind: .skill, text: "Z13 checkup. Checks the model server every morning.", undoLabel: "Remove"),
                    .init(id: "chg_d4", kind: .model, text: "Trained on the Z13. Test score 71 to 76.", undoLabel: "Roll back")],
                  score: .init(before: 71, after: 76, questions: 42)),
            Night(date: Self.todayKey, pebble: .mist, note: "Tonight I'll train on today's chats and check the new score.",
                  changes: [], score: nil)
        ]
    }

    func undoChange(id: String) async throws {
        await pause(200)
    }

    // MARK: Desk

    func agents() async throws -> [Agent] {
        [Agent(id: "agent_local", name: "June", model: "Z13", where: .local, ready: true),
         Agent(id: "agent_claude", name: "Claude", model: "Claude", where: .cloud, ready: true)]
    }

    func tasks() async throws -> [DeskTask] { [] }

    func createTask(_ request: CreateTaskRequest) async throws -> DeskTask {
        DeskTask(id: "task_1", title: request.title, agentId: request.agentId, status: .working, updatedAt: .now)
    }

    func taskEvents(id: String) -> AsyncThrowingStream<TaskEvent, Error> {
        AsyncThrowingStream { $0.finish() }
    }

    func decideApproval(taskId: String, approvalId: String, decision: ApprovalRequest.Decision) async throws {}
}
