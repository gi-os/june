import Foundation

// The stream and jobs (contract 0.11).

// MARK: The stream

/// What marks a Today card as one June brought up herself.
struct StreamInfo: Codable, Hashable, Sendable {
    enum From: String, LenientEnum, Sendable {
        case checkIn = "check_in", recap, suggestion, app, followUp = "follow_up", overnight, job
        static var fallback: From { .suggestion }
    }
    enum Priority: String, LenientEnum, Sendable {
        case low, normal, high
        static var fallback: Priority { .normal }
    }
    struct App: Codable, Hashable, Sendable {
        var id: String
        var title: String
        var pebble: Pebble?
    }

    var from: From
    var priority: Priority?
    /// June checked that every name, number and date in her text is in the sources. False, or left out, means she couldn't.
    var checked: Bool?
    var app: App?
    var noteId: String?
    var jobId: String?
    /// You chose Keep: the card stays until you remove it.
    var kept: Bool?

    var isChecked: Bool { checked == true }
    var isKept: Bool { kept == true }

    init(from: From, priority: Priority? = nil, checked: Bool? = nil, app: App? = nil, noteId: String? = nil, jobId: String? = nil,
         kept: Bool? = nil) {
        self.from = from; self.priority = priority; self.checked = checked; self.app = app
        self.noteId = noteId; self.jobId = jobId; self.kept = kept
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        from = (try? c.decode(From.self, forKey: .from)) ?? .suggestion
        priority = try? c.decodeIfPresent(Priority.self, forKey: .priority)
        checked = try? c.decodeIfPresent(Bool.self, forKey: .checked)
        app = try? c.decodeIfPresent(App.self, forKey: .app)
        noteId = try? c.decodeIfPresent(String.self, forKey: .noteId)
        jobId = try? c.decodeIfPresent(String.self, forKey: .jobId)
        kept = try? c.decodeIfPresent(Bool.self, forKey: .kept)
    }
}

enum StreamAction {
    /// The fixed ids of the two choices on every stream card.
    static let keep = "act_keep"
    static let notNow = "act_not_now"
}

// MARK: Jobs

/// One job June runs on her own.
struct Job: Codable, Hashable, Sendable, Identifiable {
    enum Kind: String, LenientEnum, Sendable {
        case reminder, task, checkIn = "check_in", app, nightly, other
        static var fallback: Kind { .other }
    }
    enum Repeat: String, LenientEnum, Sendable {
        case once, daily, weekdays, weekly
        static var fallback: Repeat { .once }
    }
    /// What a run may do: only tell you, ask (propose), or act under its grants.
    enum Acts: String, LenientEnum, Sendable {
        case tells, asks, acts
        static var fallback: Acts { .asks }
    }

    var id: String
    var kind: Kind
    var title: String
    var prompt: String?
    /// When it runs, in words: "Weekdays at 7:30".
    var when: String
    var at: Date?
    var repeatEvery: Repeat?
    var nextAt: Date?
    var paused: Bool
    var running: Bool?
    var last: JobRun?
    var grantIds: [String]?
    var acts: Acts
    var appId: String?
    var by: String?
    var canChange: Bool?
    var canDelete: Bool?
    var createdAt: Date?

    private enum CodingKeys: String, CodingKey {
        case id, kind, title, prompt, when, at, repeatEvery = "repeat", nextAt, paused, running, last, grantIds, acts, appId, by,
             canChange, canDelete, createdAt
    }

    init(id: String, kind: Kind, title: String, prompt: String? = nil, when: String, at: Date? = nil, repeatEvery: Repeat? = nil,
         nextAt: Date? = nil, paused: Bool = false, running: Bool? = nil, last: JobRun? = nil, grantIds: [String]? = nil,
         acts: Acts = .tells, appId: String? = nil, by: String? = nil, canChange: Bool? = true, canDelete: Bool? = true,
         createdAt: Date? = nil) {
        self.id = id; self.kind = kind; self.title = title; self.prompt = prompt; self.when = when; self.at = at
        self.repeatEvery = repeatEvery; self.nextAt = nextAt; self.paused = paused; self.running = running; self.last = last
        self.grantIds = grantIds; self.acts = acts; self.appId = appId; self.by = by; self.canChange = canChange
        self.canDelete = canDelete; self.createdAt = createdAt
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        kind = (try? c.decode(Kind.self, forKey: .kind)) ?? .other
        title = try c.decode(String.self, forKey: .title)
        prompt = try? c.decodeIfPresent(String.self, forKey: .prompt)
        when = try c.decodeIfPresent(String.self, forKey: .when) ?? ""
        at = try? c.decodeIfPresent(Date.self, forKey: .at)
        repeatEvery = try? c.decodeIfPresent(Repeat.self, forKey: .repeatEvery)
        nextAt = try? c.decodeIfPresent(Date.self, forKey: .nextAt)
        paused = (try? c.decodeIfPresent(Bool.self, forKey: .paused)) ?? false
        running = try? c.decodeIfPresent(Bool.self, forKey: .running)
        last = try? c.decodeIfPresent(JobRun.self, forKey: .last)
        grantIds = try? c.decodeIfPresent([String].self, forKey: .grantIds)
        acts = (try? c.decode(Acts.self, forKey: .acts)) ?? .asks
        appId = try? c.decodeIfPresent(String.self, forKey: .appId)
        by = try? c.decodeIfPresent(String.self, forKey: .by)
        canChange = try? c.decodeIfPresent(Bool.self, forKey: .canChange)
        canDelete = try? c.decodeIfPresent(Bool.self, forKey: .canDelete)
        createdAt = try? c.decodeIfPresent(Date.self, forKey: .createdAt)
    }
}

/// One run of a job.
struct JobRun: Codable, Hashable, Sendable, Identifiable {
    enum Result: String, LenientEnum, Sendable {
        case running, done, failed, skipped, asked
        static var fallback: Result { .done }
    }
    var id: String
    var at: Date
    var result: Result
    var summary: String?
    var taskId: String?
    var activityIds: [String]?
    var proposalIds: [String]?
}

/// `GET /jobs/{id}/runs`.
struct JobRuns: Codable, Hashable, Sendable {
    var items: [JobRun]
    var more: Bool?
}

/// `PATCH /jobs/{id}`: only what changes.
struct JobPatch: Encodable, Sendable, Equatable {
    var paused: Bool?
    var at: String?
    var repeatEvery: Job.Repeat?
    var prompt: String?

    private enum CodingKeys: String, CodingKey { case paused, at, repeatEvery = "repeat", prompt }
}

/// What `PATCH /jobs/{id}` answers: the job, and a `job.change` proposal to sign when it acts on its own.
struct JobChange: Codable, Hashable, Sendable {
    var job: Job
    var proposal: Proposal?
}
