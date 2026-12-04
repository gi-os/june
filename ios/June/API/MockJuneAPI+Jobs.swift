import Foundation

/// Sample jobs (contract 0.11). Pause and resume apply at once; a time or prompt on a job that acts is a `job.change`
/// proposal that takes effect when it is approved.
final class MockJobsState: @unchecked Sendable {
    static let shared = MockJobsState()
    private let lock = NSLock()
    private func locked<T>(_ body: () throws -> T) rethrows -> T { lock.lock(); defer { lock.unlock() }; return try body() }

    private var jobs = MockJobsState.seed()
    private var runs: [String: [JobRun]] = MockJobsState.seedRuns()
    private var pending: [String: JobPatch] = [:]
    /// When a paused job was due, so resuming puts it back; and when a started run is over.
    private var pausedNext: [String: Date] = [:]
    private var runningUntil: [String: Date] = [:]
    private var pendingJob: [String: String] = [:]
    private var counter = 0

    private static func ago(_ hours: Double) -> Date { Date.now.addingTimeInterval(-hours * 3600) }
    private static func ahead(_ hours: Double) -> Date { Date.now.addingTimeInterval(hours * 3600) }

    private static func seedRuns() -> [String: [JobRun]] {
        [
            "job_mail": [
                JobRun(id: "run_m3", at: ago(26), result: .done, summary: "Filed 12 emails", activityIds: ["atv_1"]),
                JobRun(id: "run_m2", at: ago(50), result: .asked, summary: "Wants to file mail from a new sender", proposalIds: ["prop_x"]),
                JobRun(id: "run_m1", at: ago(74), result: .failed, summary: "The mail connection was offline"),
            ],
            "job_plants": [JobRun(id: "run_p1", at: ago(20), result: .done, summary: "Reminded you to water the fern")],
            "job_checkin": [JobRun(id: "run_c1", at: ago(24), result: .skipped, summary: "June was paused")],
        ]
    }

    private static func seed() -> [Job] {
        let runs = seedRuns()
        return [
            Job(id: "job_mail", kind: .task, title: "Morning mail sweep", prompt: "File my newsletters", when: "Weekdays at 7:30",
                repeatEvery: .weekdays, nextAt: ahead(10), last: runs["job_mail"]?.first, grantIds: ["grt_1"], acts: .acts, by: "you",
                canChange: true, canDelete: true, createdAt: ago(300)),
            Job(id: "job_plants", kind: .reminder, title: "Water the plants", when: "Every day at 8:00", repeatEvery: .daily,
                nextAt: ahead(11), last: runs["job_plants"]?.first, acts: .tells, by: "you", canChange: true, canDelete: true,
                createdAt: ago(200)),
            Job(id: "job_checkin", kind: .checkIn, title: "Morning check-in", when: "Every day at 7:45", nextAt: ahead(10),
                last: runs["job_checkin"]?.first, acts: .tells, by: "june", canChange: false, canDelete: false, createdAt: ago(900)),
            Job(id: "job_library", kind: .app, title: "Library: sync due dates", when: "Every 6 hours", nextAt: ahead(3), acts: .asks,
                appId: "app_library", by: "june", canChange: false, canDelete: false, createdAt: ago(100)),
            Job(id: "job_nightly", kind: .nightly, title: "Nightly learning", when: "Every night at 2:00", nextAt: ahead(18), acts: .acts,
                by: "june", canChange: false, canDelete: false, createdAt: ago(1200)),
        ]
    }

    func reset() { locked { jobs = Self.seed(); runs = Self.seedRuns(); pending = [:]; pendingJob = [:]; pausedNext = [:]; runningUntil = [:] } }  // the counter keeps going: a proposal id is never used twice

    /// A run that was started is over after a moment: the job stops running and its last run is the new one.
    private func settleRuns() {
        let now = Date.now
        for (id, until) in runningUntil where until <= now {
            runningUntil[id] = nil
            if let i = jobs.firstIndex(where: { $0.id == id }) { jobs[i].running = nil }
        }
    }

    /// Soonest first, paused ones last.
    func list() -> [Job] {
        locked { settleRuns(); return jobs.sorted { a, b in
            if a.paused != b.paused { return !a.paused }
            return (a.nextAt ?? .distantFuture) < (b.nextAt ?? .distantFuture)
        } }
    }

    func runList(_ id: String, before: String?, limit: Int) -> JobRuns? {
        locked {
            guard jobs.contains(where: { $0.id == id }) else { return nil }
            let all = runs[id] ?? []
            let start = before.flatMap { b in all.firstIndex { $0.id == b }.map { $0 + 1 } } ?? 0
            let page = Array(all.dropFirst(start).prefix(limit))
            return JobRuns(items: page, more: start + page.count < all.count ? true : nil)
        }
    }

