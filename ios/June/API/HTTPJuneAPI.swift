import Foundation

/// Talks to the real server: URLSession, bearer token, snake_case JSON.
struct HTTPJuneAPI: JuneAPI {
    let baseURL: URL          // already includes /v1
    let token: String?
    private let session: URLSession
    /// Called when the server answers `unauthorized` to a request that carried this token.
    let onUnauthorized: (@Sendable () -> Void)?

    /// Like `URLSession.shared`, but a redirect can't take a request to plain http across a network.
    static let defaultSession = URLSession(configuration: .default, delegate: SecureRedirects.shared, delegateQueue: nil)

    /// Chat and task streams can stay silent a long time while a local model loads or thinks.
    static let streamTimeout: TimeInterval = 300

    init(serverAddress: String, token: String?, session: URLSession = Self.defaultSession,
         onUnauthorized: (@Sendable () -> Void)? = nil) throws {
        let text = Self.normalizedAddress(serverAddress)
        guard !text.isEmpty, let root = URL(string: text), let host = root.host(), !host.isEmpty else {
            throw JuneAPIError.notConfigured
        }
        // Plain http only over Tailscale or to this phone itself, never across a network.
        if root.scheme?.lowercased() == "http", !ServerAddress.allowsPlainHTTP(host: host) { throw JuneAPIError.insecureAddress }
        if root.scheme?.lowercased() != "http", root.scheme?.lowercased() != "https" { throw JuneAPIError.notConfigured }
        guard let url = URL(string: text + "/v1") else { throw JuneAPIError.notConfigured }
        self.baseURL = url
        self.token = token
        self.session = session
        self.onUnauthorized = onUnauthorized
    }

