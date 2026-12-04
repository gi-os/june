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

/// Keeps sample wiki pages in memory, so edits show until the app restarts.
private final class MockWikiStore: @unchecked Sendable {
    static let shared = MockWikiStore()
    private let lock = NSLock()
    private var pages: [String: WikiPage] = MockWikiStore.seed()

    func all() -> [WikiPage] { lock.lock(); defer { lock.unlock() }; return pages.values.sorted { $0.title < $1.title } }
    func get(_ id: String) -> WikiPage? { lock.lock(); defer { lock.unlock() }; return pages[id] }
    func update(_ id: String, _ change: (inout WikiPage) -> Void) -> WikiPage? {
        lock.lock(); defer { lock.unlock() }
        guard var page = pages[id] else { return nil }
        change(&page)
        pages[id] = page
        return page
    }

    private static func at(_ key: String, _ hour: Int, _ minute: Int = 0) -> Date {
        var c = DayKey.calendar.dateComponents([.year, .month, .day], from: DayKey.date(key) ?? .now)
        c.hour = hour
        c.minute = minute
        return DayKey.calendar.date(from: c) ?? .now
    }

    private static func seed() -> [String: WikiPage] {
        func src(_ kind: SourceRef.Kind, _ title: String) -> SourceRef {
            SourceRef(kind: kind, id: "src_\(kind.rawValue)_\(title)", title: title, at: nil)
        }
        let lilies = MockJuneAPI.sampleRef("img_sample_lilies", alt: "Water lilies on a pond")
        let sunrise = MockJuneAPI.sampleRef("img_sample_sunrise", alt: "Morning light on the shelf")
        let bridge = MockJuneAPI.sampleRef("img_sample_bridge", alt: "A footbridge over water")
        let sunset = MockJuneAPI.sampleRef("img_sample_sunset", alt: "The sun setting over the water")

        let macMini = WikiPage(
            id: "pg_mac_mini", title: "Mac mini",
            summary: "Sits on the shelf by the router. It dropped off Wi-Fi six times overnight, so Ethernet is the likely fix.",
            facts: [
                .init(id: "f_mm1", date: "2026-11-30", text: "Dropped off Wi-Fi six times overnight.", source: src(.note, "Router log"), setBy: .june),
                .init(id: "f_mm2", date: "2026-11-27", text: "Moved to the shelf by the router.", source: src(.photo, "Phone"), setBy: .you, image: sunrise),
                .init(id: "f_mm3", date: "2026-11-24", text: "Runs the voice model for calls.", source: src(.chat, "Chats"), setBy: .june),
                .init(id: "f_mm4", date: "2026-11-20", text: "Bought a short Ethernet cable.", source: src(.mail, "Order receipt"), setBy: .june)
            ],
            history: [.init(date: "2026-11-20", text: "Sits on the desk, connected over Wi-Fi.", replacedBy: "f_mm2")],
            links: [.init(id: "pg_gpu_box", title: "Model server"), .init(id: "pg_home_server", title: "Home server")],
            updatedAt: at("2026-11-30", 7, 40), images: [sunrise, lilies])

        let z13 = WikiPage(
            id: "pg_gpu_box", title: "Model server",
            summary: "The machine that runs the model. 128 GB of memory, with 96 GB given to the GPU.",
            facts: [
                .init(id: "f_z1", date: "2026-11-24", text: "LM Studio is installed.", source: src(.chat, "Chats"), setBy: .june),
                .init(id: "f_z2", date: "2026-11-24", text: "SSH is still off.", source: src(.note, "Model server notes"), setBy: .june),
                .init(id: "f_z3", date: "2026-11-23", text: "Gave the GPU 96 GB of memory.", source: nil, setBy: .you),
                .init(id: "f_z4", date: "2026-11-22", text: "Arrived with a cracked charger cable.", source: src(.photo, "Phone"), setBy: .june, image: bridge)
            ],
            history: [.init(date: "2026-11-22", text: "Waiting for delivery.", replacedBy: "f_z4")],
            links: [.init(id: "pg_gpu_setup", title: "Model server notes"), .init(id: "pg_mac_mini", title: "Mac mini")],
            updatedAt: at("2026-11-24", 9, 5), images: [bridge])

        let server = WikiPage(
            id: "pg_home_server", title: "Home server",
            summary: "Always on. Runs June and keeps your notes, photos and chats at home.",
            facts: [
                .init(id: "f_s1", date: "2026-11-29", text: "Up for 12 days without a restart.", source: src(.note, "Status"), setBy: .june),
                .init(id: "f_s2", date: "2026-11-25", text: "Nightly backup runs at 3 am.", source: nil, setBy: .you),
                .init(id: "f_s3", date: "2026-11-18", text: "Moved next to the router.", source: src(.photo, "Phone"), setBy: .june, image: sunset),
                .init(id: "f_s4", date: "2026-11-10", text: "Set up to start June on boot.", source: src(.chat, "Chats"), setBy: .june)
            ],
            history: [.init(date: "2026-11-10", text: "Started June by hand after each restart.", replacedBy: "f_s4")],
            links: [.init(id: "pg_gpu_box", title: "Model server"), .init(id: "pg_mac_mini", title: "Mac mini")],
            updatedAt: at("2026-11-29", 22, 0), images: [sunset, sunrise])

        let setup = WikiPage(
            id: "pg_gpu_setup", title: "Model server notes",
            summary: "Steps to get the model server ready. Install the model app, share memory with the GPU, then turn on SSH.",
            facts: [
                .init(id: "f_n1", date: "2026-11-24", text: "SSH was off and its address had changed.", source: src(.chat, "Chats"), setBy: .june),
                .init(id: "f_n2", date: "2026-11-24", text: "Next step: reserve its address on the router.", source: nil, setBy: .you),
                .init(id: "f_n3", date: "2026-11-23", text: "LM Studio installed and tested.", source: src(.note, "Setup list"), setBy: .june),
                .init(id: "f_n4", date: "2026-11-23", text: "Screenshot of the memory setting.", source: src(.photo, "Phone"), setBy: .june, image: lilies)
            ],
            history: [.init(date: "2026-11-23", text: "SSH on, address 1 of 2.", replacedBy: "f_n1")],
            links: [.init(id: "pg_gpu_box", title: "Model server"), .init(id: "pg_home_server", title: "Home server")],
            updatedAt: at("2026-11-24", 9, 5), images: [lilies])

        return Dictionary(uniqueKeysWithValues: ([macMini, z13, server, setup] + MockJuneAPI.samplePlacePages).map { ($0.id, $0) })
    }
}

