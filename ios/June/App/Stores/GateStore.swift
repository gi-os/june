import Foundation
import Observation

/// The gate, the devices that hold a token, and how much June does on her own (contract 0.10). The screens read this.
@MainActor
@Observable
final class GateStore {
    private(set) var gate: Gate?
    private(set) var devices: [Device] = []
    private(set) var autonomy: Autonomy?
    /// Nil until the first answer. False when the server is older than 0.10 and has no gate: the screens hide.
    private(set) var available: Bool?
    /// Whether the server lists devices. Separate from the gate: a server can have one and not the other.
    private(set) var devicesAvailable: Bool?
    private(set) var isLoading = false
    /// What is being changed right now: `pause`, `resume`, a device id or a group id.
    private(set) var working: Set<String> = []
    var errorMessage: String?

    /// Gets a proposal that has to be signed (resuming, a looser setting). The app shows its sheet.
    @ObservationIgnored var onProposal: (@MainActor (Proposal) -> Void)?

    @ObservationIgnored private let resolveAPI: @MainActor () -> (any JuneAPI)?
    @ObservationIgnored private var generation = 0
    init(app: AppStore) { resolveAPI = { [unowned app] in app.api } }
    init(api: any JuneAPI) { resolveAPI = { api } }

    func reset() {
        gate = nil; devices = []; autonomy = nil; available = nil; devicesAvailable = nil; working = []; errorMessage = nil; generation += 1
    }

    private func client() throws -> any JuneAPI {
        guard let api = resolveAPI() else { throw JuneAPIError.notConfigured }
        return api
    }

    private func fail(_ error: Error) {
        if error.isCancellation { return }
        errorMessage = ProposalCheck.message(forGate: error) ?? error.userMessage
    }

    private static func isNotFound(_ error: Error) -> Bool {
        if case JuneAPIError.server(let status, _, _) = error { return status == 404 }
        return false
    }

    // MARK: Loading

    /// Loads the gate first: a server without one answers 404 and nothing else is asked.
    func load() async {
        let mine = generation
        isLoading = true
        defer { isLoading = false }
        do {
            let api = try client()
            let loaded = try await api.gate()
            guard mine == generation else { return }
            gate = loaded
            available = true
            errorMessage = nil
        } catch {
            guard mine == generation else { return }
            if Self.isNotFound(error) {
                // No gate here, but devices may be: ask for them on their own.
                available = false
                await loadDevices()
                return
            }
            fail(error)
            return
        }
        await loadDevices()
        await loadAutonomy()
    }

    func loadDevices() async {
        let mine = generation
        do {
            let list = try await client().devices()
            guard mine == generation else { return }
            devices = list
            devicesAvailable = true
        } catch {
            if Self.isNotFound(error) { if mine == generation { devicesAvailable = false } } else { fail(error) }
        }
    }

    func loadAutonomy() async {
        let mine = generation
        do {
            let value = try await client().autonomy()
            guard mine == generation else { return }
            autonomy = value
        } catch { if !Self.isNotFound(error) { fail(error) } }
    }

    // MARK: Pause and resume

    func pause() async {
        guard !working.contains("pause") else { return }
        working.insert("pause")
        defer { working.remove("pause") }
        do {
            gate = try await client().pauseGate(why: nil)
            errorMessage = nil
        } catch { fail(error) }
    }

    /// Asks to resume. The gate stays paused until the proposal in the answer is approved, so the sheet opens.
    func resume() async {
        guard !working.contains("resume"), gate?.hasProblem != true else { return }
        working.insert("resume")
        defer { working.remove("resume") }
        do {
            let answer = try await client().resumeGate()
            gate = answer.gate
            errorMessage = nil
            if let proposal = answer.proposal { onProposal?(proposal) }
        } catch { fail(error) }
    }

    // MARK: Devices

    /// Whether the list may offer Unpair for a device: not this phone (Forget this phone does that).
    static func canUnpair(_ device: Device) -> Bool { device.thisDevice != true }

    func unpair(_ device: Device) async {
        guard Self.canUnpair(device), !working.contains(device.id) else { return }
        working.insert(device.id)
        defer { working.remove(device.id) }
        do {
            try await client().unpairDevice(id: device.id)
            devices.removeAll { $0.id == device.id }
            errorMessage = nil
        } catch {
            fail(error)
            await loadDevices()   // it may already be gone
        }
    }

    // MARK: Autonomy

    /// Sets one group. A stricter choice applies at once. A looser one answers with a proposal, and the choice shown
    /// stays as it was until that is approved.
    func setChoice(_ choice: AutonomyChoice, for group: AutonomyGroup) async {
        guard choice != group.choice else { return }
        await patch(AutonomyPatch(groups: [.init(id: group.id, choice: choice)]), key: group.id)
    }

    func setSignedOnly(_ on: Bool) async { await patch(AutonomyPatch(signedOnly: on), key: "signed_only") }
    func setSendMail(_ on: Bool) async { await patch(AutonomyPatch(sendMail: on), key: "send_mail") }

    private func patch(_ change: AutonomyPatch, key: String) async {
        guard !working.contains(key) else { return }
        working.insert(key)
        defer { working.remove(key) }
        do {
            let answer = try await client().patchAutonomy(change)
            autonomy = answer.autonomy
            if let signedOnly = answer.autonomy.signedOnly { gate?.signedOnly = signedOnly }
            errorMessage = nil
            if let proposal = answer.proposal { onProposal?(proposal) }
        } catch {
            fail(error)
            await loadAutonomy()
        }
    }

    /// After a proposal sheet closes: it may have changed the gate or the settings.
    func refreshAfterApproval() async {
        guard available == true else { return }
        async let g: Void = refreshGate()
        async let a: Void = loadAutonomy()
        _ = await (g, a)
    }

    private func refreshGate() async {
        if let fresh = try? await client().gate() { gate = fresh }
    }
}

extension ProposalCheck {
    /// Words for a gate or settings answer that has its own code. Nil: use the error's own message.
    static func message(forGate error: Error) -> String? {
        guard case JuneAPIError.server(_, let code, _) = error else { return nil }
        switch code {
        case "wrong_scope": return "This phone's pairing can't change that. Pair it again in Settings."
        default: return nil
        }
    }
}