    /// One spelling per server: trimmed, scheme added (https, or http for Tailscale and this phone, if none), scheme and host lowercased,
    /// no trailing slash or /v1. The path keeps its case, since servers and proxies treat it as case-sensitive.
    static func normalizedAddress(_ address: String) -> String {
        var text = address.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return "" }
        if !text.contains("://") {
            // No scheme typed: plain http only where it is allowed (Tailscale, this phone), https everywhere else.
            let host = URLComponents(string: "http://" + text)?.host
            text = (host.map(ServerAddress.allowsPlainHTTP(host:)) ?? false ? "http://" : "https://") + text
        }
        guard var comps = URLComponents(string: text) else { return text }
        comps.scheme = comps.scheme?.lowercased()
        comps.host = comps.host?.lowercased()
        var path = comps.path
        while path.hasSuffix("/") { path.removeLast() }
        if path.lowercased().hasSuffix("/v1") { path.removeLast(3) }
        while path.hasSuffix("/") { path.removeLast() }
        comps.path = path
        comps.query = nil
        comps.fragment = nil
        return comps.string ?? text
    }

    /// See `ServerAddress.allowsPlainHTTP(host:)`.
    static func allowsPlainHTTP(host: String) -> Bool { ServerAddress.allowsPlainHTTP(host: host) }

    // MARK: Plumbing

    func makeRequest(_ method: String, _ path: String, query: [URLQueryItem] = [],
                             body: (any Encodable & Sendable)? = nil, authorized: Bool = true,
                             sse: Bool = false) throws -> URLRequest {
        guard var comps = URLComponents(url: baseURL.appendingPathComponent(path), resolvingAgainstBaseURL: false) else {
            throw JuneAPIError.badResponse
        }
        let items = query.filter { $0.value != nil }
        if !items.isEmpty { comps.queryItems = items }
        guard let url = comps.url else { throw JuneAPIError.badResponse }
        var req = URLRequest(url: url)
        req.httpMethod = method
        if authorized {
            guard let token else { throw JuneAPIError.notPaired }
            req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        }
        if sse {
            req.setValue("text/event-stream", forHTTPHeaderField: "Accept")
            req.timeoutInterval = Self.streamTimeout
        }
        if let body {
            req.httpBody = try JuneCoding.makeEncoder().encode(body)
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        return req
    }

    /// What to say for an answer that is not June's JSON: a 404 from a proxy, a 502 from a gateway in front of the server.
    static func unreadableMessage(status: Int) -> String {
        status >= 500 ? "The server had a problem. Try again in a moment."
                      : "Could not reach the server. Check that it is running, then try again."
    }

    /// The error for a non-2xx answer: the server's `{"error": {...}}` when it sent one.
    /// An `unauthorized` answer to a request with a token also tells the app to drop that token.
    private func failure(status: Int, data: Data) -> JuneAPIError {
        let error: JuneAPIError
        if let body = try? JuneCoding.makeDecoder().decode(APIErrorBody.self, from: data) {
            if status == 422, let field = body.error.field, !field.isEmpty {
                error = .invalid(field: field, message: body.error.message)
            } else {
                error = .server(status: status, code: body.error.code, message: body.error.message)
            }
        } else {
            error = .server(status: status, code: "http_\(status)", message: Self.unreadableMessage(status: status))
        }
        if token != nil, status == 401, error.isUnauthorized { onUnauthorized?() }
        return error
    }

    private func check(_ response: URLResponse, data: Data) throws {
        guard let http = response as? HTTPURLResponse else { throw JuneAPIError.badResponse }
        guard (200..<300).contains(http.statusCode) else { throw failure(status: http.statusCode, data: data) }
    }

    func send<T: Decodable>(_ type: T.Type, _ req: URLRequest) async throws -> T {
        let (data, response) = try await session.data(for: req)
        try check(response, data: data)
        return try JuneCoding.makeDecoder().decode(T.self, from: data)
    }

    func sendEmpty(_ req: URLRequest) async throws {
        let (data, response) = try await session.data(for: req)
        try check(response, data: data)
    }

    /// Simple SSE reader. `AsyncBytes.lines` drops blank lines, so events are
    /// emitted when their `data:` line arrives, tagged with the last `event:` name.
    /// `announceAccepted` yields an `accepted` event as soon as the response has a success status, before any line is read.
    private func events(_ req: URLRequest, announceAccepted: Bool = false) -> AsyncThrowingStream<(name: String, data: Data), Error> {
        let session = self.session
        return AsyncThrowingStream { [self] continuation in
            let task = Task {
                do {
                    let (bytes, response) = try await session.bytes(for: req)
                    if let http = response as? HTTPURLResponse, !(200..<300).contains(http.statusCode) {
                        var body = Data()
                        for try await byte in bytes {
                            body.append(byte)
                            if body.count >= 16_384 { break }
                        }
                        throw failure(status: http.statusCode, data: body)
                    }
                    if announceAccepted { continuation.yield(("accepted", Data())) }
                    var name = "message"
                    for try await line in bytes.lines {
                        if line.hasPrefix("event:") {
                            name = line.dropFirst(6).trimmingCharacters(in: .whitespaces)
                        } else if line.hasPrefix("data:") {
                            let payload = line.dropFirst(5).trimmingCharacters(in: .whitespaces)
                            continuation.yield((name, Data(payload.utf8)))
                            name = "message"
                        }
                    }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    // MARK: Pairing and status

    func pair(code: String, deviceName: String, keys: DeviceKeys?) async throws -> PairResponse {
        let req = try makeRequest("POST", "pair", body: PairRequest(code: code, deviceName: deviceName, keys: keys),
                                  authorized: false)
        return try await send(PairResponse.self, req)
    }

    func revokeDevice() async throws {
        try await sendEmpty(makeRequest("DELETE", "pair"))   // 204
    }

    func status() async throws -> ServerStatus {
        try await send(ServerStatus.self, makeRequest("GET", "status"))
    }

    // MARK: Images

    func uploadImage(_ data: Data, contentType: String) async throws -> ImageRef {
        var req = try makeRequest("POST", "uploads")
        req.httpBody = data
        req.setValue(contentType, forHTTPHeaderField: "Content-Type")
        return try await send(ImageRef.self, req)
    }

    func imageData(id: String, size: ImageSize) async throws -> Data {
        let req = try makeRequest("GET", "uploads/\(id)", query: [.init(name: "size", value: size.rawValue)])
        let (data, response) = try await session.data(for: req)
        try check(response, data: data)
        return data
    }

    // MARK: Today

    func today() async throws -> TodayResponse {
        try await send(TodayResponse.self, makeRequest("GET", "today"))
    }

    func feedback(targetType: FeedbackRequest.TargetType, targetId: String, rating: Rating?) async throws {
        try await sendEmpty(makeRequest("POST", "feedback",
                                        body: FeedbackRequest(targetType: targetType, targetId: targetId, rating: rating)))
    }

    // MARK: Days

    func day(_ date: String) async throws -> DayPage {
        try await send(DayPage.self, makeRequest("GET", "days/\(date)"))
    }

    func days(from: String, to: String) async throws -> [DaySummary] {
        try await send([DaySummary].self, makeRequest("GET", "days",
            query: [.init(name: "from", value: from), .init(name: "to", value: to)]))
    }

    // MARK: Chat

    func chatMessages(before: String?, limit: Int, thread: String?) async throws -> [Message] {
        try await send([Message].self, makeRequest("GET", "chat/messages",
            query: [.init(name: "before", value: before), .init(name: "limit", value: String(limit)),
                    .init(name: "thread", value: thread)]))
    }

    func sendMessage(text: String, agent: SendMessageRequest.Agent?, images: [String], thread: String?) -> AsyncThrowingStream<ChatEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    let req = try makeRequest("POST", "chat/messages",
                                              body: SendMessageRequest(text: text, agent: agent ?? .auto,
                                                                       images: images.isEmpty ? nil : images, thread: thread), sse: true)
                    let decoder = JuneCoding.makeDecoder()
                    for try await (name, data) in events(req, announceAccepted: true) {
                        if let event = Self.chatEvent(name: name, data: data, decoder: decoder) {
                            continuation.yield(event)
                        }
                    }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    private static func chatEvent(name: String, data: Data, decoder: JSONDecoder) -> ChatEvent? {
        struct Text: Decodable { var text: String }
        struct Summary: Decodable { var summary: String }
        struct Skill: Decodable { var name: String; var event: Message.Skill.Event }
        struct Failure: Decodable { var code: String; var message: String }
        struct Queued: Decodable { var id: String; var position: Int }
        switch name {
        case "accepted": return .accepted
        case "delta": return (try? decoder.decode(Text.self, from: data)).map { .delta($0.text) }
        case "memory": return (try? decoder.decode(MemoryRef.self, from: data)).map { .memory($0) }
        case "tool": return (try? decoder.decode(Summary.self, from: data)).map { .tool($0.summary) }
        case "skill": return (try? decoder.decode(Skill.self, from: data)).map { .skill(name: $0.name, event: $0.event) }
        case "proposal": return (try? decoder.decode(Proposal.self, from: data)).map { .proposal($0) }
        case "consent": return (try? decoder.decode(Consent.self, from: data)).map { .consent($0) }
        case "queued": return (try? decoder.decode(Queued.self, from: data)).map { .queued(id: $0.id, position: $0.position) }
        case "steer": return (try? decoder.decode(Steer.self, from: data)).map { .steer($0) }
        case "done": return (try? decoder.decode(Message.self, from: data)).map { .done($0) }
        case "error": return (try? decoder.decode(Failure.self, from: data)).map { .error(code: $0.code, message: $0.message) }
        default: return nil
        }
    }

    // MARK: Wiki

    func wikiPages(query: String?, limit: Int) async throws -> [WikiPageSummary] {
        try await send([WikiPageSummary].self, makeRequest("GET", "wiki/pages",
            query: [.init(name: "query", value: query), .init(name: "limit", value: String(limit))]))
    }

    func wikiPage(id: String) async throws -> WikiPage {
        try await send(WikiPage.self, makeRequest("GET", "wiki/pages/\(id)"))
    }

    func patchWikiPage(id: String, patch: WikiPatch) async throws -> WikiPage {
        try await send(WikiPage.self, makeRequest("PATCH", "wiki/pages/\(id)", body: patch))
    }

    // MARK: Map

    func map() async throws -> MapResponse {
        try await send(MapResponse.self, makeRequest("GET", "map"))
    }

    func board(id: String) async throws -> Board {
        try await send(Board.self, makeRequest("GET", "map/boards/\(id)"))
    }

    func places() async throws -> [MapPlace] {
        try await send(PlacesResponse.self, makeRequest("GET", "map/places")).places
    }

    // MARK: Learned

    func nights(limit: Int) async throws -> [Night] {
        try await send([Night].self, makeRequest("GET", "learned/nights", query: [.init(name: "limit", value: String(limit))]))
    }

    func undoChange(id: String) async throws {
        try await sendEmpty(makeRequest("POST", "learned/changes/\(id)/undo"))
    }

    func styleItems() async throws -> [StyleItem] {
        try await send([StyleItem].self, makeRequest("GET", "learned/style"))
    }

    func decideStyle(id: String, decision: StyleDecision) async throws -> StyleItem {
        try await send(StyleItem.self, makeRequest("POST", "learned/style/\(id)", body: decision))
    }

    // MARK: Desk

    func agents() async throws -> [Agent] {
        try await send([Agent].self, makeRequest("GET", "agents"))
    }

    func tasks() async throws -> [DeskTask] {
        try await send([DeskTask].self, makeRequest("GET", "tasks"))
    }

    func createTask(_ request: CreateTaskRequest) async throws -> DeskTask {
        try await send(DeskTask.self, makeRequest("POST", "tasks", body: request))
    }

    func taskEvents(id: String) -> AsyncThrowingStream<TaskEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    let req = try makeRequest("GET", "tasks/\(id)/events", sse: true)
                    let decoder = JuneCoding.makeDecoder()
                    for try await (name, data) in events(req) {
                        if let event = Self.taskEvent(name: name, data: data, decoder: decoder) {
                            continuation.yield(event)
                        }
                    }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    /// Desk stream events (docs/api.md, Desk). Events this app doesn't know are skipped.
    static func taskEvent(name: String, data: Data, decoder: JSONDecoder) -> TaskEvent? {
        struct Summary: Decodable { var summary: String }
        struct Approval: Decodable { var id: String; var title: String; var command: String?; var explain: String? }
        struct Change: Decodable { var label: String; var before: String?; var after: String? }
        struct State: Decodable { var status: DeskTask.Status; var waitingFor: String?; var until: Date? }
        switch name {
        case "step": return (try? decoder.decode(Summary.self, from: data)).map { .step($0.summary) }
        case "message": return (try? decoder.decode(Message.self, from: data)).map { .message($0) }
        case "approval":
            return (try? decoder.decode(Approval.self, from: data)).map {
                .approval(id: $0.id, title: $0.title, command: $0.command ?? "", explain: $0.explain ?? "")
            }
        case "change":
            return (try? decoder.decode(Change.self, from: data)).map {
                .change(label: $0.label, before: $0.before ?? "", after: $0.after ?? "")
            }
        case "status":
            return (try? decoder.decode(State.self, from: data)).map { .status($0.status, waitingFor: $0.waitingFor, until: $0.until) }
        default: return nil
        }
    }

    func decideApproval(taskId: String, approvalId: String, decision: ApprovalRequest.Decision) async throws {
        try await sendEmpty(makeRequest("POST", "tasks/\(taskId)/approvals/\(approvalId)", body: ApprovalRequest(decision: decision)))
    }

    // MARK: Setup

    func setup() async throws -> Setup {
        try await send(Setup.self, makeRequest("GET", "setup"))
    }

    func styleCheck() async throws -> StyleCheck? {
        let (data, response) = try await session.data(for: makeRequest("GET", "setup/style-check"))
        try check(response, data: data)
        if (response as? HTTPURLResponse)?.statusCode == 204 { return nil }
        return try JuneCoding.makeDecoder().decode(StyleCheck.self, from: data)
    }

    func answerStyleCheck(id: String, choiceID: String) async throws {
        struct Answer: Encodable, Sendable { let choiceId: String }
        try await sendEmpty(makeRequest("POST", "setup/style-check/\(id)", body: Answer(choiceId: choiceID)))
    }

    func connectSource(id: String) async throws -> ConnectResponse {
        struct Empty: Codable, Sendable {}
        return try await send(ConnectResponse.self, makeRequest("POST", "sources/\(id)/connect", body: Empty()))
    }

    func connectors() async throws -> [Source] {
        try await send([Source].self, makeRequest("GET", "setup/connectors"))
    }

    func disconnectSource(id: String, forget: Bool) async throws {
        try await sendEmpty(makeRequest("DELETE", "sources/\(id)",
                                        query: forget ? [.init(name: "forget", value: "true")] : []))
    }

    func oauthCallback(_ callback: OAuthCallback) async throws {
        struct Body: Encodable, Sendable { let state: String; let code: String?; let error: String? }
        try await sendEmpty(makeRequest("POST", "oauth/callback",
                                        body: Body(state: callback.state, code: callback.code, error: callback.error)))   // 204
    }

    func ingest(source: IngestSource, items: [IngestItem]) async throws -> IngestResponse {
        try await send(IngestResponse.self, makeRequest("POST", "ingest", body: IngestRequest(source: source, items: items)))
    }

    func setupQuestions() async throws -> [Question] {
        try await send([Question].self, makeRequest("GET", "setup/questions"))
    }

    func answerQuestion(id: String, answer: String) async throws {
        try await sendEmpty(makeRequest("POST", "setup/questions/\(id)", body: AnswerRequest(answer: answer)))
    }

    func profile() async throws -> [ProfileItem] {
        try await send([ProfileItem].self, makeRequest("GET", "setup/profile"))
    }

    func decideProfile(id: String, decision: ProfileDecisionRequest.Decision, text: String?) async throws -> ProfileItem {
        try await send(ProfileItem.self, makeRequest("POST", "setup/profile/\(id)",
                                                     body: ProfileDecisionRequest(decision: decision, text: text)))
    }

    // MARK: Actions

    func proposals(status: Proposal.Status?) async throws -> [Proposal] {
        try await send([Proposal].self, makeRequest("GET", "proposals", query: [.init(name: "status", value: status?.rawValue)]))
    }

    func proposal(id: String) async throws -> Proposal {
        try await send(Proposal.self, makeRequest("GET", "proposals/\(id)"))
    }

    func editProposal(id: String, edits: [ProposalEdit]) async throws -> Proposal {
        try await send(Proposal.self, makeRequest("PATCH", "proposals/\(id)", body: ProposalEditRequest(edits: edits)))
    }

    func decideProposal(id: String, decision: ProposalDecisionRequest.Decision, revision: Int?) async throws -> Proposal {
        try await send(Proposal.self, makeRequest("POST", "proposals/\(id)",
                                                  body: ProposalDecisionRequest(decision: decision, revision: revision)))
    }

    // MARK: Signed approvals

    func proposalContent(id: String) async throws -> Data {
        var req = try makeRequest("GET", "proposals/\(id)/content")
        req.cachePolicy = .reloadIgnoringLocalCacheData   // an old copy would never match a new digest
        let (data, response) = try await session.data(for: req)
        try check(response, data: data)
        return data
    }

    func decideProposal(id: String, request: ProposalDecisionRequest) async throws -> Proposal {
        try await send(Proposal.self, makeRequest("POST", "proposals/\(id)", body: request))
    }

    func sendDeviceKeys(_ keys: DeviceKeys) async throws -> Device {
        try await send(Device.self, makeRequest("PUT", "devices/keys", body: keys))
    }

    // MARK: Threads, queue and steer

    func threads(archived: Bool) async throws -> [ChatThread] {
        try await send(ThreadList.self, makeRequest("GET", "chat/threads",
            query: archived ? [.init(name: "archived", value: "true")] : [])).elements
    }

    func createThread(from: ChatThread.From) async throws -> ChatThread {
        try await send(ChatThread.self, makeRequest("POST", "chat/threads", body: NewThreadRequest(from: from)))
    }

    func patchThread(id: String, title: String?, archived: Bool?) async throws -> ChatThread {
        guard Self.isPlainID(id) else { throw JuneAPIError.badResponse }
        return try await send(ChatThread.self, makeRequest("PATCH", "chat/threads/\(id)", body: ThreadPatch(title: title, archived: archived)))
    }

    func chatQueue(thread: String?) async throws -> ChatQueue {
        try await send(ChatQueue.self, makeRequest("GET", "chat/queue", query: [.init(name: "thread", value: thread)]))
    }

    func cancelQueued(id: String) async throws {
        guard Self.isPlainID(id) else { throw JuneAPIError.badResponse }
        try await sendEmpty(makeRequest("DELETE", "chat/queue/\(id)"))   // 204
    }

    func replyStream(messageID: String) -> AsyncThrowingStream<ChatEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    guard Self.isPlainID(messageID) else { throw JuneAPIError.badResponse }
                    let req = try makeRequest("GET", "chat/messages/\(messageID)/reply", sse: true)
                    let decoder = JuneCoding.makeDecoder()
                    for try await (name, data) in events(req) {
                        if let event = Self.chatEvent(name: name, data: data, decoder: decoder) { continuation.yield(event) }
                    }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    func steer(text: String, thread: String?) async throws -> Steer {
        try await send(Steer.self, makeRequest("POST", "chat/steer", body: SteerRequest(text: text, thread: thread)))
    }

    func steerTask(id: String, text: String) async throws -> Steer {
        guard Self.isPlainID(id) else { throw JuneAPIError.badResponse }
        return try await send(Steer.self, makeRequest("POST", "tasks/\(id)/steer", body: SteerRequest(text: text, thread: nil)))
    }

    /// Letters, digits, `_` and `-`, up to 64: what a thread, message or task id is made of. Nothing else goes into a path.
    static func isPlainID(_ id: String) -> Bool {
        !id.isEmpty && id.count <= 64 && id.allSatisfy { $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "_" || $0 == "-") }
    }

    private struct ThreadPatch: Encodable, Sendable { var title: String?; var archived: Bool? }

    /// Keeps the threads it can read, so one odd entry doesn't hide the rest.
    private struct ThreadList: Decodable {
        var elements: [ChatThread]
        init(from decoder: Decoder) throws {
            var container = try decoder.unkeyedContainer()
            var items: [ChatThread] = []
            while !container.isAtEnd {
                if let item = try? container.decode(ChatThread.self) { items.append(item) } else { _ = try? container.decode(Skip.self) }
            }
            elements = items
        }
        private struct Skip: Decodable {}
    }

    // MARK: Profile and instructions

    func pinned() async throws -> Pinned {
        try await send(Pinned.self, makeRequest("GET", "settings/pinned"))
    }

    func patchPinned(_ patch: PinnedPatch) async throws -> Pinned {
        try await send(Pinned.self, makeRequest("PATCH", "settings/pinned", body: patch))
    }

    // MARK: The gate, devices and autonomy

    func gate() async throws -> Gate {
        try await send(Gate.self, makeRequest("GET", "gate"))
    }

    func pauseGate(why: String?) async throws -> Gate {
        try await send(Gate.self, makeRequest("POST", "gate/pause", body: PauseRequest(why: why)))
    }

    func resumeGate() async throws -> GateResume {
        try await send(GateResume.self, makeRequest("POST", "gate/resume", body: EmptyBody()))
    }

    func devices() async throws -> [Device] {
        try await send(TolerantList<Device>.self, makeRequest("GET", "devices")).elements
    }

    func unpairDevice(id: String) async throws {
        // Ids start with `dev_`; anything else never goes into the path.
        guard Self.isSafePathID(id) else { throw JuneAPIError.badResponse }
        try await sendEmpty(makeRequest("DELETE", "devices/\(id)"))   // 204
    }

    func autonomy() async throws -> Autonomy {
        try await send(Autonomy.self, makeRequest("GET", "settings/autonomy"))
    }

    func patchAutonomy(_ patch: AutonomyPatch) async throws -> AutonomyChange {
        try await send(AutonomyChange.self, makeRequest("PATCH", "settings/autonomy", body: patch))
    }

    /// Letters, digits, `_` and `-`, up to 64: what an id is made of.
    static func isSafePathID(_ id: String) -> Bool {
        !id.isEmpty && id.count <= 64 && id.allSatisfy { $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "_" || $0 == "-") }
    }

    private struct PauseRequest: Encodable, Sendable { var why: String? }
    private struct EmptyBody: Encodable, Sendable {}

    // MARK: Jobs

    func jobs() async throws -> [Job] {
        try await send(JobList.self, makeRequest("GET", "jobs")).elements
    }

    func jobRuns(id: String, before: String?, limit: Int) async throws -> JobRuns {
        guard Self.isJobID(id) else { throw JuneAPIError.badResponse }
        return try await send(JobRuns.self, makeRequest("GET", "jobs/\(id)/runs",
                                                         query: [.init(name: "before", value: before), .init(name: "limit", value: String(limit))]))
    }

    func patchJob(id: String, patch: JobPatch) async throws -> JobChange {
        guard Self.isJobID(id) else { throw JuneAPIError.badResponse }
        return try await send(JobChange.self, makeRequest("PATCH", "jobs/\(id)", body: patch))
    }

    func runJob(id: String) async throws -> Job {
        guard Self.isJobID(id) else { throw JuneAPIError.badResponse }
        return try await send(Job.self, makeRequest("POST", "jobs/\(id)/run", body: EmptyJobBody()))
    }

    func deleteJob(id: String) async throws {
        guard Self.isJobID(id) else { throw JuneAPIError.badResponse }
        try await sendEmpty(makeRequest("DELETE", "jobs/\(id)"))   // 204
    }

    /// Letters, digits, `_` and `-`, up to 64: what a job id is made of. Nothing else goes into a path.
    static func isJobID(_ id: String) -> Bool {
        !id.isEmpty && id.count <= 64 && id.allSatisfy { $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "_" || $0 == "-") }
    }

    private struct EmptyJobBody: Encodable, Sendable {}

    /// Keeps the jobs it can read, so one odd entry doesn't hide the rest.
    private struct JobList: Decodable {
        var elements: [Job]
        init(from decoder: Decoder) throws {
            var container = try decoder.unkeyedContainer()
            var items: [Job] = []
            while !container.isAtEnd {
                if let item = try? container.decode(Job.self) { items.append(item) } else { _ = try? container.decode(Skip.self) }
            }
            elements = items
        }
        private struct Skip: Decodable {}
    }

    // MARK: Live cards

    func todayStream() -> AsyncThrowingStream<TodayEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    let req = try makeRequest("GET", "today/stream", sse: true)
                    let decoder = JuneCoding.makeDecoder()
                    struct Removed: Decodable { var id: String }
                    for try await (name, data) in events(req) {
                        switch name {
                        case "card":
                            if let card = try? decoder.decode(Card.self, from: data) { continuation.yield(.card(card)) }
                        case "remove":
                            if let gone = try? decoder.decode(Removed.self, from: data) { continuation.yield(.remove(gone.id)) }
                        case "proposal":
                            if let proposal = try? decoder.decode(Proposal.self, from: data) { continuation.yield(.proposal(proposal)) }
                        case "ready":
                            continuation.yield(.ready)
                        default: break
                        }
                    }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    func cardAction(cardId: String, actionId: String) async throws -> Card {
        try await send(Card.self, makeRequest("POST", "cards/\(cardId)/actions/\(actionId)"))
    }

    // MARK: Drafts

    func draft(id: String) async throws -> Draft {
        try await send(Draft.self, makeRequest("GET", "drafts/\(id)"))
    }

    func patchDraft(id: String, patch: DraftPatch) async throws -> Draft {
        try await send(Draft.self, makeRequest("PATCH", "drafts/\(id)", body: patch))
    }

    func sendDraft(id: String) async throws -> Proposal {
        try await send(Proposal.self, makeRequest("POST", "drafts/\(id)/send"))
    }

    // MARK: Privacy

    func privacy() async throws -> Privacy {
        try await send(Privacy.self, makeRequest("GET", "settings/privacy"))
    }

    func patchPrivacy(_ patch: PrivacyPatch) async throws -> Privacy {
        try await send(Privacy.self, makeRequest("PATCH", "settings/privacy", body: patch))
    }

    func answerConsent(id: String, allow: Bool, remember: Bool) async throws {
        try await sendEmpty(makeRequest("POST", "consents/\(id)", body: ConsentAnswer(allow: allow, remember: remember)))
    }

    func deleteConsent(id: String) async throws {
        try await sendEmpty(makeRequest("DELETE", "consents/\(id)"))   // 204
    }

    // MARK: Meetings

    func meetings(date: String?) async throws -> [Meeting] {
        try await send([Meeting].self, makeRequest("GET", "meetings", query: [.init(name: "date", value: date)]))
    }

    func meeting(id: String) async throws -> Meeting {
        try await send(Meeting.self, makeRequest("GET", "meetings/\(id)"))
    }

    func uploadRecording(meetingId: String, fileURL: URL) async throws {
        var req = try makeRequest("POST", "meetings/\(meetingId)/recording")
        req.setValue("audio/mp4", forHTTPHeaderField: "Content-Type")
        req.timeoutInterval = Self.streamTimeout
        let (data, response) = try await session.upload(for: req, fromFile: fileURL)
        try check(response, data: data)   // 202
    }

    // MARK: On the phone (v0.9)

    func phoneTasks() async throws -> [PhoneTask] {
        // Asks for both kinds this app can do. A server older than 0.11 ignores `kinds` and sends reminders only.
        try await send(LossyList<PhoneTask>.self, makeRequest("GET", "phone/tasks", query: [.init(name: "kinds", value: "reminder,event")])).elements
    }

    func reportPhoneTask(id: String, report: PhoneTaskReport) async throws {
        try await sendEmpty(makeRequest("POST", "phone/tasks/\(id)", body: report))
    }

    // MARK: Money

    func money() async throws -> MoneyResponse {
        try await send(MoneyResponse.self, makeRequest("GET", "money"))
    }

    // MARK: Apps

    func apps() async throws -> [AppSummary] {
        try await send([AppSummary].self, makeRequest("GET", "apps"))
    }

    func app(id: String) async throws -> AppView {
        try await send(AppView.self, makeRequest("GET", "apps/\(id)"))
    }

    func refreshApp(id: String) async throws -> AppView {
        try await send(AppView.self, makeRequest("POST", "apps/\(id)/refresh"))
    }

    func runAppAction(appId: String, actionId: String, values: [String: String]?) async throws -> ActionResult {
        var req = try makeRequest("POST", "apps/\(appId)/actions/\(actionId)")
        // Field ids go as they are: the shared encoder would rewrite the keys of `values` to snake_case.
        req.httpBody = try JSONEncoder().encode(AppActionRequest(values: values))
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        return try await send(ActionResult.self, req)
    }

    func deleteApp(id: String) async throws {
        try await sendEmpty(makeRequest("DELETE", "apps/\(id)"))   // 204
    }

    // MARK: Browser

    func browser() async throws -> BrowserStatus {
        try await send(BrowserStatus.self, makeRequest("GET", "browser"))
    }

    func browserLive() throws -> any BrowserLive {
        guard let token else { throw JuneAPIError.notPaired }
        return BrowserConnection(apiBase: baseURL, token: token, session: session) { await browserUnauthorized() }
    }

    func browserUnauthorized() async -> Bool {
        do {
            _ = try await browser()
        } catch JuneAPIError.server(let status, let code, _) {
            return status == 401 && code == "unauthorized"
        } catch {}
        return false
    }
}

extension Error {
    /// A cancelled task or request (`URLError.cancelled`): not something to show.
    var isCancellation: Bool {
        self is CancellationError || (self as? URLError)?.code == .cancelled
    }

    /// What to show for this error. Network errors get a short plain sentence instead of iOS's
    /// wording ("A server with the specified hostname could not be found.").
    var userMessage: String {
        // A decoding error's own text is the system's ("The data couldn't be read because it is missing.").
        if self is DecodingError { return JuneAPIError.unreadableAnswer }
        guard let code = (self as? URLError)?.code else { return localizedDescription }
        switch code {
        case .cannotFindHost, .dnsLookupFailed, .cannotConnectToHost, .timedOut, .networkConnectionLost, .notConnectedToInternet,
             .internationalRoamingOff, .dataNotAllowed, .callIsActive:
            return "Could not reach the server. Check that it is on, and that this phone is on home Wi-Fi or Tailscale."
        case .appTransportSecurityRequiresSecureConnection:
            return "Use https for this server."
        case .secureConnectionFailed, .serverCertificateUntrusted, .serverCertificateHasBadDate,
             .serverCertificateNotYetValid, .serverCertificateHasUnknownRoot, .clientCertificateRejected,
             .clientCertificateRequired:
            return "Could not connect securely to the server."
        default:
            return JuneAPIError.unreadableAnswer
        }
    }
}
