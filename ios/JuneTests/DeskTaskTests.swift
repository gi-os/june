import Foundation
import Testing
@testable import June

/// Desk: the thread of one task is what its stream said, each line once, however often the page asks for it.
@MainActor
@Suite(.serialized)
struct DeskTaskThreadTests {
    /// `DeskStore` holds the app store without owning it, so the test keeps both.
    private func rig() -> (app: AppStore, store: DeskStore) {
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        return (app, DeskStore(app: app))
    }

    private func texts(_ thread: TaskThread) -> [String] {
        thread.items.map {
            switch $0 {
            case .step(_, let text): "step: \(text)"
            case .message(let m): "message: \(m.text)"
            case .approval(let id, _, _, _): "approval: \(id)"
            }
        }
    }

    @Test func aFinishedTaskShowsEachLineOnce() async {
        let rig = rig()
        await rig.store.follow("task_seed")
        let thread = rig.store.thread("task_seed")
        let lines = texts(thread)
        #expect(lines.filter { $0 == "step: Read your notes about the task" }.count == 1)
        #expect(lines.filter { $0 == "step: Moved the photos" }.count == 1)
        #expect(lines.filter { $0.hasPrefix("message: Done.") }.count == 1)
        #expect(thread.changes.count == 1 && thread.status == .done)
        withExtendedLifetime(rig.app) {}
    }

    @Test func twoReadingsAtOnceStillShowEachLineOnce() async {
        let rig = rig()
        await rig.store.follow("task_seed")
        let once = texts(rig.store.thread("task_seed"))
        let changes = rig.store.thread("task_seed").changes.count

        // The page is made anew while the first reading runs: both read the same stream from the start.
        let first = Task { await rig.store.follow("task_seed") }
        let second = Task { await rig.store.follow("task_seed") }
        await first.value
        await second.value
        let thread = rig.store.thread("task_seed")
        #expect(texts(thread) == once)
        #expect(thread.changes.count == changes)
        withExtendedLifetime(rig.app) {}
    }

    @Test func aReadingThatWasCancelledAddsNothingLater() async {
        let rig = rig()
        let reading = Task { await rig.store.follow("task_seed") }
        reading.cancel()
        await reading.value
        let after = texts(rig.store.thread("task_seed"))
        // A new reading starts clean and ends with the whole thread once.
        await rig.store.follow("task_seed")
        let whole = texts(rig.store.thread("task_seed"))
        #expect(after.count <= whole.count)
        #expect(whole.filter { $0 == "step: Moved the photos" }.count == 1)
        withExtendedLifetime(rig.app) {}
    }
}
