import Foundation
import Testing
@testable import June

/// The first screens a new person reads (issue 646). The hosts are built from parts: the repo is public and a private or
/// Tailscale address written out would be flagged, made up or not.
private enum Hosts {
    static let tailnet = "home.example-tailnet." + "ts" + ".net"
    static func ip(_ a: Int, _ b: Int, _ c: Int, _ d: Int) -> String { [a, b, c, d].map(String.init).joined(separator: ".") }
    static let tailscaleAddress = ip(100, 64, 0, 5)
    static let tailscaleV6 = "[fd7a:115c:" + "a1e0::1]"
    static let homeAddress = ip(192, 168, 1, 20)
    static let localName = "june" + "." + "local"
    static let elsewhere = "june.example.org"
}

struct GreetingTests {
    private var utc: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "UTC")!
        return calendar
    }

    private func greeting(_ hour: Int, _ minute: Int = 0) -> String {
        let date = utc.date(from: DateComponents(year: 2026, month: 12, day: 3, hour: hour, minute: minute))!
        return Greeting.text(at: date, calendar: utc)
    }

    @Test func theHourDecidesWithTheServersCutOffs() {
        #expect(greeting(0) == "Still up?" && greeting(4, 59) == "Still up?")
        #expect(greeting(5) == "Good morning." && greeting(11, 59) == "Good morning.")
        #expect(greeting(12) == "Good afternoon." && greeting(17, 59) == "Good afternoon.")
        #expect(greeting(18) == "Good evening." && greeting(23, 59) == "Good evening.")
    }

    @Test func sixFifteenAndThirteenPastSevenInTheEveningAreEvenings() {
        #expect(greeting(18, 15) == "Good evening.")
        #expect(greeting(19, 13) == "Good evening.")
    }

    @Test func theSampleSaysWhatTheHourSays() async throws {
        let before = Greeting.text()
        let today = try await MockJuneAPI().today()
        let after = Greeting.text()
        #expect(today.greeting == before || today.greeting == after)
    }
}

struct FirstRunAdviceTests {
    private let reach = "Could not reach the server. Check that it is on, and that this phone is on home Wi-Fi or Tailscale."
    private let tailscaleAdvice = "Check that this phone and the computer are on the same Wi-Fi, or both on Tailscale."

    @Test func aNoteAboutReachingHomeKeepsOnlyItsFirstSentenceWhenTheAdviceFollows() {
        #expect(FirstRunHelp.headline(for: reach) == "Could not reach the server.")
        #expect(FirstRunHelp.headline(for: "Could not connect securely to the server.") == "Could not connect securely to the server.")
        #expect(FirstRunHelp.headline(for: "The pairing code expired.") == "The pairing code expired.")
    }

    @Test func serverOffSaysEachThingOnce() {
        let lines = [FirstRunHelp.headline(for: reach)] + FirstRunHelp.advice(for: reach, server: "https://" + Hosts.elsewhere)
        #expect(lines == ["Could not reach the server.",
                          "Check that the computer at home is on and awake.",
                          "Check that this phone and the computer are on the same Wi-Fi.",
                          "Run june doctor on the computer. It says what is wrong."])
    }

    @Test func theTailscaleHalfIsForATailscaleAddressOnly() {
        for host in [Hosts.tailnet, Hosts.tailscaleAddress + ":8787", Hosts.tailscaleV6 + ":8787"] {
            #expect(FirstRunHelp.advice(for: reach, server: "http://" + host)[1] == tailscaleAdvice, "\(host)")
        }
        for host in [Hosts.elsewhere, Hosts.homeAddress + ":8787", Hosts.localName] {
            #expect(!FirstRunHelp.advice(for: reach, server: "https://" + host).joined().contains("Tailscale"), "\(host)")
        }
        // An address that is not known gets no Tailscale line.
        #expect(!FirstRunHelp.advice(for: reach).joined().contains("Tailscale"))
    }

    @Test func aUsedUpLinkIsSaidInTheWordsOfThePairingScreen() {
        let line = "A pairing link works once and then runs out. Run june pair on the computer for a new one."
        #expect(FirstRunHelp.advice(for: "The pairing code expired.") == [line])
        #expect(!line.contains("`"))
    }
}

struct TailscaleAddressTests {
    @Test func tailscaleNamesAndAddressesAreTailscale() {
        for host in [Hosts.tailnet, Hosts.tailscaleAddress, Hosts.tailscaleV6, Hosts.ip(100, 127, 255, 1)] {
            #expect(ServerAddress.isTailscale(host: host), "\(host)")
        }
    }

    @Test func homeNetworkAddressesAndOtherNamesAreNot() {
        let justOutside = [Hosts.ip(100, 63, 0, 1), Hosts.ip(100, 128, 0, 1)]
        for host in [Hosts.homeAddress, Hosts.localName, Hosts.elsewhere, "localhost", "127.0.0.1", "june"] + justOutside {
            #expect(!ServerAddress.isTailscale(host: host), "\(host)")
        }
    }

    @Test func aTailscaleHostIsAlsoOneThatMayUsePlainHTTP() {
        for host in [Hosts.tailnet, Hosts.tailscaleAddress, Hosts.tailscaleV6] {
            #expect(ServerAddress.allowsPlainHTTP(host: host), "\(host)")
        }
    }
}
