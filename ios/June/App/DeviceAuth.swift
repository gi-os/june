import Foundation
import LocalAuthentication

/// Face ID, Touch ID or the passcode, before the phone sends an approval. One place for every approval that the
/// signed approval sheet doesn't cover (Desk approvals, an "always" answer to a cloud question).
enum DeviceAuth {
    enum Result: Equatable, Sendable {
        case confirmed
        /// The person backed out.
        case cancelled
        /// No passcode on the phone, so there is nothing to check against. Release builds refuse.
        case noPasscode
        case failed

        /// What to tell the person when the approval did not go out. Nil when they cancelled themselves.
        var message: String? {
            switch self {
            case .confirmed, .cancelled: nil
            case .noPasscode: "Set a passcode on this phone to approve this."
            case .failed: "Could not confirm it's you."
            }
        }
    }

    /// Replaced in tests. Gets the reason shown on the system sheet.
    nonisolated(unsafe) static var evaluator: @Sendable (String) async -> Result = { reason in await system(reason: reason) }

    static func confirm(_ reason: String) async -> Result {
        #if DEBUG
        // UI tests can't type the simulator's passcode: `-JuneSkipDeviceAuth YES` skips the system check.
        if LaunchFlags.bool("JuneSkipDeviceAuth") { return .confirmed }
        #endif
        return await evaluator(reason)
    }

    private static func system(reason: String) async -> Result {
        let context = LAContext()
        var error: NSError?
        guard context.canEvaluatePolicy(.deviceOwnerAuthentication, error: &error) else {
            #if DEBUG
            return .confirmed   // simulators and test devices have no passcode
            #else
            return .noPasscode
            #endif
        }
        do {
            return try await context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason) ? .confirmed : .cancelled
        } catch let error as LAError where error.code == .userCancel || error.code == .appCancel || error.code == .systemCancel {
            return .cancelled
        } catch {
            return .failed
        }
    }
}
