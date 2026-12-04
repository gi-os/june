import Foundation
import Observation

/// What June does on her own, and when (contract 0.11, Jobs).
@MainActor
@Observable
final class JobsStore {
    private(set) var jobs: [Job] = []
    /// The runs loaded for a job, newest first.
    private(set) var runs: [String: [JobRun]] = [:]
    /// Nil until the first answer. False on a server older than 0.11: the row hides.
    private(set) var available: Bool?
    private(set) var isLoading = false
    /// What is being changed right now: a job id.
    private(set) var working: Set<String> = []
    var errorMessage: String?

    @ObservationIgnored private let resolveAPI: @MainActor () -> (any JuneAPI)?
    @ObservationIgnored private var generation = 0
    init(app: AppStore) { resolveAPI = { [unowned app] in app.api } }
    init(api: any JuneAPI) { resolveAPI = { api } }

    func reset() { jobs = []; runs = [:]; available = nil; working = []; errorMessage = nil; generation += 1 }

    private func client() throws -> any JuneAPI {
        guard let api = resolveAPI() else { throw JuneAPIError.notConfigured }
        return api
    }

    private func fail(_ error: Error) {
        if !error.isCancellation { errorMessage = error.userMessage }
    }

    func load() async {
        guard resolveAPI() != nil else { return }
        let mine = generation
        isLoading = true
        defer { isLoading = false }
        do {
            let list = try await client().jobs()
            guard mine == generation else { return }
            jobs = list
            available = true
            errorMessage = nil
        } catch {
            guard mine == generation, !error.isCancellation else { return }
            if case JuneAPIError.server(let status, _, _) = error, status == 404 { available = false; return }
            fail(error)
        }
    }

    func loadRuns(_ job: Job) async {
        let mine = generation
        do {
            let page = try await client().jobRuns(id: job.id, before: nil, limit: 20)
            guard mine == generation else { return }
            runs[job.id] = page.items
        } catch { fail(error) }
    }

    private func replace(_ job: Job) {
        if let i = jobs.firstIndex(where: { $0.id == job.id }) { jobs[i] = job }
    }

    /// Pausing and resuming apply at once.
    func setPaused(_ paused: Bool, for job: Job) async {
        guard !Self.isReadOnly(job), !working.contains(job.id) else { return }
        working.insert(job.id)
        defer { working.remove(job.id) }
        do {
            let answer = try await client().patchJob(id: job.id, patch: JobPatch(paused: paused))
            replace(answer.job)
            errorMessage = nil
            await load()    // the order changes: paused ones go last
        } catch { fail(error) }
    }

    /// Starts a run as if its time had come.
    func runNow(_ job: Job) async {
        guard !Self.isReadOnly(job), !working.contains(job.id) else { return }
        working.insert(job.id)
        defer { working.remove(job.id) }
        do {
            replace(try await client().runJob(id: job.id))
            errorMessage = nil
            await loadRuns(job)
        } catch { fail(error) }
    }

    /// While a started run is going, looks again at the job and its runs until it is over, so Run now comes back and the
    /// result shows. Stops when the run ends, the screen goes (the caller's task is cancelled) or the connection changes.
    func followRun(id: String, every pause: Duration = .seconds(2), upTo times: Int = 60) async {
        let mine = generation
        for _ in 0..<times {
            guard jobs.first(where: { $0.id == id })?.running == true else { return }
            do { try await Task.sleep(for: pause) } catch { return }
            guard mine == generation, let api = try? client() else { return }
            guard let fresh = try? await api.jobs() else { continue }
            guard let job = fresh.first(where: { $0.id == id }) else { jobs = fresh; return }
            // The runs come in before the job says it stopped. The screen starts and stops this by the job's running
            // state, so publishing that first could cancel the fetch of the final result.
            if let page = try? await api.jobRuns(id: id, before: nil, limit: 20), mine == generation { runs[id] = page.items }
            guard mine == generation else { return }
            jobs = fresh
            available = true
            if job.running != true { return }
        }
    }

    /// Whether Delete is offered: app jobs, check-ins and the nightly work can't be deleted.
    static func canDelete(_ job: Job) -> Bool { job.canDelete == true }

    /// An app's background part and the nightly work are listed for reading. The server answers 409 to Pause, Run now and Delete
    /// on them: an app is paused on the app's own page, and the nightly work is set up on the home server.
    static func isReadOnly(_ job: Job) -> Bool { job.kind == .app || job.kind == .nightly }

    func delete(_ job: Job) async {
        guard Self.canDelete(job), !working.contains(job.id) else { return }
        working.insert(job.id)
        defer { working.remove(job.id) }
        do {
            try await client().deleteJob(id: job.id)
            jobs.removeAll { $0.id == job.id }
            runs[job.id] = nil
            errorMessage = nil
        } catch {
            fail(error)
            await load()    // it may be gone already
        }
    }
}

/// Words for jobs, kept apart so they can be tested.
enum JobText {
    static func result(_ result: JobRun.Result) -> String {
        switch result {
        case .running: "Running"
        case .done: "Done"
        case .failed: "Failed"
        case .skipped: "Skipped"
        case .asked: "Asked you"
        }
    }

    /// "Paused", "Next in 3 hours", "Running now", or "Won't run again" for a one-time job that is done. Nil when there is
    /// no next time and the job still repeats: the check-in has none, and its "Runs" line says when.
    static func next(_ job: Job, now: Date = .now) -> String? {
        if job.paused { return "Paused" }
        guard let at = job.nextAt else {
            if job.running == true { return "Running now" }
            return job.repeatEvery == .once ? "Won't run again" : nil
        }
        return "Next " + relative(at, now: now)
    }

    /// What a run of the job may do.
    static func acts(_ job: Job) -> String {
        switch job.acts {
        case .tells: "Tells you"
        case .asks: "Asks you first"
        case .acts: "Acts without asking"
        }
    }

    /// "Done, 26 hours ago. Filed 12 emails".
    static func runLine(_ run: JobRun, now: Date = .now) -> String {
        var line = "\(result(run.result)), \(relative(run.at, now: now))"
        if let summary = run.summary, !summary.isEmpty { line += ". " + summary }
        return line
    }

    /// Where a row that is only listed here is looked after.
    static func readOnlyNote(_ job: Job) -> String {
        job.kind == .nightly
            ? "The nightly work is set up on your home server."
            : "Pause or resume this on the app's own page."
    }

    static func kind(_ job: Job) -> String {
        switch job.kind {
        case .reminder: "Reminder"
        case .task: "Task"
        case .checkIn: "Check-in"
        case .app: "App"
        case .nightly: "Nightly work"
        case .other: "Job"
        }
    }

    static func relative(_ date: Date, now: Date = .now, locale: Locale = .autoupdatingCurrent) -> String {
        let f = RelativeDateTimeFormatter()
        f.locale = locale
        f.unitsStyle = .full
        return f.localizedString(for: date, relativeTo: now)
    }

    /// One sentence for VoiceOver.
    static func spoken(_ job: Job, now: Date = .now) -> String {
        [job.title, kind(job), job.when, next(job, now: now), job.last.map { "Last run: " + runLine($0, now: now) }]
            .compactMap { $0 }.joined(separator: ". ")
    }
}
