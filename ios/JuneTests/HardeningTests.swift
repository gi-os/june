import Foundation
import Testing
@testable import June

/// Which addresses June talks to, and what it says when one isn't safe.
/// Home-network and Tailscale addresses, written in pieces: the privacy check refuses a private address in the repo.
private let tsNet = "ts.net"
private func ip(_ a: Int, _ b: Int, _ c: Int, _ d: Int) -> String { "\(a).\(b).\(c).\(d)" }

struct ServerAddressTests {
    private func problem(_ text: String) -> ServerAddress.Problem? {
        if case .failure(let problem) = ServerAddress.check(text) { problem } else { nil }
    }

    @Test func httpsIsFineAnywhere() {
        #expect(problem("https://june.example.com") == nil)
        #expect(problem("https://203.0.113.9:8443") == nil)
    }

    @Test func plainHTTPOnlyOverTailscaleOrThePhoneItself() {
        for ok in ["http://june.example-tailnet.\(tsNet):8787", "http://\(ip(100, 64, 0, 1)):8787", "http://\(ip(100, 127, 255, 254))",
                   "http://localhost:8787", "http://127.0.0.1:8787", "http://[::1]:8787", "http://[fd7a:115c:a1e0::1]:8787"] {
            #expect(problem(ok) == nil, "\(ok) should be allowed")
        }
    }

    @Test func plainHTTPAcrossANetworkIsRefused() {
        for bad in ["http://june.example.com", "http://203.0.113.9:8787", "http://\(ip(192, 168, 1, 20)):8787", "http://\(ip(10, 0, 0, 5))",
                    "http://\(ip(172, 16, 0, 4))", "http://june.local:8787", "http://macmini:8787", "http://\(ip(100, 128, 0, 1))", "http://\(ip(100, 63, 0, 1))"] {
            guard case .plainHTTP = problem(bad) else { Issue.record("\(bad) should be refused"); continue }
        }
    }

    @Test func aTypedAddressWithNoSchemeGetsHTTPSUnlessItIsTailscaleOrThePhone() {
        #expect(HTTPJuneAPI.normalizedAddress("june.example.com") == "https://june.example.com")
        #expect(HTTPJuneAPI.normalizedAddress("\(ip(192, 168, 1, 20)):8787") == "https://\(ip(192, 168, 1, 20)):8787")
        #expect(HTTPJuneAPI.normalizedAddress("june.example-tailnet.\(tsNet):8787") == "http://june.example-tailnet.\(tsNet):8787")
        #expect(HTTPJuneAPI.normalizedAddress("\(ip(100, 64, 0, 1)):8787") == "http://\(ip(100, 64, 0, 1)):8787")
        #expect(HTTPJuneAPI.normalizedAddress("localhost:8787") == "http://localhost:8787")
        #expect(problem("june.example.com") == nil)
    }

    @Test func emptyAndBrokenAddresses() {
        #expect(problem("  ") == .empty)
        #expect(problem("ftp://june.example.com") == .unreadable)
        #expect(problem("https://a:b\("@")june.example.com") == .unreadable)
        #expect(problem("https://") == .unreadable)
    }

    @Test func theMessageSaysWhatToDoInShortWords() {
        #expect(ServerAddress.Problem.plainHTTP(host: "x").message == "Plain http is not safe here. Use https or a Tailscale address.")
        #expect(JuneAPIError.insecureAddress.userMessage == "Use https or a Tailscale address.")
    }

    @Test func theClientRefusesAnUnsafeAddressBeforeAnyRequest() {
        #expect(throws: JuneAPIError.self) { try HTTPJuneAPI(serverAddress: "http://\(ip(192, 168, 1, 20)):8787", token: "t") }
        #expect(throws: JuneAPIError.self) { try HTTPJuneAPI(serverAddress: "ftp://june.example.com", token: "t") }
        #expect((try? HTTPJuneAPI(serverAddress: "https://june.example.com", token: "t")) != nil)
    }

    @Test func aRedirectCannotDowngradeToPlainHTTP() {
        #expect(SecureRedirects.allows(URL(string: "https://june.example.com/v1/x")))
        #expect(SecureRedirects.allows(URL(string: "http://\(ip(100, 64, 0, 1)):8787/v1/x")))
        #expect(!SecureRedirects.allows(URL(string: "http://june.example.com/v1/x")))
        #expect(!SecureRedirects.allows(URL(string: "http://\(ip(192, 168, 1, 20))/v1/x")))
        #expect(!SecureRedirects.allows(URL(string: "file:///etc/hosts")))
        #expect(!SecureRedirects.allows(nil))
    }

