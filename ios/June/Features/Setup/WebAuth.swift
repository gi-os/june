import AuthenticationServices
import UIKit

/// Shows a service's sign-in page and waits until the person is done with it.
@MainActor
protocol SignIn: AnyObject {
    /// Returns once the page is closed. `finishWhen` is asked every couple of seconds while it is open, and the page
    /// closes itself when it answers true (the server has the sign-in).
    func signIn(url: URL, finishWhen: (@MainActor () async -> Bool)?) async
}

/// Opens a server-side sign-in page (mail, connectors) in the system's web sign-in sheet.
///
/// The server's last page is on the server itself and says to go back to June, so the sheet never gets a callback to
/// `june://` and ends when the person taps Cancel. `finishWhen` closes it sooner, as soon as the server reports the
/// sign-in done.
@MainActor
final class WebAuth: NSObject, SignIn, ASWebAuthenticationPresentationContextProviding {
    private var session: ASWebAuthenticationSession?
    /// How often `finishWhen` is asked.
    static let checkEvery: Duration = .seconds(2)

    func signIn(url: URL, finishWhen: (@MainActor () async -> Bool)? = nil) async {
        var watcher: Task<Void, Never>?
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            let session = ASWebAuthenticationSession(url: url, callback: .customScheme("june")) { _, _ in
                continuation.resume()
            }
            session.presentationContextProvider = self
            session.prefersEphemeralWebBrowserSession = false
            self.session = session
            guard session.start() else { continuation.resume(); return }
            if let finishWhen {
                watcher = Task { [weak session] in
                    while !Task.isCancelled {
                        try? await Task.sleep(for: Self.checkEvery)
                        if Task.isCancelled { return }
                        if await finishWhen() { session?.cancel(); return }
                    }
                }
            }
        }
        watcher?.cancel()
        session = nil
    }

    nonisolated func presentationAnchor(for session: ASWebAuthenticationSession) -> ASPresentationAnchor {
        MainActor.assumeIsolated {
            let scene = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first
            return scene?.keyWindow ?? ASPresentationAnchor()
        }
    }
}
