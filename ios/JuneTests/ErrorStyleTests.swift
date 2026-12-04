import Foundation
import Testing
@testable import June

/// Errors say "Could not", "cannot" and "is not", and use the American spelling (issue 490). Friendly lines keep their
/// contractions ("You're all set"), so only the errors are checked.
@MainActor
struct ErrorStyleTests {
    private func contracts(_ text: String) -> Bool { text.contains("n't") || text.contains("n\u{2019}t") }

    @Test func approvalAndSigningErrorsDoNotContract() {
        var messages: [String] = []
        for code in ["conflict", "expired", "paused", "bad_signature", "signature_required", "wrong_scope", "over_limit", "forbidden"] {
            for hasKeys in [true, false] {
                if let text = ProposalCheck.message(code: code, serverText: "", hasKeys: hasKeys) { messages.append(text) }
            }
        }
        for failure in [PhoneKeys.Failure.unavailable, .couldNotMake, .cancelled, .noPasscode, .couldNotSign] {
            messages.append(ProposalCheck.message(for: failure))
        }
        for text in messages { #expect(!contracts(text), "\(text)") }
        #expect(ProposalCheck.message(for: .cancelled) == "Canceled. Nothing was approved.")
        #expect(ProposalCheck.message(code: "bad_signature", serverText: "", hasKeys: true)?.hasPrefix("June could not check") == true)
        #expect(ProposalCheck.message(code: "wrong_scope", serverText: "", hasKeys: true)?.hasPrefix("This pairing cannot approve") == true)
    }

    @Test func addressAndPairingErrorsDoNotContract() {
        let problems: [ServerAddress.Problem] = [.empty, .unreadable, .plainHTTP(host: "x")]
        for problem in problems { #expect(!contracts(problem.message), "\(problem.message)") }
        #expect(ServerAddress.Problem.unreadable.message == "That does not look like an address.")
    }

    @Test func otherErrorsDoNotContract() {
        let wrongScope = JuneAPIError.server(status: 403, code: "wrong_scope", message: "")
        let texts: [String?] = [
            ProposalCheck.message(forGate: wrongScope),
            ReminderStoreError.readOnly("Groceries").errorDescription,
            CallListener.ListenError.unsupportedLanguage.errorDescription,
            ThreadChatStore.steerMessage(JuneAPIError.server(status: 409, code: "conflict", message: "")),
            ActivityStore.cantUndo,
            StreamNote.text(StreamInfo(from: .overnight, checked: false), sources: []),
        ]
        for text in texts { #expect(text != nil && !contracts(text ?? ""), "\(text ?? "nil")") }
        #expect(ActivityStore.cantUndo == "This can no longer be undone.")
        #expect(ReminderStoreError.readOnly("Groceries").errorDescription == "The Groceries list cannot be changed.")
    }
}
