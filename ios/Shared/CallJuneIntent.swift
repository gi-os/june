import AppIntents
import Foundation

/// "Call June": opens the app on a call (`june://call`). The Control Center control runs it, and so can Shortcuts.
struct CallJuneIntent: AppIntent {
    static let title: LocalizedStringResource = "Call June"
    static let description = IntentDescription("Starts a call with June.")

    func perform() async throws -> some IntentResult & OpensIntent {
        .result(opensIntent: OpenURLIntent(URL(string: "june://call")!))
    }
}
