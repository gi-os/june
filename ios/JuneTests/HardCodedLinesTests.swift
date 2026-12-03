import Foundation
import Testing
@testable import June

private func decode<T: Decodable>(_ type: T.Type, _ json: String) throws -> T {
    try JuneCoding.makeDecoder().decode(T.self, from: Data(json.utf8))
}

/// Lines that used to be fixed text or always true (issue 484).
struct JobNextLineTests {
    /// The real answer for the default Check-ins job: it has no `next_at`, no `at` and no `repeat`.
    @Test func theCheckInsJobHasNoNextLine() throws {
        let job = try decode(Job.self, """
        { "id": "checkins", "kind": "check_in", "title": "Check-ins", "when": "Looks every 30 minutes, 08:00 to 22:00",
          "paused": false, "acts": "tells", "by": "june", "can_change": false, "can_delete": false }
        """)
        #expect(job.nextAt == nil && JobText.next(job) == nil)
        #expect(!JobText.spoken(job).contains("run again"))
    }

    @Test func aPausedJobStillSaysPausedAndARunningOneSaysRunning() throws {
        var job = try decode(Job.self, #"{ "id": "checkins", "kind": "check_in", "title": "Check-ins", "when": "Looks every 30 minutes" }"#)
        job.paused = true
        #expect(JobText.next(job) == "Paused")
        job.paused = false; job.running = true
        #expect(JobText.next(job) == "Running now")
    }

    @Test func onlyAOneTimeJobThatIsDoneWontRunAgain() {
        var job = Job(id: "j", kind: .reminder, title: "Call Robin", when: "Dec 3, 14:00", repeatEvery: .once)
        #expect(JobText.next(job) == "Won't run again")
        job.repeatEvery = .daily
        #expect(JobText.next(job) == nil)
    }
}

@MainActor
struct LearnedHeaderTests {
    @Test func countsReadAsWordsUpToNineThenAsNumbers() {
        #expect(LearnedView.changesLine(0) == "Nothing learned yet. June looks for patterns overnight and lists them here.")
        #expect(LearnedView.changesLine(1) == "One change")
        #expect(LearnedView.changesLine(2) == "Two changes")
        #expect(LearnedView.changesLine(9) == "Nine changes")
        #expect(LearnedView.changesLine(10) == "10 changes")
        #expect(LearnedView.changesLine(12) == "12 changes")
    }

    @Test func theLineMakesNoPromiseAboutUndoing() {
        for count in [1, 3, 12] { #expect(!LearnedView.changesLine(count).contains("undone")) }
    }
}

struct SourceComingLaterTests {
    /// What `GET /setup` answers for Notes on a real server (`status` off, `detail` "Not built yet").
    @Test func aSourceTheServerHasNotBuiltIsComingLater() throws {
        let notes = try decode(Source.self, #"{ "id": "notes", "name": "Notes", "where": "mac", "status": "off", "detail": "Not built yet" }"#)
        #expect(notes.isNotBuiltYet && notes.isComingLater)
    }

    @Test func healthIsComingLaterWhateverTheServerSays() {
        #expect(Source(id: "health", name: "Health", where: .phone, status: .off).isComingLater)
    }

    @Test func otherSourcesKeepTheirButton() {
        #expect(!Source(id: "calendar", name: "Calendar", where: .phone, status: .off).isComingLater)
        #expect(!Source(id: "messages", name: "Messages", where: .mac, status: .error, detail: "Needs Full Disk Access").isComingLater)
    }
}
