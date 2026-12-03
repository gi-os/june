import UIKit

/// A silent push that says the phone has tasks (`{"june": {"tasks": true}}`) wakes the app; this does them and tells iOS
/// how it went. `JuneApp` installs it as `PushWake.handler`.
extension PhoneTasks {
    @MainActor static func wake(_ userInfo: [AnyHashable: Any]) async -> UIBackgroundFetchResult {
        guard wants(userInfo) else { return .noData }
        return result(for: await run())
    }

    /// What iOS is told: a task that failed, something done, or nothing to do.
    static func result(for outcome: PhoneTaskOutcome) -> UIBackgroundFetchResult {
        if outcome.failed > 0 { return .failed }
        return outcome.done > 0 ? .newData : .noData
    }
}
