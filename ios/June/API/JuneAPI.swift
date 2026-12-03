import Foundation

/// One async method per endpoint in docs/api.md. The phone-task routes (`GET /phone/tasks` and
/// `POST /phone/tasks/{id}`) are declared by `PhoneTaskServer`, which this protocol includes.
protocol JuneAPI: PhoneTaskServer {
    // Pairing and status
    /// `POST /pair`, with this phone's public keys when it has them (since 0.10).
    func pair(code: String, deviceName: String, keys: DeviceKeys?) async throws -> PairResponse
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
    func styleItems() async throws -> [StyleItem]
    func decideStyle(id: String, decision: StyleDecision) async throws -> StyleItem
    func undoChange(id: String) async throws

    // Desk
    func agents() async throws -> [Agent]
    func tasks() async throws -> [DeskTask]
    func createTask(_ request: CreateTaskRequest) async throws -> DeskTask
    func taskEvents(id: String) -> AsyncThrowingStream<TaskEvent, Error>
    func decideApproval(taskId: String, approvalId: String, decision: ApprovalRequest.Decision) async throws

    // Setup (v0.3)
    func setup() async throws -> Setup
    func styleCheck() async throws -> StyleCheck?
    func answerStyleCheck(id: String, choiceID: String) async throws
    func connectSource(id: String) async throws -> ConnectResponse
    func disconnectSource(id: String, forget: Bool) async throws
    /// Returns how many items the server accepted, and any it refused.
    func ingest(source: IngestSource, items: [IngestItem]) async throws -> IngestResponse
    func setupQuestions() async throws -> [Question]
    func answerQuestion(id: String, answer: String) async throws
    func profile() async throws -> [ProfileItem]
    func decideProfile(id: String, decision: ProfileDecisionRequest.Decision, text: String?) async throws -> ProfileItem

    // Actions (v0.3)
    func proposals(status: Proposal.Status?) async throws -> [Proposal]
    func proposal(id: String) async throws -> Proposal
    /// `PATCH /proposals/{id}`: changes details by id. Still waiting, with its new cost and revision.
    func editProposal(id: String, edits: [ProposalEdit]) async throws -> Proposal
    /// `POST /proposals/{id}`: records the decision for the revision you saw. The outcome comes later on the Today stream.
    func decideProposal(id: String, decision: ProposalDecisionRequest.Decision, revision: Int?) async throws -> Proposal

    // Signed approvals (v0.10)
    /// `GET /proposals/{id}/content`: the exact bytes `intent.digest` covers.
    func proposalContent(id: String) async throws -> Data
    /// `POST /proposals/{id}` with the whole body: a signed approval and its grant.
    func decideProposal(id: String, request: ProposalDecisionRequest) async throws -> Proposal
    /// `PUT /devices/keys`: this phone's public keys, once, when it was paired without them.
    func sendDeviceKeys(_ keys: DeviceKeys) async throws -> Device

    // The gate, devices and autonomy (v0.10). An older server answers 404 for all of these.
    /// `GET /gate`.
    func gate() async throws -> Gate
    /// `POST /gate/pause`: June stops acting at once.
    func pauseGate(why: String?) async throws -> Gate
    /// `POST /gate/resume`: the gate stays paused until the `policy.change` proposal in the answer is approved.
    func resumeGate() async throws -> GateResume
    /// `GET /devices`, oldest first.
    func devices() async throws -> [Device]
    /// `DELETE /devices/{id}`: another device's token stops working at once.
    func unpairDevice(id: String) async throws
    /// `GET /settings/autonomy`.
    func autonomy() async throws -> Autonomy
    /// `PATCH /settings/autonomy`: a stricter choice applies at once, a looser one comes back as a proposal.
    func patchAutonomy(_ patch: AutonomyPatch) async throws -> AutonomyChange

    // Live cards (v0.3)
    func todayStream() -> AsyncThrowingStream<TodayEvent, Error>
    func cardAction(cardId: String, actionId: String) async throws -> Card

    // Drafts (v0.3)
    func draft(id: String) async throws -> Draft
    func patchDraft(id: String, patch: DraftPatch) async throws -> Draft
    func sendDraft(id: String) async throws -> Proposal

    // Privacy and model choice (v0.3)
    func privacy() async throws -> Privacy
    func patchPrivacy(_ patch: PrivacyPatch) async throws -> Privacy
    func answerConsent(id: String, allow: Bool, remember: Bool) async throws
    /// `DELETE /consents/{id}`: takes back a remembered consent.
    func deleteConsent(id: String) async throws

    // Meetings (v0.3)
    func meetings(date: String?) async throws -> [Meeting]
    func meeting(id: String) async throws -> Meeting
    /// Sends the recording file as a raw `audio/mp4` body.
    func uploadRecording(meetingId: String, fileURL: URL) async throws

    // Money (v0.3, read-only)
    func money() async throws -> MoneyResponse

    // Browser (v0.5)
    func browser() async throws -> BrowserStatus
    /// A new live connection to June's browser.
    func browserLive() throws -> any BrowserLive

    // Apps (v0.9)
    func apps() async throws -> [AppSummary]
    func app(id: String) async throws -> AppView
    /// `POST /apps/{id}/refresh`: runs the app again.
    func refreshApp(id: String) async throws -> AppView
    /// `POST /apps/{id}/actions/{action_id}`. A bad form value is `JuneAPIError.invalid` with the field's name.
    func runAppAction(appId: String, actionId: String, values: [String: String]?) async throws -> ActionResult
    func deleteApp(id: String) async throws
}
