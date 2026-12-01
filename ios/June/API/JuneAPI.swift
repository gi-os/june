import Foundation

/// One async method per endpoint in docs/api.md.
protocol JuneAPI: Sendable {
    // Pairing and status
    func pair(code: String, deviceName: String) async throws -> String
    func status() async throws -> ServerStatus
    /// `DELETE /pair`: the server forgets this phone's token.
    func revokeDevice() async throws

    // Images
    func uploadImage(_ data: Data, contentType: String) async throws -> ImageRef
    func imageData(id: String, size: ImageSize) async throws -> Data

    // Today
    func today() async throws -> TodayResponse
    func feedback(targetType: FeedbackRequest.TargetType, targetId: String, rating: Rating?) async throws

    // Days
    func day(_ date: String) async throws -> DayPage
    func days(from: String, to: String) async throws -> [DaySummary]

    // Chat
    func chatMessages(before: String?, limit: Int) async throws -> [Message]
    func sendMessage(text: String, agent: SendMessageRequest.Agent?, images: [String]) -> AsyncThrowingStream<ChatEvent, Error>

    // Wiki
    func wikiPages(query: String?, limit: Int) async throws -> [WikiPageSummary]
    func wikiPage(id: String) async throws -> WikiPage
    func patchWikiPage(id: String, patch: WikiPatch) async throws -> WikiPage

    // Map
    func map() async throws -> MapResponse
    func board(id: String) async throws -> Board

    // Learned
    func nights(limit: Int) async throws -> [Night]
    func undoChange(id: String) async throws

    // Desk
    func agents() async throws -> [Agent]
    func tasks() async throws -> [DeskTask]
    func createTask(_ request: CreateTaskRequest) async throws -> DeskTask
    func taskEvents(id: String) -> AsyncThrowingStream<TaskEvent, Error>
    func decideApproval(taskId: String, approvalId: String, decision: ApprovalRequest.Decision) async throws
}
