import Foundation
import Testing
@testable import June

private func decode<T: Decodable>(_ type: T.Type, _ json: String) throws -> T {
    try JuneCoding.makeDecoder().decode(T.self, from: Data(json.utf8))
}

private func action(_ id: String, _ kind: Action.Kind = .server) -> Action { Action(id: id, label: id, kind: kind, target: "") }

struct StreamDecodingTests {
    @Test func readsAStreamCard() throws {
        let card = try decode(Card.self, """
        { "id": "card_1", "kind": "promise", "tag": "Promise", "pebble": "clay", "title": "You owe Robin the quote", "actions": [], "sources": [],
          "created_at": "2026-12-03T09:00:00Z",
          "stream": { "from": "follow_up", "priority": "high", "checked": true, "app": { "id": "app_library", "title": "Library", "pebble": "sage" },
                      "note_id": "nte_1", "job_id": "job_2", "kept": true } }
        """)
        let stream = try #require(card.stream)
        #expect(stream.from == .followUp && stream.priority == .high && stream.isChecked && stream.isKept)
        #expect(stream.app?.title == "Library" && stream.noteId == "nte_1" && stream.jobId == "job_2")
    }

    @Test func aCardWithNoStreamIsNotOne() throws {
        let card = try decode(Card.self, #"{ "id": "c", "kind": "other", "tag": "T", "pebble": "sage", "title": "A", "actions": [], "sources": [], "created_at": "2026-12-03T09:00:00Z" }"#)
        #expect(card.stream == nil)
    }

    @Test func aStreamNotCheckedOrOfAKindItDoesNotKnowIsStillAStream() throws {
        let stream = try decode(StreamInfo.self, #"{ "from": "brand_new" }"#)
        #expect(stream.from == .suggestion && !stream.isChecked && !stream.isKept && stream.priority == nil)
        #expect(!(try decode(StreamInfo.self, #"{ "from": "recap", "checked": false }"#)).isChecked)
        #expect(try decode(StreamInfo.self, #"{ "from": "recap", "checked": "yes" }"#).checked == nil)     // a wrong type is left out
    }

    @Test func newSourceKindsReadAndOthersFallBack() throws {
        let sources = try decode([SourceRef].self, #"[ {"kind":"app","id":"a","title":"Library"}, {"kind":"activity","id":"b","title":"Filed mail"}, {"kind":"hologram","id":"c","title":"?"} ]"#)
        #expect(sources.map(\.kind) == [.app, .activity, .other])
    }
}

@MainActor
struct StreamNoteTests {
    private let mail = SourceRef(kind: .mail, id: "m", title: "Mail")
    private let calendar = SourceRef(kind: .calendar, id: "c", title: "Calendar")
    private let notes = SourceRef(kind: .note, id: "n", title: "Notes")

    @Test func aCheckedCardNamesWhatItRestsOn() {
        let stream = StreamInfo(from: .followUp, checked: true)
        #expect(StreamNote.text(stream, sources: [mail]) == "Based on Mail")
        #expect(StreamNote.text(stream, sources: [mail, calendar]) == "Based on Mail and Calendar")
        #expect(StreamNote.text(stream, sources: [mail, calendar, notes, SourceRef(kind: .web, id: "w", title: "A page")]) == "Based on Mail, Calendar and Notes")
        #expect(StreamNote.text(stream, sources: []) == "")
    }

    @Test func aCardThatWasNotCheckedSaysSoWithoutSoundingLikeAnError() {
        let unchecked = StreamNote.text(StreamInfo(from: .overnight, checked: false), sources: [mail])
        #expect(unchecked == "Not checked")
        #expect(StreamNote.text(StreamInfo(from: .overnight), sources: []) == "Not checked")
        // "Could not …" is how a failure is said; the UI tests take any line that begins so for an error on screen.
        #expect(!unchecked.hasPrefix("Could not"))
    }

    @Test func aNoteFromAnAppNamesTheAppAndAKeptCardSaysSo() {
        let stream = StreamInfo(from: .app, checked: true, app: .init(id: "app_library", title: "Library"), kept: true)
        #expect(StreamNote.text(stream, sources: [mail]) == "From Library · Based on Mail · Kept")
    }

    @Test func aCardThatCouldNotBeCheckedDrawsOnlyKeepAndNotNow() {
        let list = [action("act_open", .link), action(StreamAction.notNow), action("act_pay", .approve), action(StreamAction.keep)]
        let drawn = StreamNote.actions(list, stream: StreamInfo(from: .follow_up_for_test, checked: false))
        #expect(drawn.map(\.id) == [StreamAction.keep, StreamAction.notNow])
    }

    @Test func aCheckedCardKeepsItsOwnButtonsAndPutsTheTwoChoicesLast() {
        let list = [action(StreamAction.notNow), action(StreamAction.keep), action("act_open", .link)]
        let drawn = StreamNote.actions(list, stream: StreamInfo(from: .suggestion, checked: true))
        #expect(drawn.map(\.id) == ["act_open", StreamAction.keep, StreamAction.notNow])
    }

    @Test func aKeptCardDropsKeep() {
        let list = [action(StreamAction.keep), action(StreamAction.notNow)]
        #expect(StreamNote.actions(list, stream: StreamInfo(from: .recap, checked: true, kept: true)).map(\.id) == [StreamAction.notNow])
    }

    @Test func keepCanBeAnApproveOrALinkOnACardThatOffersSomething() {
        let list = [action(StreamAction.keep, .approve), action(StreamAction.notNow)]
        #expect(StreamNote.actions(list, stream: StreamInfo(from: .suggestion, checked: true)).first?.kind == .approve)
    }
}

private extension StreamInfo.From { static var follow_up_for_test: StreamInfo.From { .followUp } }

/// Keep and Not now against the sample server and the Today store.
@Suite(.serialized) @MainActor
struct StreamActionsTests {
    private func makeStore() -> (live: LiveCardsStore, app: AppStore) {
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        return (LiveCardsStore(app: app), app)
    }

    /// A stream card of the test's own, so the shared sample cards are left as they were.
    private func ownCard(_ id: String) -> Card {
        let card = Card(id: id, kind: .other, tag: "T", pebble: .sage, title: "A", body: nil, actions: MockState.streamChoices,
                        sources: [], createdAt: .now, stream: StreamInfo(from: .suggestion, checked: true))
        MockState.shared.adoptCard(card)
        return card
    }

    @Test func keepMarksTheCardKeptAndDropsItsKeepButton() async throws {
        let api = MockJuneAPI()
        let card = ownCard("card_stream_keep_test")
        let kept = try await api.cardAction(cardId: card.id, actionId: StreamAction.keep)
        #expect(kept.stream?.isKept == true && !kept.actions.contains { $0.id == StreamAction.keep })
        #expect(kept.actions.contains { $0.id == StreamAction.notNow })
    }

    @Test func notNowTakesTheCardOffToday() async throws {
        let api = MockJuneAPI()
        let card = ownCard("card_stream_notnow_test")
        _ = try await api.cardAction(cardId: card.id, actionId: StreamAction.notNow)
        #expect(!MockState.shared.allCards().contains { $0.id == card.id })
    }

    @Test func theStoreRemovesTheCardOnNotNow() async throws {
        let (live, app) = makeStore()
        defer { withExtendedLifetime(app) {} }      // the store reads the app it was made for
        let card = ownCard("card_stream_store_test")
        await live.perform(action(StreamAction.notNow), on: card)
        #expect(!live.cards.contains { $0.id == card.id })
    }

    @Test func theSampleHasAStreamCardJuneCheckedAndOneSheCouldNot() {
        let cards = MockState.shared.allCards()
        #expect(cards.first { $0.id == "card_work_owed" }?.stream?.isChecked == true)
        #expect(cards.first { $0.id == "card_work_decisions" }?.stream?.isChecked == false)
    }
}

struct JobDecodingTests {
    @Test func readsAJobAndItsLastRun() throws {
        let job = try decode(Job.self, """
        { "id": "job_1", "kind": "task", "title": "Morning mail sweep", "prompt": "File my newsletters", "when": "Weekdays at 7:30",
          "at": "2026-12-04T07:30:00-05:00", "repeat": "weekdays", "next_at": "2026-12-04T12:30:00Z", "paused": false, "running": true,
          "last": { "id": "run_1", "at": "2026-12-03T12:30:00Z", "result": "done", "summary": "Filed 12 emails", "activity_ids": ["atv_1"] },
          "grant_ids": ["grt_1"], "acts": "acts", "by": "you", "can_change": true, "can_delete": false, "created_at": "2026-11-01T10:00:00Z" }
        """)
        #expect(job.kind == .task && job.repeatEvery == .weekdays && job.acts == .acts && job.running == true)
        #expect(job.last?.summary == "Filed 12 emails" && job.last?.result == .done && job.last?.activityIds == ["atv_1"])
        #expect(job.grantIds == ["grt_1"] && job.canChange == true && job.canDelete == false && job.nextAt != nil)
    }

    @Test func unknownValuesFallBackAndAMinimalJobReads() throws {
        let job = try decode(Job.self, #"{ "id": "job_2", "kind": "hologram", "title": "New", "acts": "wonders", "repeat": "yearly" }"#)
        #expect(job.kind == .other && job.acts == .asks && job.repeatEvery == .once && job.when == "" && !job.paused)
    }

    @Test func aPatchSendsOnlyWhatChangesAndSpellsRepeatRight() throws {
        let data = try JuneCoding.makeEncoder().encode(JobPatch(paused: true, repeatEvery: .daily))
        let text = String(data: data, encoding: .utf8) ?? ""
        #expect(text.contains("\"paused\":true") && text.contains("\"repeat\":\"daily\"") && !text.contains("prompt") && !text.contains("\"at\""))
    }

    @Test func jobWords() {
        let now = Date(timeIntervalSince1970: 1_796_300_000)
        var job = Job(id: "j", kind: .task, title: "Sweep", when: "Weekdays at 7:30", nextAt: now.addingTimeInterval(3 * 3600), acts: .acts)
        #expect(JobText.next(job, now: now) == "Next in 3 hours")
        #expect(JobText.acts(job) == "Acts without asking")
        job.paused = true
        #expect(JobText.next(job, now: now) == "Paused")
        job.paused = false; job.nextAt = nil
        #expect(JobText.next(job, now: now) == nil)     // no repeat given and no time: its "Runs" line says when
        job.repeatEvery = .once
        #expect(JobText.next(job, now: now) == "Won't run again")
        job.repeatEvery = .weekdays
        #expect(JobText.next(job, now: now) == nil)
        job.running = true
        #expect(JobText.next(job, now: now) == "Running now")
        let run = JobRun(id: "r", at: now.addingTimeInterval(-26 * 3600), result: .done, summary: "Filed 12 emails")
        #expect(JobText.runLine(run, now: now) == "Done, 1 day ago. Filed 12 emails")
        #expect(JobText.result(.asked) == "Asked you" && JobText.kind(Job(id: "x", kind: .checkIn, title: "t", when: "")) == "Check-in")
        job.last = run
        #expect(JobText.spoken(job, now: now).hasPrefix("Sweep. Task. Weekdays at 7:30."))
    }
}

/// Jobs against the sample server.
@Suite(.serialized) @MainActor
struct JobsStoreTests {
    private func makeStore() -> JobsStore {
        MockJobsState.shared.reset()
        return JobsStore(api: MockJuneAPI())
    }

    @Test func loadsSoonestFirst() async {
        let store = makeStore()
        await store.load()
        #expect(store.available == true && store.jobs.count == 5)
        let nexts = store.jobs.compactMap(\.nextAt)
        #expect(nexts == nexts.sorted())
    }

    @Test func pausingGoesAtOnceAndPausedJobsGoLast() async throws {
        let store = makeStore()
        await store.load()
        let first = try #require(store.jobs.first)
        await store.setPaused(true, for: first)
        #expect(store.jobs.last?.id == first.id && store.jobs.last?.paused == true)
        await store.setPaused(false, for: first)
        #expect(store.jobs.first?.paused == false && store.jobs.contains { $0.id == first.id && !$0.paused })
        // Resuming puts its schedule back: it is due again, and in its place in the order.
        let resumed = try #require(store.jobs.first { $0.id == first.id })
        #expect(resumed.nextAt != nil && JobText.next(resumed)?.hasPrefix("Next ") == true)
        #expect(store.jobs.first?.id == first.id)
    }

    @Test func runNowAddsARun() async throws {
        let store = makeStore()
        await store.load()
        let plants = try #require(store.jobs.first { $0.id == "job_plants" })
        await store.loadRuns(plants)
        let before = store.runs["job_plants"]?.count ?? 0
        await store.runNow(plants)
        #expect((store.runs["job_plants"]?.count ?? 0) == before + 1)
        #expect(store.jobs.first { $0.id == "job_plants" }?.last?.summary == "Ran when asked")
    }

    @Test func aRunThatWasStartedIsFollowedUntilItIsOver() async throws {
        let store = makeStore()
        await store.load()
        let plants = try #require(store.jobs.first { $0.id == "job_plants" })
        await store.runNow(plants)
        #expect(store.jobs.first { $0.id == "job_plants" }?.running == true)       // Run now is off while it runs
        await store.followRun(id: "job_plants", every: .milliseconds(120), upTo: 40)
        let after = try #require(store.jobs.first { $0.id == "job_plants" })
        #expect(after.running != true && after.last?.summary == "Ran when asked")   // and back on once it is over
        // The recent runs hold the result by then too, so the list never lags behind the button.
        #expect(store.runs["job_plants"]?.first?.summary == "Ran when asked" && store.runs["job_plants"]?.first?.result == .done)
        // A job that isn't running isn't followed at all.
        await store.followRun(id: "job_mail", every: .seconds(60), upTo: 1)
    }

    @Test func aJobYouMadeCanBeDeleted() async throws {
        let store = makeStore()
        await store.load()
        let plants = try #require(store.jobs.first { $0.id == "job_plants" })
        #expect(JobsStore.canDelete(plants))
        await store.delete(plants)
        #expect(!store.jobs.contains { $0.id == "job_plants" })
    }

    @Test func anAppJobACheckInAndTheNightlyWorkCannotBeDeleted() async throws {
        let store = makeStore()
        await store.load()
        for id in ["job_library", "job_checkin", "job_nightly"] {
            let job = try #require(store.jobs.first { $0.id == id })
            #expect(!JobsStore.canDelete(job))
            await store.delete(job)                       // the screen offers no button, but a stale one still can't
            #expect(store.jobs.contains { $0.id == id })
        }
        // The server says no too.
        await #expect(throws: JuneAPIError.self) { try await MockJuneAPI().deleteJob(id: "job_checkin") }
    }

    @Test func anAppJobAndTheNightlyWorkAreForReadingOnly() async throws {
        let store = makeStore()
        await store.load()
        for id in ["job_library", "job_nightly"] {
            let job = try #require(store.jobs.first { $0.id == id })
            #expect(JobsStore.isReadOnly(job))
            await store.setPaused(true, for: job)          // the screen offers neither button; a stale one does nothing
            await store.runNow(job)
            let after = try #require(store.jobs.first { $0.id == id })
            #expect(!after.paused && after.running != true && store.errorMessage == nil)
        }
        let library = try #require(store.jobs.first { $0.id == "job_library" })
        let nightly = try #require(store.jobs.first { $0.id == "job_nightly" })
        #expect(JobText.readOnlyNote(library) == "Pause or resume this on the app's own page.")
        #expect(JobText.readOnlyNote(nightly) == "The nightly work is set up on your home server.")
    }

    @Test func aCheckInAndYourOwnJobsStillHavePause() async throws {
        let store = makeStore()
        await store.load()
        for id in ["job_checkin", "job_plants", "job_mail"] {
            let job = try #require(store.jobs.first { $0.id == id })
            #expect(!JobsStore.isReadOnly(job))
        }
        let checkIn = try #require(store.jobs.first { $0.id == "job_checkin" })
        await store.setPaused(true, for: checkIn)
        #expect(store.jobs.first { $0.id == "job_checkin" }?.paused == true)
    }

    @Test func runsComeNewestFirstAndPageThrough() async throws {
        MockJobsState.shared.reset()
        let api = MockJuneAPI()
        let first = try await api.jobRuns(id: "job_mail", before: nil, limit: 2)
        #expect(first.items.map(\.id) == ["run_m3", "run_m2"] && first.more == true)
        let rest = try await api.jobRuns(id: "job_mail", before: "run_m2", limit: 2)
        #expect(rest.items.map(\.id) == ["run_m1"] && rest.more == nil)
    }

    @Test func aTimeOnAJobThatActsWaitsOnAProposalAndOneThatTellsAppliesAtOnce() async throws {
        MockJobsState.shared.reset()
        let api = MockJuneAPI()
        let tells = try await api.patchJob(id: "job_plants", patch: JobPatch(prompt: "Water the basil too"))
        #expect(tells.proposal == nil && tells.job.prompt == "Water the basil too")
        let acts = try await api.patchJob(id: "job_mail", patch: JobPatch(prompt: "File newsletters and receipts"))
        let proposal = try #require(acts.proposal)
        #expect(acts.job.prompt == "File my newsletters" && proposal.intent?.kind == "job.change" && proposal.tier == .auth)
        _ = try await api.decideProposal(id: proposal.id, decision: .approve, revision: proposal.revision)
        #expect(try await api.jobs().first { $0.id == "job_mail" }?.prompt == "File newsletters and receipts")
        // A job that is changed where it is made can't be changed here.
        await #expect(throws: JuneAPIError.self) { _ = try await api.patchJob(id: "job_checkin", patch: JobPatch(prompt: "x")) }
        // But it can be paused.
        let paused = try await api.patchJob(id: "job_checkin", patch: JobPatch(paused: true))
        #expect(paused.job.paused)
    }
}

/// What goes over the wire.
@Suite(.serialized)
struct JobsWireTests {
    @Test func theRoutesAndBodies() async throws {
        let host = "jobs-routes.example.com"
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [JobsStubProtocol.self]
        let client = try HTTPJuneAPI(serverAddress: "https://\(host)", token: "t", session: URLSession(configuration: config))
        func body() -> String { String(data: JobsStubProtocol.seen(host: host)?.body ?? Data(), encoding: .utf8) ?? "" }

        JobsStubProtocol.answer(host: host, status: 200, body: #"[{"id":"job_1","kind":"task","title":"A","when":"Daily","acts":"tells"},{"nope":1}]"#)
        #expect(try await client.jobs().map(\.id) == ["job_1"])
        var seen = try #require(JobsStubProtocol.seen(host: host))
        #expect(seen.method == "GET" && seen.path == "/v1/jobs")

        JobsStubProtocol.answer(host: host, status: 200, body: #"{"items":[{"id":"run_1","at":"2026-12-03T12:30:00Z","result":"done"}],"more":true}"#)
        let page = try await client.jobRuns(id: "job_1", before: "run_9", limit: 20)
        #expect(page.items.count == 1 && page.more == true)
        seen = try #require(JobsStubProtocol.seen(host: host))
        #expect(seen.path == "/v1/jobs/job_1/runs" && seen.query?.contains("before=run_9") == true && seen.query?.contains("limit=20") == true)

        JobsStubProtocol.answer(host: host, status: 200, body: #"{"job":{"id":"job_1","kind":"task","title":"A","when":"Daily","acts":"tells","paused":true}}"#)
        let change = try await client.patchJob(id: "job_1", patch: JobPatch(paused: true))
        #expect(change.job.paused && change.proposal == nil)
        seen = try #require(JobsStubProtocol.seen(host: host))
        #expect(seen.method == "PATCH" && seen.path == "/v1/jobs/job_1" && body() == #"{"paused":true}"#)

        JobsStubProtocol.answer(host: host, status: 200, body: #"{"id":"job_1","kind":"task","title":"A","when":"Daily","acts":"tells"}"#)
        _ = try await client.runJob(id: "job_1")
        seen = try #require(JobsStubProtocol.seen(host: host))
        #expect(seen.method == "POST" && seen.path == "/v1/jobs/job_1/run" && body() == "{}")

        JobsStubProtocol.answer(host: host, status: 204)
        try await client.deleteJob(id: "job_1")
        seen = try #require(JobsStubProtocol.seen(host: host))
        #expect(seen.method == "DELETE" && seen.path == "/v1/jobs/job_1")
    }

    @Test func anIdThatIsNotAnIdNeverGoesIntoAPath() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [JobsStubProtocol.self]
        let client = try HTTPJuneAPI(serverAddress: "https://jobs-ids.example.com", token: "t", session: URLSession(configuration: config))
        await #expect(throws: JuneAPIError.self) { try await client.deleteJob(id: "../pair") }
        await #expect(throws: JuneAPIError.self) { _ = try await client.runJob(id: "a/b") }
        await #expect(throws: JuneAPIError.self) { _ = try await client.patchJob(id: "", patch: JobPatch(paused: true)) }
        await #expect(throws: JuneAPIError.self) { _ = try await client.jobRuns(id: "x y", before: nil, limit: 5) }
    }

    @MainActor @Test func anOlderServerHasNoJobsAndTheRowHides() async throws {
        let host = "jobs-older.example.com"
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [JobsStubProtocol.self]
        let client = try HTTPJuneAPI(serverAddress: "https://\(host)", token: "t", session: URLSession(configuration: config))
        JobsStubProtocol.answer(host: host, status: 404, body: #"{"error":{"code":"not_found","message":"Not found"}}"#)
        let store = JobsStore(api: client)
        await store.load()
        #expect(store.available == false && store.errorMessage == nil && store.jobs.isEmpty)
    }
}

private final class JobsStubProtocol: URLProtocol, @unchecked Sendable {
    struct Seen: Sendable { var method: String; var path: String; var query: String?; var body: Data? }
    private static let lock = NSLock()
    nonisolated(unsafe) private static var answers: [String: (Int, Data)] = [:]
    nonisolated(unsafe) private static var requests: [String: Seen] = [:]

    static func answer(host: String, status: Int, body: String = "") { lock.withLock { answers[host] = (status, Data(body.utf8)) } }
    static func seen(host: String) -> Seen? { lock.withLock { requests[host] } }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let url = request.url, let host = url.host else { return }
        var body = request.httpBody
        if body == nil, let stream = request.httpBodyStream {
            stream.open()
            var data = Data()
            var buffer = [UInt8](repeating: 0, count: 4096)
            while stream.hasBytesAvailable {
                let n = stream.read(&buffer, maxLength: buffer.count)
                if n <= 0 { break }
                data.append(buffer, count: n)
            }
            stream.close()
            body = data
        }
        let seen = Seen(method: request.httpMethod ?? "", path: url.path, query: url.query, body: body)
        let (status, data) = Self.lock.withLock { () -> (Int, Data) in
            Self.requests[host] = seen
            return Self.answers[host] ?? (500, Data())
        }
        let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: data)
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}
