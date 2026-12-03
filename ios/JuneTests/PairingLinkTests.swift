import Foundation
import Testing
@testable import June

/// Reading pairing links (contract 0.3.2). Hosts are invented.
struct PairingLinkTests {

    private func link(_ text: String) -> PairingLink? { PairingLink(text: text) }

    @Test func appLink() throws {
        let found = try #require(link("june://pair?server=https%3A%2F%2Fjune.example-tailnet.ts.net&code=123456"))
        #expect(found.server == "https://june.example-tailnet.ts.net")
        #expect(found.code == "123456")
        #expect(found.serverName == "june.example-tailnet.ts.net")
    }

    @Test func appLinkWithAPathAndPort() throws {
        let found = try #require(link("june://pair?server=http%3A%2F%2Fhome.example-tailnet.ts.net%3A8787%2Fjune%2F&code=042117"))
        #expect(found.server == "http://home.example-tailnet.ts.net:8787/june")
        #expect(found.serverName == "home.example-tailnet.ts.net:8787/june")
        #expect(found.code == "042117")
    }

    @Test func webLink() throws {
        let found = try #require(link("https://home.example-tailnet.ts.net/june/pair#code=123456"))
        #expect(found.server == "https://home.example-tailnet.ts.net/june")
        #expect(found.code == "123456")
    }

    @Test func webLinkAtTheRoot() throws {
        let found = try #require(link("  https://June.Example-Tailnet.ts.net/pair/#code=123456\n"))
        #expect(found.server == "https://june.example-tailnet.ts.net")
    }

    @Test func webLinkWithOnlyTheCode() throws {
        #expect(link("https://june.example-tailnet.ts.net/pair#123456")?.code == "123456")
    }

    @Test func plainHTTPOnlyOverTailscaleOrThePhoneItself() {
        #expect(link("june://pair?server=http%3A%2F%2F100.80.1.2%3A8787&code=123456") != nil)
        #expect(link("june://pair?server=http%3A%2F%2F127.0.0.1%3A8787&code=123456") != nil)
        // A home network is still a network: plain http is turned down there.
        #expect(link("june://pair?server=http%3A%2F%2F192.168.1.20%3A8787&code=123456") == nil)
        #expect(link("june://pair?server=http%3A%2F%2Fhome.local%3A8787&code=123456") == nil)
    }

    @Test func turnsDownPlainHTTPOnTheInternet() {
        #expect(link("june://pair?server=http%3A%2F%2Fjune.example.com&code=123456") == nil)
        #expect(link("http://june.example.com/pair#code=123456") == nil)
    }

    @Test func turnsDownBrokenLinks() {
        #expect(link("june://pair?server=https%3A%2F%2Fjune.example-tailnet.ts.net") == nil)        // no code
        #expect(link("june://pair?code=123456") == nil)                                           // no server
        #expect(link("june://pair?server=june.example-tailnet.ts.net&code=123456") == nil)        // no scheme
        #expect(link("june://pair?server=ftp%3A%2F%2Fjune.example.com&code=123456") == nil)       // not http
        #expect(link("june://pair?server=https%3A%2F%2Fa%3Ab%40june.example.com&code=123456") == nil) // credentials
        #expect(link("june://pair?server=https%3A%2F%2Fjune.example.com&code=12%2034") == nil)    // odd code
        #expect(link("june://other?server=https%3A%2F%2Fjune.example.com&code=123456") == nil)
        #expect(link("https://june.example-tailnet.ts.net/pair") == nil)                           // no code
        #expect(link("https://june.example-tailnet.ts.net/pair?code=123456") == nil)               // code must be after #
        #expect(link("https://june.example-tailnet.ts.net/other#code=123456") == nil)
    }

    @Test func pastingALinkOverALongerAddress() throws {
        let found = try #require(PairingLink.pasted(
            replacing: "https://junebackup.example-tailnet.ts.net/june/production",
            with: "https://june.example-tailnet.ts.net/pair#code=123456"))
        #expect(found.server == "https://june.example-tailnet.ts.net")
        #expect(found.code == "123456")
        #expect(PairingLink.pasted(replacing: "", with: "https://june.example-tailnet.ts.net/pair#code=123456") != nil)
    }

    @Test func typingALinkIsNotAPaste() {
        let typed = "https://june.example-tailnet.ts.net/pair#code=1"
        #expect(PairingLink.pasted(replacing: String(typed.dropLast()), with: typed) == nil)
        #expect(PairingLink.pasted(replacing: typed + "2", with: typed) == nil)   // deleting a character
        #expect(PairingLink.pasted(replacing: "june.example", with: "june.example-tailnet.ts.net") == nil) // not a link
    }

    @Test func plainAddressesAreNotLinks() {
        #expect(link("june.example-tailnet.ts.net:8787") == nil)
        #expect(link("http://june.example-tailnet.ts.net:8787") == nil)
        #expect(link("") == nil)
    }
}
