import Foundation
import Testing
@testable import June

/// One name for one thing (issue 485).
struct NamesTests {
    @Test func aRequestThatWaitsForYouIsNeedsYourOKOnTheDeskToo() {
        #expect(DeskTask.Status.needsYou.label == "Needs your OK")
        #expect(DeskTask.Status.working.label == "Working" && DeskTask.Status.done.label == "Done")
    }

    @Test func whatAJobMayDoUsesTheWordsOfTheRestOfTheApp() {
        func acts(_ value: Job.Acts) -> String { JobText.acts(Job(id: "j", kind: .task, title: "t", when: "", acts: value)) }
        #expect(acts(.tells) == "Tells you")
        #expect(acts(.asks) == "Asks you first")
        #expect(acts(.acts) == "Acts without asking")
    }
}
