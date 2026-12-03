import CryptoKit
import Foundation
import LocalAuthentication
import Security

/// The phone's two signing keys for one server (contract 0.10, Device keys).
///
/// - `tap` proves an approval came from this phone. It signs after a tap, with no check.
/// - `auth` needs Face ID, Touch ID or the passcode for every signature, with no reuse window.
///
/// On a phone both live in the Secure Enclave: the private halves never leave it, and what the app keeps (in the
/// Keychain, this device only, so not in backups) is a blob only this phone's Secure Enclave can use. New keys are made
/// for each pairing. The simulator has no Secure Enclave; see `TestOnlySoftwareKeys`.
struct PhoneKeys: Sendable {
    enum Kind: String, Codable, Sendable {
        case secureEnclave
        /// Debug builds on the simulator only.
        case testOnlySoftware
    }

    let kind: Kind
    /// What the app keeps to use the keys again: Secure Enclave blobs, or test keys' raw bytes.
    let tapBlob: Data
    let authBlob: Data
    /// The public halves, each the 65-byte uncompressed point.
    let tapPublic: Data
    let authPublic: Data

    /// What `POST /pair` and `PUT /devices/keys` send.
    var publicKeys: DeviceKeys {
        DeviceKeys(tap: ApprovalBytes.publicKeyText(tapPublic), auth: ApprovalBytes.publicKeyText(authPublic))
    }

    enum Failure: Error, Equatable {
        /// No Secure Enclave, and this build has no other way to make keys.
        case unavailable
        case couldNotMake
        /// The person cancelled Face ID or the passcode.
        case cancelled
        /// The phone has no passcode, so the `auth` key can't be used.
        case noPasscode
        case couldNotSign
    }

    // MARK: Making keys

    /// Two new keys. On the simulator in a Debug build, software keys; anywhere else, the Secure Enclave or nothing.
    static func make() throws -> PhoneKeys {
        #if DEBUG && targetEnvironment(simulator)
        return TestOnlySoftwareKeys.make()
        #else
        guard SecureEnclave.isAvailable else { throw Failure.unavailable }
        do {
            let tap = try SecureEnclave.P256.Signing.PrivateKey(compactRepresentable: false,
                                                                 accessControl: try accessControl(for: .tap))
            let auth = try SecureEnclave.P256.Signing.PrivateKey(compactRepresentable: false,
                                                                  accessControl: try accessControl(for: .auth))
            return PhoneKeys(kind: .secureEnclave, tapBlob: tap.dataRepresentation, authBlob: auth.dataRepresentation,
                             tapPublic: tap.publicKey.x963Representation, authPublic: auth.publicKey.x963Representation)
        } catch {
            throw Failure.couldNotMake
        }
        #endif
    }

    /// `tap`: usable whenever the phone is unlocked. `auth`: also needs the person, every time.
    static func accessControl(for tier: ApprovalTier) throws -> SecAccessControl {
        let flags: SecAccessControlCreateFlags = tier == .auth ? [.privateKeyUsage, .userPresence] : [.privateKeyUsage]
        guard let access = SecAccessControlCreateWithFlags(kCFAllocatorDefault, kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
                                                           flags, nil) else { throw Failure.couldNotMake }
        return access
    }

    // MARK: Signing

    /// Signs `bytes` with the key for `tier` and returns the raw 64-byte `r ‖ s`. For `auth`, asks for Face ID, Touch ID or
    /// the passcode first, with `reason` in the prompt. A fresh check each time: nothing is reused between approvals.
    func sign(_ bytes: Data, with tier: ApprovalTier, reason: String) async throws -> Data {
        switch kind {
        case .secureEnclave:
            return try await Self.signInSecureEnclave(bytes, blob: tier == .auth ? authBlob : tapBlob, tier: tier, reason: reason)
        case .testOnlySoftware:
            #if DEBUG && targetEnvironment(simulator)
            return try await TestOnlySoftwareKeys.sign(bytes, blob: tier == .auth ? authBlob : tapBlob, tier: tier, reason: reason)
            #else
            throw Failure.unavailable
            #endif
        }
    }

    /// Runs off the main thread: the Secure Enclave call can wait on the person.
    @concurrent
    private static func signInSecureEnclave(_ bytes: Data, blob: Data, tier: ApprovalTier, reason: String) async throws -> Data {
        let context = LAContext()
        context.touchIDAuthenticationAllowableReuseDuration = 0
        if tier == .auth {
            // Asking here, rather than inside the signing call, gives a clean "cancelled" and the reason in the prompt.
            do {
                _ = try await context.evaluateAccessControl(try accessControl(for: .auth), operation: .useKeySign,
                                                            localizedReason: reason)
            } catch {
                throw Self.failure(from: error)
            }
        }
        do {
            let key = try SecureEnclave.P256.Signing.PrivateKey(dataRepresentation: blob, authenticationContext: context)
            return try key.signature(for: bytes).rawRepresentation
        } catch {
            throw Self.failure(from: error)
        }
    }

