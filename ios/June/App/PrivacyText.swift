import Foundation

/// What the app says about where June's data goes. It follows the server the app is paired with: a server on a model
/// at home keeps everything at home, a server on Claude sends what June reads to answer you to Anthropic.
enum PrivacyText {
    /// The one line used where the app says data stays home. Without an answer from the server yet, it is the careful one.
    static func staysHome(atHome: Bool) -> String {
        atHome ? "Stays on your machines at home." : "Stays at home, except what June sends to Claude to answer you."
    }

    /// The Settings note under Privacy. When the server hasn't said where June runs, it only says what is always true.
    static func settingsNote(atHome: Bool, inTheCloud: Bool) -> String {
        if inTheCloud { return "June runs on Claude, in the cloud. What you turn off here never leaves home." }
        if atHome { return "June answers with models on your machines at home. Cloud agents see only what you allow here." }
        return "What you turn off here never leaves home."
    }

    /// The small label on the Call screen.
    static func callLabel(atHome: Bool, inTheCloud: Bool, claudeAgent: String?) -> String {
        if inTheCloud { return "Cloud · Claude" }
        if let claudeAgent { return "Cloud · \(claudeAgent)" }
        return atHome ? "Private · at home" : "At home or Claude"
    }
}

extension AppStore {
    var staysHomeLine: String { PrivacyText.staysHome(atHome: staysAtHome) }
}
