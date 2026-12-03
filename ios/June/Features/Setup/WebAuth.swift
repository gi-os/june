import AuthenticationServices
import UIKit

/// Shows a service's sign-in page and waits until the person is done with it.
@MainActor
protocol SignIn: AnyObject {
    /// Returns once the page is closed. `finishWhen` is asked every couple of seconds while it is open, and the page
    /// closes itself when it answers true (the server has the sign-in).
    /// The result is the `june://` address the page ended with, or nil when the person closed it or `finishWhen` did.
    /// It is only what the page said: the caller checks it (`OAuthCallback`) before it does anything with it.
    @discardableResult
    func signIn(url: URL, finishWhen: (@MainActor () async -> Bool)?) async -> URL?
}

/// Opens a server-side sign-in page (mail, connectors) in the system's web sign-in sheet.
///
/// A sign-in that comes back to a page on the server ends on a page that says to go back to June, so the sheet gets no
/// callback and ends when the person taps Cancel; `finishWhen` closes it sooner, as soon as the server reports the sign-in
/// done. A sign-in that uses the project's shared document (contract 0.11) comes back to `june://oauth/callback`, which
/// ends the sheet with that address.
@MainActor
final class WebAuth: NSObject, SignIn, ASWebAuthenticationPresentationContextProviding {
    private var session: ASWebAuthenticationSession?
    /// How often `finishWhen` is asked.
    static let checkEvery: Duration = .seconds(2)

    func signIn(url: URL, finishWhen: (@MainActor () async -> Bool)? = nil) async -> URL? {
        var watcher: Task<Void, Never>?
        let callback = await withCheckedContinuation { (continuation: CheckedContinuation<URL?, Never>) in
            let session = ASWebAuthenticationSession(url: url, callback: .customScheme("june")) { callbackURL, _ in
                continuation.resume(returning: callbackURL)
            }
            session.presentationContextProvider = self
            session.prefersEphemeralWebBrowserSession = false
            self.session = session
            guard session.start() else { continuation.resume(returning: nil); return }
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
        return callback
    }

    nonisolated func presentationAnchor(for session: ASWebAuthenticationSession) -> ASPresentationAnchor {
        MainActor.assumeIsolated {
            let scene = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first
            return scene?.keyWindow ?? ASPresentationAnchor()
        }
    }
}
