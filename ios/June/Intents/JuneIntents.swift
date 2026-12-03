import AppIntents
import Foundation

/// "Ask June ...": a question to the main conversation, answered by the model at home.
struct AskJuneIntent: AppIntent {
    static let title: LocalizedStringResource = "Ask June"
    static let description = IntentDescription("Asks June a question and says her answer.")
    static let authenticationPolicy: IntentAuthenticationPolicy = .requiresLocalDeviceAuthentication

    @Parameter(title: "Question", requestValueDialog: "What do you want to ask?")
    var question: String

    static var parameterSummary: some ParameterSummary { Summary("Ask June \(\.$question)") }

    func perform() async throws -> some IntentResult & ProvidesDialog & ReturnsValue<String> {
        let reply = try await IntentActions.live(connection: PrivatePushConnection.store.load()).ask(question)
        return .result(value: reply, dialog: IntentDialog(stringLiteral: reply))
    }
}

/// "What's on my Today": what is waiting for you and Today's top cards.
struct TodayJuneIntent: AppIntent {
    static let title: LocalizedStringResource = "What's on my Today"
    static let description = IntentDescription("Says what is waiting for you and what is on Today.")
    static let authenticationPolicy: IntentAuthenticationPolicy = .requiresLocalDeviceAuthentication

    func perform() async throws -> some IntentResult & ProvidesDialog & ReturnsValue<String> {
        let glance = try await IntentActions.live(connection: PrivatePushConnection.store.load()).today()
        return .result(value: glance.spoken, dialog: IntentDialog(stringLiteral: glance.spoken))
    }
}

/// "Approve the latte order": approves one waiting request that June may let you approve from here (the same rule as the
/// buttons on a notification: not after outside text, nothing that costs money or needs Face ID), signed with the tap key.
/// Anything else opens the app.
struct ApproveJuneIntent: AppIntent {
    static let title: LocalizedStringResource = "Approve a request"
    static let description = IntentDescription("Approves a request that is waiting for you, when June allows it from here.")
    static let authenticationPolicy: IntentAuthenticationPolicy = .requiresAuthentication

    @Parameter(title: "Request", description: "Part of its name, like \"table\". Leave it out if only one is waiting.")
    var request: String?

    static var parameterSummary: some ParameterSummary { Summary("Approve \(\.$request) in June") }

    func perform() async throws -> some IntentResult & ProvidesDialog {
        let approval = await IntentActions.live(connection: PrivatePushConnection.store.load()).approve(request)
        return .result(dialog: IntentDialog(stringLiteral: approval.words))
    }
}

struct JuneShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: AskJuneIntent(), phrases: ["Ask \(.applicationName)", "Ask \(.applicationName) a question"],
                    shortTitle: "Ask June", systemImageName: "bubble.left")
        AppShortcut(intent: TodayJuneIntent(), phrases: ["What's on my Today in \(.applicationName)", "What is \(.applicationName) waiting on"],
                    shortTitle: "Today", systemImageName: "sun.max")
        AppShortcut(intent: ApproveJuneIntent(), phrases: ["Approve in \(.applicationName)", "Approve a request in \(.applicationName)"],
                    shortTitle: "Approve", systemImageName: "checkmark.seal")
        AppShortcut(intent: CallJuneIntent(), phrases: ["Call \(.applicationName)"], shortTitle: "Call June", systemImageName: "phone")
    }
}