/// Invented sample data matching the design mockups. Nothing here is real.
struct MockJuneAPI: JuneAPI {
    static let todayKey = "2026-11-30"
    var history: [Message]? = nil
    /// The sample server has no cloud model: no Claude in its model list, and no Claude agent. By default it has one,
    /// as a server with a model at home and Claude ready as an agent does. `-JuneHomeOnly YES` turns it on for UI tests.
    var homeOnly = LaunchFlags.bool("JuneHomeOnly")
    /// The server is off: Today, a day, the chat history, the map and the nights fail as a stopped server does. Tests
    /// set it; `-JuneServerOff YES` turns it on for screenshots and UI tests.
    var offline = LaunchFlags.bool("JuneServerOff")
    private func checkOnline() async throws { if offline { throw URLError(.cannotConnectToHost) } }
    var draftState: MockState = .shared
    /// Connecting a connector opens a sign-in page and waits for it, as a real server does. Off in sample mode, where a
    /// connector is connected at once; tests of the sign-in turn it on.
    var signInPages = false
    /// A sign-in that finishes leaves the connector waiting for the owner's yes, as 0.10 does for a new connector.
    var waitsForApproval = false
    var pushState: MockPushState = .shared
    /// The sample apps (contract 0.9). Each sample server starts with its own.
    var sampleApps = MockApps()

