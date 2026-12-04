import Foundation
import LocalAuthentication
import os

/// What this device asks for to approve something: its own biometry, or the passcode when none is set up. The app's lines
/// take their word from here (an iPhone with Face ID says Face ID, the iPhone Duo and a Mac say Touch ID), never from the
/// device's model. Server text cannot know the device, so the app shows no server line that names one of these.
enum Biometry: Equatable, Sendable, CaseIterable {
    case faceID, touchID, opticID, passcode

    /// From what the system answered. `usable` is whether it can check that biometry now: false with none on the device or
    /// none set up, and the system then asks for the passcode.
    init(_ type: LABiometryType, usable: Bool) {
        guard usable else { self = .passcode; return }
        switch type {
        case .faceID: self = .faceID
        case .touchID: self = .touchID
        case .opticID: self = .opticID
        default: self = .passcode
        }
    }

    /// How it is said in a line: "Face ID", "Touch ID", "Optic ID" or "your passcode".
    var name: String {
        switch self {
        case .faceID: "Face ID"
        case .touchID: "Touch ID"
        case .opticID: "Optic ID"
        // What the system asks for with no biometry: a passcode on an iPhone or iPad, the login password on a Mac.
        case .passcode: ProcessInfo.processInfo.isMacCatalystApp ? "your password" : "your passcode"
        }
    }

    // MARK: This device

    private struct Reading { var value: Biometry?; var at: Date }
    private static let reading = OSAllocatedUnfairLock(initialState: Reading(value: nil, at: .distantPast))

    /// The device as it is, asked of the system now and then rather than for every line.
    static var current: Biometry {
        reading.withLock { state in
            if let value = state.value, Date.now.timeIntervalSince(state.at) < 10 { return value }
            let value = Biometry.fromSystem()
            state = Reading(value: value, at: .now)
            return value
        }
    }

    /// `biometryType` is only filled in once the context has been asked whether it can evaluate the policy.
    private static func fromSystem() -> Biometry {
        let context = LAContext()
        var error: NSError?
        let canUse = context.canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, error: &error)
        // Too many wrong tries lock the biometry for a while: it is still how this device approves.
        let lockedOut = error.flatMap { LAError.Code(rawValue: $0.code) } == .biometryLockout
        return Biometry(context.biometryType, usable: canUse || lockedOut)
    }
}
