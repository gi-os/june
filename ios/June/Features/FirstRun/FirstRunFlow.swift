import Foundation
import Observation

/// What the guided first run says and decides, with no screen in it (issue 117): the install line, how a pairing link
/// is read from a scan or a paste, the steps, and what to tell someone when home can't be reached.
enum FirstRunHelp {
    /// The one line to run on the computer at home. It is the same line `docs/setup.md` gives.
    static var installCommand: String { AppLinks.installCommand }

    /// A pairing link from what the camera read or what was pasted: `june://pair?...` or the server's `/pair#code=...` page.
    /// Anything else is nil.
    static func link(from text: String) -> PairingLink? { PairingLink(text: text) }

    /// A note about not reaching home ("Could not reach the server…", "…find the server", "…connect securely…").
    private static func isAboutReaching(_ note: String) -> Bool {
        note.contains("find the server") || note.contains("reach the server") || note.contains("securely")
    }

    /// The note without the checks the advice under it already gives: for a note about reaching home, its first sentence.
    static func headline(for note: String) -> String {
        guard isAboutReaching(note.lowercased()), let end = note.range(of: ". ") else { return note }
        return String(note[..<end.upperBound]).trimmingCharacters(in: .whitespaces)
    }

    /// Why pairing didn't go and what to try, in plain words. `nil` when the note isn't about reaching home.
    /// `server` is the address that was tried: the Tailscale half is only for a Tailscale address.
    static func advice(for note: String?, server: String? = nil) -> [String] {
        guard let note = note?.lowercased() else { return [] }
        if isAboutReaching(note) {
            let host = server.flatMap { URLComponents(string: $0)?.host } ?? ""
            let network = ServerAddress.isTailscale(host: host)
                ? "Check that this phone and the computer are on the same Wi-Fi, or both on Tailscale."
                : "Check that this phone and the computer are on the same Wi-Fi."
            return ["Check that the computer at home is on and awake.", network,
                    "Run june doctor on the computer. It says what is wrong."]
        }
        if note.contains("code") || note.contains("expired") || note.contains("pairing") {
            return ["A pairing link works once and then runs out. Run june pair on the computer for a new one."]
        }
        return []
    }
}

/// The steps of "Set up June at home": what to run, then pair this phone, by scanning the code the computer shows or by
/// pasting its link.
@MainActor
@Observable
final class FirstRunModel {
    enum Step: Equatable {
        case start
        case install
        case pair
        /// A link was read. Nothing happens until the person says so.
        case confirm(PairingLink)
        case pairing(PairingLink)
        case done(String)
        case failed(String)
    }

    private(set) var step: Step = .start
    /// The address the last pairing tried, so the advice after a failure can fit it.
    private(set) var triedServer: String?
    /// What was pasted, so a mistake can be shown and corrected.
    var pasted = ""
    private(set) var pasteProblem: String?

    /// Pairs with a link and answers nil, or why not. The app's own pairing (`AppStore.pair(with:)`).
    var pair: @MainActor (PairingLink) async -> String?

    init(pair: @escaping @MainActor (PairingLink) async -> String?) { self.pair = pair }

    func next() {
        switch step {
        case .start: step = .install
        case .install: step = .pair
        default: break
        }
    }

    func back() {
        switch step {
        case .install: step = .start
        case .pair, .failed: step = .install
        case .confirm: step = .pair
        default: break
        }
    }

    /// The camera read something.
    func scanned(_ text: String) {
        guard case .pair = step else { return }        // a second read while a link waits, or after, is ignored
        guard let link = FirstRunHelp.link(from: text) else { return }   // a code that isn't June's is ignored, scanning goes on
        step = .confirm(link)
    }

    /// A link was pasted. A bad one stays on this step with a reason.
    func pasteLink() {
        guard case .pair = step else { return }
        guard let link = FirstRunHelp.link(from: pasted) else {
            pasteProblem = pasted.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                ? "Paste the link the computer showed." : "That is not a June link. Use https, or a Tailscale address."
            return
        }
        pasteProblem = nil
        pasted = ""
        step = .confirm(link)
    }

    /// "Pair" on the confirmation.
    func confirm() async {
        guard case .confirm(let link) = step else { return }
        step = .pairing(link)
        triedServer = link.server
        if let problem = await pair(link) {
            step = .failed(problem)
        } else {
            step = .done(link.serverName)
        }
    }

    func cancelConfirmation() { if case .confirm = step { step = .pair } }
}