    static func at(_ key: String, _ hour: Int, _ minute: Int = 0) -> Date {
        var c = DayKey.calendar.dateComponents([.year, .month, .day], from: DayKey.date(key) ?? .now)
        c.hour = hour
        c.minute = minute
        return DayKey.calendar.date(from: c) ?? .now
    }

    private func pause(_ ms: UInt64 = 120) async {
        try? await Task.sleep(nanoseconds: ms * 1_000_000)
    }

    // MARK: Pairing and status

    func pair(code: String, deviceName: String, keys: DeviceKeys?) async throws -> PairResponse {
        await pause(300)
        return PairResponse(token: "sample-token", deviceId: "dev_sample", scope: "app", canApprove: true)
    }

    func revokeDevice() async throws {}

    func status() async throws -> ServerStatus {
        ServerStatus(version: "0.1.0",
                     brain: Self.cloudBrainDemo ? .init(where: .cloud, model: "claude-opus-5-5") : .init(where: .local, model: "local-model"),
                     machines: [.init(role: .gpu, online: true, detail: "Model server, ready"),
                                .init(role: .server, online: true, detail: "Home server, up 12 days"),
                                .init(role: .mac, online: false, detail: "Mac mini, offline")],
                     models: [.init(id: "local-model", where: .local, ready: true)]
                            + (homeOnly ? [] : [.init(id: "Claude", where: .cloud, ready: true)]))
    }

    // MARK: Images

    /// Sample image ids and the bundled asset behind each.
    private static let sampleAssets = ["img_sample_lilies": "WaterLilies", "img_sample_sunrise": "Sunrise",
                                       "img_sample_bridge": "Footbridge", "img_sample_sunset": "SettingSun"]

