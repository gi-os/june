import Foundation
import Testing
@testable import June

/// The guided first run (issue 117): what it says, how a pairing link is read, the steps and what each one allows.
@MainActor
struct FirstRunTests {
    private let good = "june://pair?server=https%3A%2F%2Fhome.example&code=abc123"

    private func model(answer: String? = nil) -> FirstRunModel {
        FirstRunModel(pair: { _ in answer })
    }

    @Test func theInstallLineIsTheOneInTheSetupGuide() throws {
        let guide = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("docs/setup.md")
        let text = try String(contentsOf: guide, encoding: .utf8)
        #expect(text.contains(FirstRunHelp.installCommand))
        #expect(FirstRunHelp.installCommand.hasPrefix("curl -fsSL https://"))
    }

    @Test func stepsGoForwardAndBack() {
        let m = model()
        #expect(m.step == .start)
        m.next(); #expect(m.step == .install)
        m.next(); #expect(m.step == .pair)
        m.next(); #expect(m.step == .pair)            // nothing after pairing but a link
        m.back(); #expect(m.step == .install)
        m.back(); #expect(m.step == .start)
        m.back(); #expect(m.step == .start)
    }

    @Test func aScannedLinkWaitsForAYes() throws {
        let m = model()
        m.next(); m.next()
        m.scanned(good)
        guard case .confirm(let link) = m.step else { Issue.record("no confirmation"); return }
        #expect(link.serverName == "home.example" && link.code == "abc123")
        // A second read while one waits doesn't replace it.
        m.scanned("june://pair?server=https%3A%2F%2Fother.example&code=zzz")
        #expect(m.step == .confirm(link))
        m.cancelConfirmation()
        #expect(m.step == .pair)
    }

    @Test func aCodeThatIsNotJunesIsIgnoredAndScanningGoesOn() {
        let m = model()
        m.next(); m.next()
        m.scanned("https://example.org/menu")
        m.scanned("WIFI:S:home;T:WPA;P:secret;;")
        #expect(m.step == .pair)
        m.scanned(good)
        if case .confirm = m.step {} else { Issue.record("a good code after bad ones was missed") }
    }

    @Test func nothingIsReadBeforeThePairStep() {
        let m = model()
        m.scanned(good)
        #expect(m.step == .start)
        m.pasted = good; m.pasteLink()
        #expect(m.step == .start)
    }

    @Test func aPastedLinkIsReadOrExplained() {
        let m = model()
        m.next(); m.next()
        m.pasteLink()
        #expect(m.pasteProblem == "Paste the link the computer showed.")
        m.pasted = "hello"; m.pasteLink()
        #expect(m.pasteProblem == "That is not a June link. Use https, or a Tailscale address." && m.step == .pair)
        m.pasted = "http://192.0.2.7:8787/pair#code=abc123"      // plain http on a home network is not allowed
        m.pasteLink()
        #expect(m.step == .pair && m.pasteProblem != nil)
        m.pasted = "https://home.example/pair#code=abc123"
        m.pasteLink()
        #expect(m.pasteProblem == nil && m.pasted.isEmpty)
        if case .confirm(let link) = m.step { #expect(link.server == "https://home.example") } else { Issue.record("no confirmation") }
    }

    @Test func pairingSucceedsOrSaysWhy() async {
        let ok = model()
        ok.next(); ok.next(); ok.scanned(good)
        await ok.confirm()
        #expect(ok.step == .done("home.example"))

        let bad = model(answer: "Could not find the server.")
        bad.next(); bad.next(); bad.scanned(good)
        await bad.confirm()
        #expect(bad.step == .failed("Could not find the server."))
        bad.back()
        #expect(bad.step == .install)
    }

    @Test func confirmDoesNothingWithoutALink() async {
        let m = model()
        await m.confirm()
        #expect(m.step == .start)
    }

    @Test func adviceFitsTheProblem() {
        #expect(FirstRunHelp.advice(for: "Could not find the server.").count == 3)
        #expect(FirstRunHelp.advice(for: "Could not reach the server.").contains { $0.contains("june doctor") })
        #expect(FirstRunHelp.advice(for: "The pairing code expired.").first?.contains("june pair") == true)
        #expect(FirstRunHelp.advice(for: "Something else").isEmpty)
        #expect(FirstRunHelp.advice(for: nil).isEmpty)
    }

    @Test func theAppPairsForTheStepsAndLeavesSettingsAlone() async throws {
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        app.pairingLinkMessage = "old"
        // Nothing listens at this address (the discard port on this phone): pairing fails, and the reason comes back
        // instead of showing in Settings.
        let link = try #require(PairingLink(text: "http://127.0.0.1:9/pair#code=abc123"))
        let problem = await app.firstRunPair(link)
        #expect(problem != nil)
        #expect(app.pairingLinkMessage == nil && app.pairingLink == nil)
    }

    @Test func aLinkFromOutsideStepsTheGuideAsideAndStillAsksFirst() throws {
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        app.showFirstRun = true
        app.open(try #require(URL(string: good)))
        #expect(!app.showFirstRun && app.showSettings)
        #expect(app.pairingLink?.serverName == "home.example")      // waiting for the tap in Settings, nothing paired
        // A link that can't be read does the same and says so.
        app.pairingLink = nil
        app.showFirstRun = true
        app.open(try #require(URL(string: "june://pair?server=https%3A%2F%2Fhome.example")))
        #expect(!app.showFirstRun && app.pairingLinkMessage == "Could not read this pairing link.")
    }
}