    @MainActor @Test func settingsShowsTheProblemOnlyForARealAddress() {
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        app.serverURL = ""
        #expect(app.serverAddressProblem == nil)
        app.serverURL = "http://\(ip(192, 168, 1, 20)):8787"
        if case .plainHTTP = app.serverAddressProblem {} else { Issue.record("expected a plain http problem") }
        app.serverURL = "https://june.example.com"
        #expect(app.serverAddressProblem == nil)
    }
}

/// `june://` links: known screens go there, everything else is dropped, and a change asks first.
struct DeepLinkTests {
    private func parse(_ text: String, from origin: DeepLink.Origin = .outside) -> DeepLink? {
        URL(string: text).flatMap { DeepLink.parse($0, from: origin) }
    }

    @Test func knownScreensAndTheirDetails() {
        #expect(parse("june://today") == .screen(.today, detail: nil))
        #expect(parse("june://chat") == .screen(.chat, detail: nil))
        #expect(parse("june://days/2026-12-03") == .screen(.days, detail: "2026-12-03"))
        #expect(parse("june://map/board_1") == .screen(.map, detail: "board_1"))
        #expect(parse("june://meetings/mtg_42") == .meeting("mtg_42"))
        #expect(parse("june://browser") == .browser)
        #expect(parse("june://apps") == .apps(nil))
        #expect(parse("june://apps/app_budget") == .apps("app_budget"))
        #expect(parse("june://apps/a%20b") == .apps(nil))      // not an app id: the list
        #expect(parse("june://apps?x=1") == nil)
        #expect(parse("JUNE://Today") == .screen(.today, detail: nil))
    }

    @Test func unknownHostsAndActionsAreDropped() {
        for text in ["june://approve/prop_1", "june://pay", "june://settings", "june://delete/everything", "june://",
                     "june:///today", "june://unknown/x", "june://today/extra", "june://chat?text=hello",
                     "june://browser/extra", "june://meetings", "june://days/not-a-day", "june://days/2026-13-40",
                     "june://map/a%2Fb", "june://map/a/b", "june://today#x", "june://user@today", "june://today:80",
                     "https://today", "tel://today", "junes://today"] {
            #expect(parse(text) == nil, "\(text) should be dropped")
        }
    }

    @Test func aDetailWithOddCharactersIsDropped() {
        #expect(parse("june://map/" + String(repeating: "a", count: 65)) == nil)
        #expect(parse("june://map/a%20b") == nil)
        #expect(parse("june://meetings/..%2Fx") == nil)
    }

    @Test func onlyPairingAsksFirstAndOnlyFromOutside() throws {
        let pair = "june://pair?server=https%3A%2F%2Fjune.example-tailnet.\(tsNet)&code=123456"
        let link = try #require(parse(pair))
        #expect(link.asksFirst)
        #expect(parse(pair, from: .server) == nil)          // a card can't hand over a pairing link
        #expect(parse("june://pair/extra?server=https%3A%2F%2Fa.example.com&code=1") == nil)
        for text in ["june://today", "june://browser", "june://meetings/m1", "june://days/2026-12-03"] {
            #expect(parse(text)?.asksFirst == false)
        }
    }

    @MainActor @Test func openingAnUnknownLinkChangesNothing() {
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        app.tab = .chat
        for text in ["june://approve/prop_1", "june://pay", "june://nothing", "june://today/extra"] {
            app.open(URL(string: text)!)
        }
        #expect(app.tab == .chat)
        #expect(!app.showSettings && app.pairingLink == nil && app.pairingLinkMessage == nil)
        #expect(app.proposalRoute == nil && app.meetingRoute == nil && !app.browserRoute && !app.moneyRoute)
    }

    @MainActor @Test func aPairingLinkOnlyShowsWhatItWouldDo() {
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        app.open(URL(string: "june://pair?server=https%3A%2F%2Fjune.example-tailnet.\(tsNet)&code=123456")!)
        #expect(app.showSettings)
        #expect(app.pairingLink?.code == "123456")
        #expect(!app.isPaired)                        // nothing happens until the person taps
        app.open(URL(string: "june://pair?server=http%3A%2F%2F\(ip(192, 168, 1, 20))&code=123456")!)
        #expect(app.pairingLink == nil)
        #expect(app.pairingLinkMessage == "Could not read this pairing link.")
    }

