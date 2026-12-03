import Foundation

/// One async method per endpoint in docs/api.md. The phone-task routes (`GET /phone/tasks` and
/// `POST /phone/tasks/{id}`) are declared by `PhoneTaskServer`, which this protocol includes.
extension JuneAPI {
    /// A calendar ingest record with `deleted: true` for each key (contract 0.3, `/ingest`).
    func retireCalendarEvents(keys: [String]) async {
        guard !keys.isEmpty else { return }
        let items = keys.map { IngestItem(id: $0, kind: .event, at: nil, deleted: true, title: nil, text: nil, place: nil,
                                          people: nil, imageId: nil, data: nil) }
        _ = try? await ingest(source: .calendar, items: items)
    }
}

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
    /// `thread` is a side thread's id; nil is main.
    func chatMessages(before: String?, limit: Int, thread: String?) async throws -> [Message]
    func sendMessage(text: String, agent: SendMessageRequest.Agent?, images: [String], thread: String?) -> AsyncThrowingStream<ChatEvent, Error>

    // Threads, queue and steer (v0.11). An older server answers 404 for these.
    /// `GET /chat/threads`, most recently active first. Main isn't listed.
    func threads(archived: Bool) async throws -> [ChatThread]
    /// `POST /chat/threads`: the thread for a message or a card (the same one when asked again).
    func createThread(from: ChatThread.From) async throws -> ChatThread
    /// `PATCH /chat/threads/{id}`: rename or archive.
    func patchThread(id: String, title: String?, archived: Bool?) async throws -> ChatThread
    /// `GET /chat/queue`: whether June is working in a thread (nil: main), and what waits.
    func chatQueue(thread: String?) async throws -> ChatQueue
    /// `DELETE /chat/queue/{id}`: takes a waiting message back before its turn.
    func cancelQueued(id: String) async throws
    /// `GET /chat/messages/{id}/reply`: June's reply to one of your messages, picked up again.
    func replyStream(messageID: String) -> AsyncThrowingStream<ChatEvent, Error>
    /// `POST /chat/steer`: a word to June while she works in a thread (nil: main).
    func steer(text: String, thread: String?) async throws -> Steer
    /// `POST /tasks/{id}/steer`: the same for a Desk task that is working.
    func steerTask(id: String, text: String) async throws -> Steer

    // Wiki
    func wikiPages(query: String?, limit: Int) async throws -> [WikiPageSummary]
    func wikiPage(id: String) async throws -> WikiPage
    func patchWikiPage(id: String, patch: WikiPatch) async throws -> WikiPage

    // Map
    func map() async throws -> MapResponse
    func board(id: String) async throws -> Board
    /// `GET /map/places`: the places on the map, with coordinates. An older server answers 404.
    func places() async throws -> [MapPlace]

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
    /// `GET /setup/connectors` (0.9): every connector the server knows, `off` ones too.
    func connectors() async throws -> [Source]
    func disconnectSource(id: String, forget: Bool) async throws
    /// `POST /oauth/callback` (0.11): what a sign-in came back with (`june://oauth/callback`), for the server to finish it.
    /// The server holds the PKCE verifier and answers `404` for an unknown `state`, `409` for one that was used or is
    /// older than ten minutes, and refuses a device other than the one that started the sign-in.
    func oauthCallback(_ callback: OAuthCallback) async throws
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

    // Profile and instructions (v0.11). An older server answers 404.
    /// `GET /settings/pinned`.
    func pinned() async throws -> Pinned
    /// `PATCH /settings/pinned` from this app applies at once. Text over its limit, or that looks like a secret, is a 422.
    func patchPinned(_ patch: PinnedPatch) async throws -> Pinned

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

    // Jobs (v0.11). An older server answers 404.
    /// `GET /jobs`: soonest first, paused ones last.
    func jobs() async throws -> [Job]
    /// `GET /jobs/{id}/runs`, newest first.
    func jobRuns(id: String, before: String?, limit: Int) async throws -> JobRuns
    /// `PATCH /jobs/{id}`: pause and resume at once; a time or prompt on a job that acts is a proposal to sign.
    func patchJob(id: String, patch: JobPatch) async throws -> JobChange
    /// `POST /jobs/{id}/run`: starts a run as if its time had come.
    func runJob(id: String) async throws -> Job
    /// `DELETE /jobs/{id}`: app jobs, check-ins and the nightly work can't be deleted (409).
    func deleteJob(id: String) async throws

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

    // Notifications and What June did (v0.9)
    /// `PUT /devices/push`: where to reach this phone. Sending it again replaces it.
    func registerPush(_ registration: PushRegistration) async throws
    /// `DELETE /devices/push`.
    func unregisterPush() async throws
    func notificationSettings() async throws -> NotificationSettings
    func patchNotificationSettings(_ patch: NotificationSettingsPatch) async throws -> NotificationSettings
    /// `GET /activity`: newest first; `before` is the id of the last item you have.
    func activity(before: String?, limit: Int) async throws -> ActivityPage
    /// `POST /activity/{id}/undo`. `409 conflict` once it can't be undone anymore.
    func undoActivity(id: String) async throws -> Activity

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

extension JuneAPI {
    func chatMessages(before: String?, limit: Int) async throws -> [Message] {
        try await chatMessages(before: before, limit: limit, thread: nil)
    }

    func sendMessage(text: String, agent: SendMessageRequest.Agent?, images: [String]) -> AsyncThrowingStream<ChatEvent, Error> {
        sendMessage(text: text, agent: agent, images: images, thread: nil)
    }
}