    /// The picture bundled with the app for a sample image id, if there is one. Used in every mode,
    /// so sample cards still on screen while switching to a server never ask that server for them.
    static func bundledImage(_ id: String) -> UIImage? {
        sampleAssets[id].flatMap { UIImage(named: $0) }
    }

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
        try await checkOnline()
        return TodayResponse(
            date: Self.todayKey,
            greeting: Greeting.text(),
            summary: "a few things worth your time",
            cards: MockState.shared.allCards())
    }

    func feedback(targetType: FeedbackRequest.TargetType, targetId: String, rating: Rating?) async throws {
        await pause(60)
    }

    // MARK: Days

    func day(_ date: String) async throws -> DayPage {
        await pause()
        try await checkOnline()
        guard date == Self.todayKey else {
            return DayPage(date: date, weekday: DayKey.weekdayWide(date), moon: .waning,
                           entries: [.init(time: "07:45", text: "Morning brief, 3 cards", source: nil, ink: .clay),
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
                .init(time: "07:45", text: "Morning brief, 3 cards", source: src(.message, "June"), ink: .clay),
                .init(time: "09:10", text: "Inbox, replied to 4", source: src(.mail, "Mail"), ink: .clay),
                .init(time: "13:00", text: "Lunch walk, 2.4 km", source: src(.photo, "Phone"), ink: .sage),
                .init(time: "16:20", text: "Learned how local models train", source: src(.chat, "Chats"), ink: .ochre),
                .init(time: "18:40", text: "Picked Monet for June", source: src(.chat, "Chats"), ink: .lilac),
                .init(time: "22:15", text: "Designed four screens", source: src(.chat, "Chats"), ink: .clay)
            ],
            next: [.init(time: "19:00", text: "Turn on SSH on the model server")],
            mood: .init(label: "Curious", pebble: .ochre),
            note: "You spent the day dreaming up a home for me. Sleep early, the model server can wait.",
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

    func chatMessages(before: String?, limit: Int, thread: String?) async throws -> [Message] {
        await pause()
        try await checkOnline()
        if let thread, thread != "main" {
            let all = MockThreadsState.shared.history(thread)
            let end = before.flatMap { id in all.firstIndex { $0.id == id } } ?? all.endIndex
            return Array(all[..<end].suffix(limit))
        }
        let tue = "2026-11-24", mon = Self.todayKey
        let sample = [
            Message(id: "msg_1", role: .june, text: "So the model server runs the model, and the Mac mini goes on the shelf by the router.",
                    createdAt: Self.at("2026-11-23", 21, 10), memory: [], tools: [], skills: [], model: "local-model"),
            Message(id: "msg_2", role: .you, text: "Where did I leave the model server setup?",
                    createdAt: Self.at(tue, 9, 2), memory: [], tools: [], skills: [], model: nil),
            Message(id: "msg_3", role: .june, text: "Last Tuesday. SSH was off and its address had changed. I saved the steps.",
                    createdAt: Self.at(tue, 9, 3),
                    memory: [MemoryRef(pageId: "pg_gpu_setup", title: "Model server notes", date: tue)],
                    tools: [.init(summary: "checked the model server"), .init(summary: "read your notes")],
                    skills: [], model: "local-model"),
            Message(id: "msg_4", role: .you, text: "Can you turn SSH on tonight?",
                    createdAt: Self.at(mon, 8, 30), memory: [], tools: [], skills: [], model: nil),
            Message(id: "msg_5", role: .june, text: "I can't reach the model server until SSH is on. I'll remind you at 7 pm with the steps.",
                    createdAt: Self.at(mon, 8, 31), memory: [], tools: [],
                    skills: [.init(name: "Model server checkup", event: .new)], model: "local-model"),
            Message(id: "msg_6", role: .you, text: "Save this one for the living room",
                    createdAt: Self.at(mon, 9, 20), memory: [], tools: [], skills: [], model: nil,
                    images: [Self.sampleRef("img_sample_lilies", alt: "Postcard of a pond with water lilies")]),
            Message(id: "msg_7", role: .june, text: "Saved it to your Ideas board.",
                    createdAt: Self.at(mon, 9, 20), memory: [], tools: [], skills: [], model: "local-model")
        ] + MockState.shared.saidByHerself()
        let messages = history ?? (Self.checkInDemo ? Self.withCheckIn(sample) : sample)
        let end = before.flatMap { id in messages.firstIndex { $0.id == id } } ?? messages.endIndex
        return messages[..<end].suffix(limit).map { message in
            var m = message
            // Only the sample chat has threads; a history a test hands in is returned as it is.
            if history == nil { m.threads = MockThreadsState.shared.links(forMessage: m.id) }
            return m
        }
    }

    /// `-JuneCheckIn YES` adds a morning check-in to Today and puts it behind a long conversation,
    /// so its Reply has to page back through the chat (for UI tests).
    static let checkInDemo = LaunchFlags.bool("JuneCheckIn")
    /// `-JuneCloudBrain YES`: the sample server answers as a Claude server, for screenshots and UI tests.
    static let cloudBrainDemo = LaunchFlags.bool("JuneCloudBrain")
    static let checkInMessage = Message(id: "msg_checkin_morning", role: .june,
                                        text: "The model server is still offline. Want the SSH steps before tonight?",
                                        createdAt: at(todayKey, 7, 45), memory: [], tools: [], skills: [], model: "local-model")

    /// The sample chat with the check-in before today's messages, then a packing list long enough to fill
    /// more than one page.
    private static func withCheckIn(_ sample: [Message]) -> [Message] {
        let start = at(todayKey, 7, 50)
        let list = (0..<60).map { index in
            let you = index.isMultiple(of: 2)
            return Message(id: "msg_list_\(index)", role: you ? .you : .june,
                           text: you ? "Add item \(index / 2 + 1) to the packing list" : "Added it.",
                           createdAt: start.addingTimeInterval(Double(index * 30)),
                           memory: [], tools: [], skills: [], model: you ? nil : "local-model")
        }
        let earlier = sample.filter { $0.createdAt < checkInMessage.createdAt }
        let later = sample.filter { $0.createdAt >= checkInMessage.createdAt }
        return earlier + [checkInMessage] + list + later
    }

    func sendMessage(text: String, agent: SendMessageRequest.Agent?, images: [String], thread: String?) -> AsyncThrowingStream<ChatEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                // One reply at a time per thread; a message that arrives meanwhile waits its turn.
                let lane = thread ?? "main"
                let mine = "msg_\(UUID().uuidString.prefix(8))"
                let place = MockThreadsState.shared.enter(lane: lane, id: mine, text: text)
                if place > 0 {
                    continuation.yield(.queued(id: mine, position: place))
                    var last = place
                    while !Task.isCancelled {
                        switch MockThreadsState.shared.turn(lane: lane, id: mine) {
                        case .now: break
                        case .gone: continuation.finish(); return
                        case .wait:
                            if let now = MockThreadsState.shared.position(lane: lane, id: mine), now != last {
                                last = now
                                continuation.yield(.queued(id: mine, position: now))
                            }
                            try? await Task.sleep(nanoseconds: 100_000_000)
                            continue
                        }
                        break
                    }
                }
                defer { MockThreadsState.shared.finish(lane: lane, id: mine) }
                if let thread, thread != "main" {
                    MockThreadsState.shared.keep(Message(id: mine, role: .you, text: text, createdAt: .now, memory: [], tools: [],
                                                         skills: [], model: nil, thread: thread), in: thread)
                }
                // The model cannot answer after the server took the message (`[boom]`), or the stream drops before it opens
                // (`[drop]`), for tests.
                if text.hasPrefix("[boom]") {
                    continuation.yield(.accepted)
                    continuation.yield(.error(code: "unavailable", message: "Could not reach the model server."))
                    continuation.finish()
                    return
                }
                if text.hasPrefix("[drop]") {
                    continuation.finish(throwing: URLError(.networkConnectionLost))
                    return
                }
                // A reply that stops in the middle, as when the server is stopped (`[cutoff]`, for tests).
                if text.hasPrefix("[cutoff]") {
                    continuation.yield(.delta("Taking my time with this one. First I look at"))
                    continuation.finish()
                    return
                }
                let lower = text.lowercased()
                let searching = lower.contains("search the web")
                let ordering = lower.contains("latte")
                var reply: String
                var cloud = agent == .claude
                var sources: [SourceRef]?
                let web = SourceRef(kind: .web, id: "src_web_1", title: "Home lab networking guide", at: nil,
                                    url: "https://example.com/home-lab-networking")
                if !images.isEmpty { reply = "Got the photo. I'll keep it with your notes." }
                else if text.hasPrefix("/remember") { reply = "Saved. I'll keep that in mind." }
                else if text.hasPrefix("/brief") { reply = "Three things today: the Mac mini Wi-Fi, an invoice reply, and last night's training." }
                else if text.hasPrefix("/map") { reply = "Opening your map. Home lab has one warning." }
                else if ordering { reply = "I can order that. Check the details and approve it." }
                else if searching { reply = "Ethernet is the steadier choice for the Mac mini. Wi-Fi drops are common on that shelf." }
                else { reply = "Got it. I'll look into that and tell you what I find."; sources = [web] }
                try? await Task.sleep(nanoseconds: 350_000_000)
                if searching && agent != .local {
                    let consent = Consent(id: "consent_\(UUID().uuidString.prefix(8))", agent: "Claude",
                                          reason: "Searching the web sends your question to Claude.",
                                          shares: ["Your question"])
                    continuation.yield(.consent(consent))
                    // Wait for the answer; no answer within 2 minutes means no, as on the real server.
                    var answer: Bool?
                    for _ in 0..<1200 where answer == nil && !Task.isCancelled {
                        try? await Task.sleep(nanoseconds: 100_000_000)
                        answer = MockState.shared.consentAnswer(consent.id)
                    }
                    MockState.shared.clearConsent(consent.id)
                    cloud = answer == true
                    if cloud { sources = [web] }
                    else { reply = "I kept this on the home server, so I can't search the web. Ethernet is usually the steadier choice." }
                }
                continuation.yield(.tool("read your notes"))
                for (i, word) in reply.split(separator: " ").enumerated() {
                    if Task.isCancelled { break }
                    // A steer note is read before the next step, and shows in the reply.
                    for note in MockThreadsState.shared.takeNotes(lane: lane) {
                        continuation.yield(.steer(note))
                        reply += " (You asked: \(note.text).)"
                    }
                    continuation.yield(.delta(i == 0 ? String(word) : " " + word))
                    try? await Task.sleep(nanoseconds: 60_000_000)
                }
                var proposals: [Proposal]?
                if ordering, let latte = MockState.shared.proposal("prop_latte") {
                    MockState.shared.raisedInChat(latte.id)
                    continuation.yield(.proposal(latte))
                    proposals = [latte]
                }
                var message = Message(id: "msg_\(UUID().uuidString.prefix(8))", role: .june, text: reply,
                                      createdAt: .now, memory: [], tools: [.init(summary: "read your notes")],
                                      skills: [], model: cloud ? "Claude" : "local-model")
                message.where = cloud ? .cloud : .local
                message.sources = sources
                message.proposals = proposals
                if let thread, thread != "main" {
                    message.thread = thread
                    MockThreadsState.shared.keep(message, in: thread)
                }
                continuation.yield(.done(message))
                continuation.finish()
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    // MARK: Wiki

    func wikiPages(query: String?, limit: Int) async throws -> [WikiPageSummary] {
        await pause()
        let q = (query ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        return MockWikiStore.shared.all()
            .filter { q.isEmpty || $0.title.localizedCaseInsensitiveContains(q) || $0.summary.localizedCaseInsensitiveContains(q) }
            .prefix(limit)
            .map { WikiPageSummary(id: $0.id, title: $0.title, summary: $0.summary,
                                   updatedAt: $0.updatedAt, linkCount: $0.links.count) }
    }

    func wikiPage(id: String) async throws -> WikiPage {
        await pause()
        guard let page = MockWikiStore.shared.get(id) else { throw Self.pageNotFound }
        return page
    }

    private static let pageNotFound = JuneAPIError.server(status: 404, code: "not_found", message: "Page not found")

    func patchWikiPage(id: String, patch: WikiPatch) async throws -> WikiPage {
        await pause(200)
        let page = MockWikiStore.shared.update(id) { page in
            if let summary = patch.summary { page.summary = summary }
            if let remove = patch.removeFactIds { page.facts.removeAll { remove.contains($0.id) } }
            for new in patch.addFacts ?? [] {
                let image = new.imageId.map { Self.sampleRef($0, alt: nil) }
                page.facts.insert(.init(id: "f_\(UUID().uuidString.prefix(8).lowercased())",
                                        date: new.date ?? Self.todayKey, text: new.text,
                                        source: nil, setBy: .you, image: image), at: 0)
            }
            if let remove = patch.removeImageIds {
                page.images = (page.images ?? []).filter { !remove.contains($0.id) }
            }
            if let add = patch.addImageIds {
                // Uploaded photos keep their size in the sample store; known ones come from the assets.
                var images = page.images ?? []
                for id in add where !images.contains(where: { $0.id == id }) {
                    images.append(Self.sampleRef(id, alt: nil))
                }
                page.images = images
            }
            page.updatedAt = .now
        }
        guard let page else { throw Self.pageNotFound }
        return page
    }

    // MARK: Map

    func map() async throws -> MapResponse {
        try await checkOnline()
        await pause()
        let homeLab = Board(
            id: "board_home", title: "home lab", pebble: .sage, count: 3,
            items: [
                .init(pageId: "pg_gpu_box", title: "Model server", subtitle: "Runs the model · 128 GB", status: .ok, x: 0, y: 0),
                .init(pageId: "pg_mac_mini", title: "Mac mini", subtitle: "Wi-Fi drops overnight", status: .warn, x: 1, y: 0.42),
                .init(pageId: "pg_home_server", title: "Home server", subtitle: "Always on · runs June", status: .ok, x: 0.09, y: 0.95,
                      image: Self.sampleRef("img_sample_sunrise", alt: "Morning light on the shelf"))
            ],
            links: [.init(from: "pg_gpu_box", to: "pg_mac_mini"), .init(from: "pg_home_server", to: "pg_gpu_box")],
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
        try await checkOnline()
        return [
            Night(date: "2026-11-26", pebble: .sage, note: "I learned your Friday routine and stopped pinging you after 6 pm.",
                  changes: [.init(id: "chg_a1", kind: .habit, text: "No pings after 6 pm on Fridays.", undoLabel: "Undo")], score: nil),
            Night(date: "2026-11-27", pebble: .ochre, note: "I grouped your trip emails into one board on the map.",
                  changes: [.init(id: "chg_b1", kind: .wiki, text: "Trip emails now live on one board.", undoLabel: "Undo")], score: nil),
            Night(date: "2026-11-28", pebble: .lilac, note: "I noticed you skip weather cards, so I dropped them.",
                  changes: [.init(id: "chg_c1", kind: .habit, text: "Weather cards are off.", undoLabel: "Undo")], score: nil,
                  voice: .init(checked: 86, flagged: 0, rewritten: 0)),
            Night(date: "2026-11-29", pebble: .clay, note: "I'll keep the morning brief short and send it before you open email.",
                  changes: [
                    .init(id: "chg_d1", kind: .habit, text: "You read email around 8. The brief now comes at 7:45.", undoLabel: "Undo"),
                    .init(id: "chg_d2", kind: .style, text: "You like short answers. Replies are shorter now.", undoLabel: "Undo"),
                    .init(id: "chg_d3", kind: .skill, text: "Model server checkup. Checks it every morning.", undoLabel: "Remove"),
                    .init(id: "chg_d4", kind: .model, text: "Trained on the model server. Test score 71 to 76.", undoLabel: "Roll back")],
                  score: .init(before: 71, after: 76, questions: 42),
                  voice: .init(checked: 120, flagged: 3, rewritten: 3, testFlagged: 1, testQuestions: 20),
                  draftEditScore: .init(percent: 12, drafts: 3)),
            Night(date: Self.todayKey, pebble: .mist, note: "Tonight I'll train on today's chats and check the new score.",
                  changes: [], score: nil,
                  signals: .init(edits: 12, ratings: 5, chats: 40, approvals: 3))
        ]
    }

    func undoChange(id: String) async throws {
        await pause(200)
    }

    // MARK: Desk

    func agents() async throws -> [Agent] {
        [Agent(id: "agent_local", name: "June", model: "local-model", where: .local, ready: true)]
            + (homeOnly ? [] : [Agent(id: "agent_claude", name: "Claude", model: "Claude", where: .cloud, ready: true)])
    }

    func tasks() async throws -> [DeskTask] { MockTaskStore.shared.all() }

    func createTask(_ request: CreateTaskRequest) async throws -> DeskTask {
        MockTaskStore.shared.add(title: request.title, agentId: request.agentId)
    }

    /// A short scripted run: two steps, one approval, a change and a reply. Tasks made before this
    /// launch replay it at once.
    func taskEvents(id: String) -> AsyncThrowingStream<TaskEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                let store = MockTaskStore.shared
                let fast = store.isSeed(id)
                func pause(_ ms: UInt64) async { if !fast { try? await Task.sleep(nanoseconds: ms * 1_000_000) } }
                func emit(_ e: TaskEvent) { continuation.yield(e) }
                if id == "task_waiting" {
                    // Parked: it plays what it did, then waits for you in the browser until the morning.
                    emit(.step("Opened the booking page"))
                    emit(.step("The site is checking for a person"))
                    emit(.status(.needsYou, waitingFor: "browser", until: MockJuneAPI.at("2026-12-01", 8, 0)))
                    continuation.finish()
                    return
                }
                await pause(500)
                emit(.step("Read your notes about the task"))
                await pause(900)
                emit(.step("Looked for what needs to change"))
                await pause(900)
                emit(.approval(id: "ap_1", title: "Move 12 photos to the Ideas album",
                               command: "photos move --from Camera Roll --to Ideas --count 12",
                               explain: "These 12 photos match your notes about the living room. Nothing is deleted."))
                store.setStatus(id, .needsYou)
                emit(.status(.needsYou))
                var decision = store.decision(id)
                while decision == nil && !Task.isCancelled {
                    try? await Task.sleep(nanoseconds: 300_000_000)
                    decision = store.decision(id)
                }
                if Task.isCancelled { return }
                store.setStatus(id, .working)
                emit(.status(.working))
                await pause(700)
                if decision == .approve {
                    emit(.step("Moved the photos"))
                    emit(.change(label: "Ideas album", before: "31 photos", after: "43 photos"))
                    emit(.message(Message(id: "msg_task_\(id)", role: .june,
                                          text: "Done. I moved 12 photos to your Ideas album.",
                                          createdAt: .now, memory: [], tools: [], skills: [], model: "local-model")))
                    store.setStatus(id, .done)
                    emit(.status(.done))
                } else {
                    emit(.message(Message(id: "msg_task_\(id)", role: .june,
                                          text: "Okay, I left your photos where they are.",
                                          createdAt: .now, memory: [], tools: [], skills: [], model: "local-model")))
                    store.setStatus(id, .done)
                    emit(.status(.done))
                }
                continuation.finish()
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    func decideApproval(taskId: String, approvalId: String, decision: ApprovalRequest.Decision) async throws {
        MockTaskStore.shared.decide(taskId, decision)
    }
}

/// Keeps sample Desk tasks and the answers you gave in memory.
private final class MockTaskStore: @unchecked Sendable {
    static let shared = MockTaskStore()
    private let lock = NSLock()
    private var tasks: [DeskTask] = [
        DeskTask(id: "task_seed", title: "Sort the camera roll", agentId: "agent_local", status: .done,
                 updatedAt: MockJuneAPI.at(MockJuneAPI.todayKey, 7, 40)),
        // Parked in June's browser on a person check, until tomorrow morning.
        DeskTask(id: "task_waiting", title: "Book a table for Friday", agentId: "agent_local", status: .needsYou,
                 updatedAt: MockJuneAPI.at(MockJuneAPI.todayKey, 7, 55),
                 waitingFor: "browser", until: MockJuneAPI.at("2026-12-01", 8, 0))
    ]
    private var decisions: [String: ApprovalRequest.Decision] = ["task_seed": .approve]
    private var counter = 1

    func all() -> [DeskTask] { lock.lock(); defer { lock.unlock() }; return tasks.sorted { $0.updatedAt > $1.updatedAt } }
    func isSeed(_ id: String) -> Bool { id == "task_seed" }
    func decision(_ id: String) -> ApprovalRequest.Decision? { lock.lock(); defer { lock.unlock() }; return decisions[id] }
    func decide(_ id: String, _ d: ApprovalRequest.Decision) { lock.lock(); decisions[id] = d; lock.unlock() }
    func setStatus(_ id: String, _ status: DeskTask.Status) {
        lock.lock(); defer { lock.unlock() }
        if let i = tasks.firstIndex(where: { $0.id == id }) { tasks[i].status = status; tasks[i].updatedAt = .now }
    }
    func add(title: String, agentId: String) -> DeskTask {
        lock.lock(); defer { lock.unlock() }
        counter += 1
        let t = DeskTask(id: "task_\(counter)", title: title, agentId: agentId, status: .working, updatedAt: .now)
        tasks.append(t)
        return t
    }
}
