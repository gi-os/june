import Foundation

/// This phone's signing keys for the connection in use (contract 0.10, Device keys and Moving to 0.10).
extension AppStore {
    /// Where the keys for the connection in use are kept. `activeServer` is already normalized.
    var keysSlot: PhoneKeyStore.Slot { useSampleData ? .sample : .server(activeServer) }

    /// Keys this phone can sign with on the connection in use: made, and taken by the server. Nil means approve the
    /// 0.9 way, unsigned (an older server, or a phone that couldn't make or send its keys yet).
    func signingKeys() -> PhoneKeyStore.Record? {
        guard let record = PhoneKeyStore.record(for: keysSlot), record.sent else { return nil }
        return record
    }

    /// New keys for a pairing. Nil when this phone can't make them; it then pairs the way older apps do, and tries again
    /// with `PUT /devices/keys` on a later launch.
    static func keysForPairing() async -> PhoneKeys? {
        await Task.detached { try? PhoneKeys.make() }.value
    }

    /// Keeps the keys made for a pairing next to its token. A 0.10 server answers with `device_id`, and then it has them.
    /// Without keys, any from an earlier pairing with this server go: they belong to a device the server has forgotten.
    func keep(_ keys: PhoneKeys?, for server: String, answer: PairResponse) {
        let slot = PhoneKeyStore.Slot.server(address: server)
        guard let keys else { PhoneKeyStore.remove(for: slot); return }
        PhoneKeyStore.save(.init(keys, sent: answer.deviceId != nil, waiting: answer.canApprove == false), for: slot)
    }

    /// What Settings says after pairing.
    nonisolated static func pairedNote(_ answer: PairResponse?) -> String {
        answer?.canApprove == false ? "Paired. To approve here, allow this phone on a device you already use." : "Paired."
    }

    /// A paired phone whose keys this server doesn't have yet (paired by an older app, or the server was older then)
    /// makes them if needed and sends them once with `PUT /devices/keys`. Runs on each load, and before signing.
    /// An older server answers 404 and the keys wait for the next try.
    func sendKeysIfNeeded() async {
        let server = keysSlot
        guard let api, useSampleData || (api as? HTTPJuneAPI)?.token != nil else { return }
        if let running = KeySending.running[server] { await running.value; return }
        let task = Task { @MainActor in
            defer { KeySending.running[server] = nil }
            var record = PhoneKeyStore.record(for: server)
            if record?.sent == true { return }
            if record == nil {
                guard let keys = await Self.keysForPairing() else { return }
                // Kept before sending, so a lost answer is retried with the same keys.
                record = .init(keys, sent: false, waiting: false)
                PhoneKeyStore.save(record!, for: server)
            }
            guard var current = record else { return }
            do {
                let device = try await api.sendDeviceKeys(current.keys.publicKeys)
                current.sent = true
                current.waiting = device.canApprove == false
            } catch JuneAPIError.server(_, "conflict", _) {
                current.sent = true   // it has keys already: these, from a try whose answer was lost
            } catch {
                return
            }
            // Only if nothing replaced this connection's keys meanwhile (a new pairing, or Forget).
            guard PhoneKeyStore.record(for: server)?.tapPublic == current.tapPublic else { return }
            PhoneKeyStore.save(current, for: server)
        }
        KeySending.running[server] = task
        await task.value
    }

    /// The server said this phone can approve now, or that it can't yet.
    func noteCanApprove(_ canApprove: Bool) {
        guard var record = PhoneKeyStore.record(for: keysSlot), record.sent, record.waiting == canApprove else { return }
        record.waiting = !canApprove
        PhoneKeyStore.save(record, for: keysSlot)
    }

    /// Forgets the keys for `server` (an address as typed), with its token.
    func forgetKeys(for server: String) { PhoneKeyStore.remove(for: .server(address: server)) }
}

/// One key upload at a time per server.
@MainActor
private enum KeySending {
    static var running: [PhoneKeyStore.Slot: Task<Void, Never>] = [:]
}