    enum Outcome { case job(Job), proposal(Job, Proposal), notFound, cantChange }

    func patch(_ id: String, _ change: JobPatch) -> Outcome {
        locked {
            guard let i = jobs.firstIndex(where: { $0.id == id }) else { return .notFound }
            // Pause and resume apply at once, on any job. Pausing an app's job pauses its background part only.
            if let paused = change.paused {
                if paused, !jobs[i].paused { pausedNext[id] = jobs[i].nextAt; jobs[i].nextAt = nil }
                if !paused, jobs[i].paused { jobs[i].nextAt = pausedNext.removeValue(forKey: id) ?? Self.ahead(3) }
                jobs[i].paused = paused
            }
            let touchesWhat = change.at != nil || change.repeatEvery != nil || change.prompt != nil
            guard touchesWhat else { return .job(jobs[i]) }
            guard jobs[i].canChange == true else { return .cantChange }
            if jobs[i].acts == .acts {
                counter += 1
                let pid = "prop_job_\(counter)"
                var p = Proposal(id: pid, kind: .other, title: "Change \(jobs[i].title)", summary: "June asks before changing a job that acts.",
                                 details: [.init(label: "Job", value: jobs[i].title)], revision: 1, expiresAt: Date.now.addingTimeInterval(3600))
                p = MockSigning.withIntent(p)
                pending[pid] = change; pendingJob[pid] = id
                MockState.shared.adopt(p)
                return .proposal(jobs[i], p)
            }
            apply(change, at: i)
            return .job(jobs[i])
        }
    }

    private func apply(_ change: JobPatch, at i: Int) {
        if let prompt = change.prompt { jobs[i].prompt = prompt }
        if let repeatEvery = change.repeatEvery { jobs[i].repeatEvery = repeatEvery }
        if let text = change.at, let date = ISO8601DateFormatter().date(from: text) { jobs[i].at = date; jobs[i].nextAt = date }
    }

    func approved(_ proposalID: String) {
        locked {
            guard let change = pending.removeValue(forKey: proposalID), let jobID = pendingJob.removeValue(forKey: proposalID),
                  let i = jobs.firstIndex(where: { $0.id == jobID }) else { return }
            apply(change, at: i)
        }
    }

    func run(_ id: String) -> Job? {
        locked {
            guard let i = jobs.firstIndex(where: { $0.id == id }) else { return nil }
            counter += 1
            let run = JobRun(id: "run_now_\(counter)", at: .now, result: .done, summary: "Ran when asked")
            runs[id, default: []].insert(run, at: 0)
            jobs[i].last = run
            // The answer is the job as the run starts. It is over a moment later.
            runningUntil[id] = Date.now.addingTimeInterval(0.3)
            var started = jobs[i]
            started.running = true
            jobs[i].running = true
            return started
        }
    }

    enum Removal { case removed, notFound, cantDelete }
    func remove(_ id: String) -> Removal {
        locked {
            guard let job = jobs.first(where: { $0.id == id }) else { return .notFound }
            guard job.canDelete == true else { return .cantDelete }
            jobs.removeAll { $0.id == id }
            return .removed
        }
    }
}

extension MockJuneAPI {
    private static let jobNotFound = JuneAPIError.server(status: 404, code: "not_found", message: "Not found")

    func jobs() async throws -> [Job] {
        try? await Task.sleep(nanoseconds: 80_000_000)
        return MockJobsState.shared.list()
    }

    func jobRuns(id: String, before: String?, limit: Int) async throws -> JobRuns {
        try? await Task.sleep(nanoseconds: 60_000_000)
        guard let page = MockJobsState.shared.runList(id, before: before, limit: limit) else { throw Self.jobNotFound }
        return page
    }

    func patchJob(id: String, patch: JobPatch) async throws -> JobChange {
        try? await Task.sleep(nanoseconds: 100_000_000)
        switch MockJobsState.shared.patch(id, patch) {
        case .job(let job): return JobChange(job: job, proposal: nil)
        case .proposal(let job, let proposal): return JobChange(job: job, proposal: proposal)
        case .notFound: throw Self.jobNotFound
        case .cantChange: throw JuneAPIError.server(status: 409, code: "conflict", message: "That job is changed where it is made")
        }
    }

    func runJob(id: String) async throws -> Job {
        try? await Task.sleep(nanoseconds: 100_000_000)
        guard let job = MockJobsState.shared.run(id) else { throw Self.jobNotFound }
        return job
    }

    func deleteJob(id: String) async throws {
        try? await Task.sleep(nanoseconds: 100_000_000)
        switch MockJobsState.shared.remove(id) {
        case .removed: return
        case .notFound: throw Self.jobNotFound
        case .cantDelete: throw JuneAPIError.server(status: 409, code: "conflict", message: "That job can't be deleted. Pause it instead")
        }
    }
}
