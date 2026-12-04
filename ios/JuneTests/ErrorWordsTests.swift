import Foundation
import Testing
@testable import June

/// Errors say what happened and what to do next, and empty screens say what will appear (issue 488).
@MainActor
struct TransportWordsTests {
    private let reach = "Could not reach the server. Check that it is on, and that this phone is on home Wi-Fi or Tailscale."
    private let unreadable = "Could not read the server's answer. Update June on this phone, or try again."

    @Test func networkErrorsSayWhatToCheck() {
        #expect(URLError(.cannotFindHost).userMessage == reach)
        #expect(URLError(.timedOut).userMessage == reach)
        #expect(URLError(.notConnectedToInternet).userMessage == reach)
        #expect(URLError(.secureConnectionFailed).userMessage == "Could not connect securely to the server.")
    }

    @Test func anAnswerThatCannotBeReadSaysSoInsteadOfShowingTheSystemsText() {
        #expect(JuneAPIError.badResponse.userMessage == unreadable)
        #expect(DecodingError.dataCorrupted(.init(codingPath: [], debugDescription: "x")).userMessage == unreadable)
        #expect(URLError(.badServerResponse).userMessage == unreadable)
    }

    @Test func theAppsOwnErrorsAreLeftAlone() {
        #expect(JuneAPIError.notPaired.userMessage == "Pair this phone in Settings.")
        #expect(JuneAPIError.server(status: 409, code: "conflict", message: "This changed. Check it again.").userMessage
                == "This changed. Check it again.")
    }

    @Test func aProxyAnswerThatIsNotJSONSaysWhatToDo() {
        #expect(HTTPJuneAPI.unreadableMessage(status: 502) == "The server had a problem. Try again in a moment.")
        #expect(HTTPJuneAPI.unreadableMessage(status: 404) == "Could not reach the server. Check that it is running, then try again.")
    }

    /// The first-run help is chosen by what the note says, so the new words must still pick it.
    @Test func theFirstRunHelpStillRecognizesTheNewWords() {
        #expect(FirstRunHelp.advice(for: reach).contains { $0.contains("june doctor") })
        #expect(FirstRunHelp.advice(for: HTTPJuneAPI.unreadableMessage(status: 404)).contains { $0.contains("june doctor") })
    }
}

struct TryAgainTextTests {
    @Test func aReasonEndsWithWhatToDo() {
        #expect(ErrorText.askingToTryAgain("Not found") == "Not found. Try again.")
        #expect(ErrorText.askingToTryAgain("That page changed.") == "That page changed. Try again.")
        #expect(ErrorText.askingToTryAgain("  Nope!  ") == "Nope! Try again.")
        #expect(ErrorText.askingToTryAgain("") == "Try again.")
    }

    @Test func textThatAlreadySaysToTryAgainStaysAsItIs() {
        let unreadable = "Could not read the server's answer. Update June on this phone, or try again."
        #expect(ErrorText.askingToTryAgain(unreadable) == unreadable)
        #expect(ErrorText.askingToTryAgain("Could not reach the server. Check that it is running, then try again.")
                == "Could not reach the server. Check that it is running, then try again.")
    }
}

@MainActor
struct SetupErrorTitleTests {
    private func makeStores() -> (app: AppStore, setup: SetupStore) {
        let suite = "SetupErrorTitleTests"
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        let app = AppStore(defaults: defaults)
        app.useSampleData = true
        return (app, SetupStore(app: app))
    }

    @Test func theTitleNamesTheActionAndTheSource() {
        let calendar = Source(id: "calendar", name: "Calendar", where: .phone, status: .off)
        let notion = Source(id: "con_notion", name: "Notion", where: .server, status: .off, kind: "connector")
        #expect(SetupStore.failedToStart(calendar) == "Could not turn on Calendar")
        #expect(SetupStore.failedToStop(calendar) == "Could not turn off Calendar")
        #expect(SetupStore.failedToStart(notion) == "Could not connect Notion")
        #expect(SetupStore.failedToStop(notion) == "Could not disconnect Notion")
    }

    @Test func aFailedConnectShowsItsTitleWithTheReasonAsTheMessage() async {
        let stores = makeStores()
        defer { withExtendedLifetime(stores.app) {} }
        let store = stores.setup
        _ = await store.connect(Source(id: "no_such_source", name: "Notes", where: .mac, status: .off))
        #expect(store.errorTitle == "Could not turn on Notes")
        #expect(store.errorMessage?.isEmpty == false)
        store.errorMessage = nil
        #expect(store.errorTitle == nil)
        _ = await store.connect(Source(id: "no_such_service", name: "Notion", where: .server, status: .off, kind: "connector"))
        #expect(store.errorTitle == "Could not connect Notion")
    }
}