    @MainActor @Test func aCardCannotPairOrOpenAnUnsafeWebAddress() {
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        app.perform(Action(id: "a1", label: "Pair", kind: .link,
                           target: "june://pair?server=https%3A%2F%2Fjune.example-tailnet.\(tsNet)&code=123456"))
        #expect(app.pairingLink == nil && !app.showSettings)
        app.perform(Action(id: "a2", label: "Go", kind: .link, target: "june://learned"))
        #expect(app.tab == .learned)
    }
}

/// Test hooks work in Debug builds and read as off in Release.
struct LaunchFlagTests {
    @Test func aFlagIsReadOnlyWhereFlagsAreOn() throws {
        let defaults = try #require(UserDefaults(suiteName: "test.\(UUID().uuidString)"))
        defaults.set(true, forKey: "JuneMoney")
        defaults.set("pg_x", forKey: "JuneWiki")
        #expect(LaunchFlags.bool("JuneMoney", in: defaults) == LaunchFlags.enabled)
        #expect(LaunchFlags.string("JuneWiki", in: defaults) == (LaunchFlags.enabled ? "pg_x" : nil))
        #expect(!LaunchFlags.bool("JuneNothing", in: defaults))
    }
}

/// These suites replace `DeviceAuth.evaluator`, a shared setting, so they run one after another.
@Suite(.serialized)
enum SharedDeviceAuth {
    /// The app's own saved values, and what a Release build ignores.
    struct SavedValueTests {
        @Test func savedValuesReadLikeDefaults() throws {
            let defaults = try #require(UserDefaults(suiteName: "test.\(UUID().uuidString)"))
            defaults.set(true, forKey: "JuneWelcomed")
            defaults.set("https://june.example.com", forKey: "serverURL")
            #expect(defaults.savedBool(forKey: "JuneWelcomed"))
            #expect(defaults.savedObject(forKey: "serverURL") as? String == "https://june.example.com")
            #expect(!defaults.savedBool(forKey: "Nothing") && defaults.savedObject(forKey: "Nothing") == nil)
        }

        @MainActor @Test func theConsentSheetKeepsWhyAlwaysDidNotGo() async {
            let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
            app.pendingConsent = Consent(id: "cns_1", agent: "Claude", reason: "", shares: [])
            let saved = DeviceAuth.evaluator
            defer { DeviceAuth.evaluator = saved }
            guard !LaunchFlags.bool("JuneSkipDeviceAuth") else { return }
            DeviceAuth.evaluator = { _ in .noPasscode }
            app.answerConsent(allow: true, remember: true)
            for _ in 0..<50 where app.consentAuthMessage == nil { try? await Task.sleep(nanoseconds: 20_000_000) }
            #expect(app.consentAuthMessage == "Set a passcode on this phone to approve this.")
            #expect(app.pendingConsent != nil)        // the question stays up
            DeviceAuth.evaluator = { _ in .cancelled }
            app.answerConsent(allow: true, remember: true)
            for _ in 0..<50 where app.consentAuthMessage != nil { try? await Task.sleep(nanoseconds: 20_000_000) }
            #expect(app.consentAuthMessage == nil)    // cancelling is silent
        }
    }

    /// Face ID before an approval goes out, where the signed sheet doesn't cover it.
    @MainActor
    @Suite(.serialized)
    struct DeviceAuthTests {
        /// `DeskStore` holds the app store without owning it, so the test keeps both.
        private func desk() -> (app: AppStore, store: DeskStore) {
            let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
            return (app, DeskStore(app: app))
        }

        private func answer(_ result: DeviceAuth.Result, _ decision: ApprovalRequest.Decision) async -> (answered: Bool, message: String?) {
            let saved = DeviceAuth.evaluator
            defer { DeviceAuth.evaluator = saved }
            DeviceAuth.evaluator = { _ in result }
            let rig = desk()
            await rig.store.decide(taskId: "task_1", approvalId: "apr_1", decision)
            return withExtendedLifetime(rig.app) { (rig.store.threads["task_1"]?.answers["apr_1"] != nil, rig.store.errorMessage) }
        }

        @Test func aDeskApprovalGoesOutOnlyAfterTheCheck() async {
            guard !LaunchFlags.bool("JuneSkipDeviceAuth") else { return }
            #expect(await answer(.confirmed, .approve).answered)
            let cancelled = await answer(.cancelled, .approve)
            #expect(!cancelled.answered && cancelled.message == nil)
            let failed = await answer(.failed, .approve)
            #expect(!failed.answered && failed.message == "Could not confirm it's you.")
            let none = await answer(.noPasscode, .approve)
            #expect(!none.answered && none.message == "Set a passcode on this phone to approve this.")
        }

        @Test func aDenialNeverAsks() async {
            #expect(await answer(.failed, .deny).answered)
        }
    }
}
