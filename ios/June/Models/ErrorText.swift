import Foundation

/// Words that go with an error: what to do next.
enum ErrorText {
    /// The reason an action failed, ending with what to do: "Not found. Try again." Text that already says to try again
    /// stays as it is.
    static func askingToTryAgain(_ reason: String) -> String {
        let text = reason.trimmingCharacters(in: .whitespacesAndNewlines)
        if text.isEmpty { return "Try again." }
        if text.range(of: "try again", options: .caseInsensitive) != nil { return text }
        let endsAsASentence = text.last.map { ".!?".contains($0) } ?? false
        return text + (endsAsASentence ? "" : ".") + " Try again."
    }
}