    static func failure(from error: Error) -> Failure {
        if let known = error as? Failure { return known }
        if let la = error as? LAError {
            switch la.code {
            case .userCancel, .appCancel, .systemCancel, .userFallback: return .cancelled
            case .passcodeNotSet: return .noPasscode
            default: return .couldNotSign
            }
        }
        return .couldNotSign
    }
}

// MARK: - Where the keys are kept

/// The keys for each server, with whether that server has them. Kept in the Keychain on this device only, next to the
/// token, under the same normalized address. Sample data keeps its keys in memory.
enum PhoneKeyStore {
    struct Record: Codable, Sendable {
        var kind: PhoneKeys.Kind
        var tap: Data
        var auth: Data
        var tapPublic: Data
        var authPublic: Data
        /// The server took the public keys (`POST /pair` with keys on a 0.10 server, or `PUT /devices/keys`).
        var sent: Bool
        /// The server said this phone can't approve until a device that signs lets it in.
        var waiting: Bool

        init(_ keys: PhoneKeys, sent: Bool, waiting: Bool) {
            kind = keys.kind; tap = keys.tapBlob; auth = keys.authBlob
            tapPublic = keys.tapPublic; authPublic = keys.authPublic
            self.sent = sent; self.waiting = waiting
        }

        var keys: PhoneKeys {
            PhoneKeys(kind: kind, tapBlob: tap, authBlob: auth, tapPublic: tapPublic, authPublic: authPublic)
        }
    }

    /// Whose keys: sample data's, or one server's. A server is named by its address normalized exactly once, the way
    /// its token is: normalizing again could change it (each pass drops one trailing `/v1`).
    enum Slot: Hashable, Sendable {
        case sample
        /// An address that is already normalized, such as `AppStore.activeServer`.
        case server(String)

        /// A server by the address as typed or linked: normalized here, once.
        static func server(address: String) -> Slot { .server(HTTPJuneAPI.normalizedAddress(address)) }

        /// The Keychain account. Sample data has none: its keys stay in memory.
        var account: String? {
            switch self {
            case .sample: nil
            case .server(let address): "approvalKeys|" + address
            }
        }
    }

    /// Sample data's keys, and what was read from the Keychain (screens ask often).
    @MainActor private static var inMemory: [Slot: Record?] = [:]

    @MainActor
    static func record(for slot: Slot) -> Record? {
        if let known = inMemory[slot] { return known }
        guard let account = slot.account else { return nil }
        let found = Keychain.get(account).flatMap { Data(base64Encoded: $0) }.flatMap { try? JSONDecoder().decode(Record.self, from: $0) }
        inMemory[slot] = .some(found)
        return found
    }

    @MainActor
    static func save(_ record: Record, for slot: Slot) {
        inMemory[slot] = .some(record)
        guard let account = slot.account, let data = try? JSONEncoder().encode(record) else { return }
        Keychain.set(data.base64EncodedString(), for: account)
    }

    @MainActor
    static func remove(for slot: Slot) {
        inMemory[slot] = .some(nil)
        if let account = slot.account { Keychain.remove(account) }
    }
}

#if DEBUG && targetEnvironment(simulator)
// MARK: - Test only

/// TEST ONLY: software P-256 keys for the simulator, which has no Secure Enclave. Compiled only into Debug builds for the
/// simulator, so a Release build, or any build for a phone, can't reach it.
///
/// The `auth` key stands in for Face ID with the same checks the app used before signing existed: `-JuneSkipDeviceAuth YES`
/// skips it (UI tests can't type a passcode), `-JuneDeviceCheck cancel` acts as if the person cancelled, and otherwise it
/// asks the simulator's device check when it has one.
enum TestOnlySoftwareKeys {
    static func make() -> PhoneKeys {
        let tap = P256.Signing.PrivateKey(compactRepresentable: false)
        let auth = P256.Signing.PrivateKey(compactRepresentable: false)
        return PhoneKeys(kind: .testOnlySoftware, tapBlob: tap.rawRepresentation, authBlob: auth.rawRepresentation,
                         tapPublic: tap.publicKey.x963Representation, authPublic: auth.publicKey.x963Representation)
    }

    @concurrent
    static func sign(_ bytes: Data, blob: Data, tier: ApprovalTier, reason: String) async throws -> Data {
        if tier == .auth {
            let defaults = UserDefaults.standard
            if defaults.string(forKey: "JuneDeviceCheck") == "cancel" { throw PhoneKeys.Failure.cancelled }
            if !defaults.bool(forKey: "JuneSkipDeviceAuth") {
                let context = LAContext()
                var error: NSError?
                if context.canEvaluatePolicy(.deviceOwnerAuthentication, error: &error) {
                    do { _ = try await context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason) } catch {
                        throw PhoneKeys.failure(from: error)
                    }
                }
            }
        }
        guard let key = try? P256.Signing.PrivateKey(rawRepresentation: blob),
              let signature = try? key.signature(for: bytes) else { throw PhoneKeys.Failure.couldNotSign }
        return signature.rawRepresentation
    }
}
#endif
