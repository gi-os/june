import UIKit

/// A silent push that says the phone has tasks (`{"june": {"tasks": true}}`) wakes the app; this does them and tells iOS
/// how it went. `JuneApp` installs it as `PushWake.handler`.
extension PhoneTasks {
    /// iOS gives a silent push about 30 seconds. The answer goes back before that, whatever the network is doing.
    static let wakeBudget: Duration = .seconds(25)
    /// No new task starts in the last few seconds of the budget, so the one under way can finish and report.
    static let wakeQuietTime: Duration = .seconds(5)

    @MainActor static func wake(_ userInfo: [AnyHashable: Any], budget: Duration = wakeBudget,
                                work: @escaping @Sendable (Date) async -> PhoneTaskOutcome = { await PhoneTasks.run(until: $0) })
        async -> UIBackgroundFetchResult {
        guard wants(userInfo) else { return .noData }
        let stopStarting = Date().addingTimeInterval(max(0, seconds(budget) - seconds(wakeQuietTime)))
        let outcome = await First.of({ await work(stopStarting) }, orNilAfter: budget)
        // No outcome: the time ran out while a request was still waiting. Whatever isn't done stays queued on the server
        // (a task is reported only once it is done), and the work carries on until iOS suspends the app.
        guard let outcome else { return .failed }
        return result(for: outcome)
    }

    private static func seconds(_ d: Duration) -> TimeInterval {
        Double(d.components.seconds) + Double(d.components.attoseconds) / 1e18
    }

    /// What iOS is told: a task that failed, something done, or nothing to do.
    static func result(for outcome: PhoneTaskOutcome) -> UIBackgroundFetchResult {
        if outcome.failed > 0 { return .failed }
        return outcome.done > 0 ? .newData : .noData
    }
}

/// The first of some work and a timer to finish. The work is not cancelled when the timer wins (it may be waiting for a run
/// that other callers share), so this returns on time whatever the work is waiting for.
enum First {
    private final class Once: @unchecked Sendable {
        private let lock = NSLock()
        private var taken = false
        func take() -> Bool { lock.lock(); defer { lock.unlock() }; if taken { return false }; taken = true; return true }
    }

    static func of<T: Sendable>(_ work: @escaping @Sendable () async -> T, orNilAfter limit: Duration) async -> T? {
        await withCheckedContinuation { (continuation: CheckedContinuation<T?, Never>) in
            let once = Once()
            Task { let value = await work(); if once.take() { continuation.resume(returning: value) } }
            Task { try? await Task.sleep(for: limit); if once.take() { continuation.resume(returning: nil) } }
        }
    }
}
