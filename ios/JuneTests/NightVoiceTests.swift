import Foundation
import Testing
@testable import June

/// `Night.voice` (contract 0.3.1): how often June sounded like a bot.
struct NightVoiceTests {

    private func night(_ json: String) throws -> Night {
        try JuneCoding.makeDecoder().decode(Night.self, from: Data(json.utf8))
    }

    @Test func decodesVoiceWithATestSet() throws {
        let n = try night("""
        { "date": "2026-11-29", "pebble": "clay", "note": "Shorter replies.", "changes": [],
          "voice": { "checked": 120, "flagged": 3, "rewritten": 3, "test_flagged": 1, "test_questions": 20 } }
        """)
        let voice = try #require(n.voice)
        #expect(voice.testFlagged == 1)
        #expect(voice.testQuestions == 20)
        #expect(voice.summary == "3 of 120 things June wrote sounded like a bot, and she rewrote 3 · 1 of 20 test answers did")
    }

    @Test func decodesVoiceWithoutATestSet() throws {
        let n = try night("""
        { "date": "2026-11-28", "pebble": "lilac", "note": "No weather cards.", "changes": [],
          "voice": { "checked": 86, "flagged": 0, "rewritten": 0 } }
        """)
        #expect(n.voice?.testFlagged == nil)
        #expect(n.voice?.summary == "Never sounded like a bot · 86 checked")
    }

    @Test func voiceIsOptional() throws {
        let n = try night(#"{ "date": "2026-11-27", "pebble": "ochre", "note": "Trip board.", "changes": [] }"#)
        #expect(n.voice == nil)
    }

    @Test func summaryEdges() {
        #expect(Night.Voice(checked: 0, flagged: 0, rewritten: 0).summary == nil)
        #expect(Night.Voice(checked: 10, flagged: 2, rewritten: 1).summary == "2 of 10 things June wrote sounded like a bot, and she rewrote 1")
        #expect(Night.Voice(checked: 0, flagged: 0, rewritten: 0, testFlagged: 2, testQuestions: 20).summary
                == "2 of 20 test answers sounded like a bot")
    }
}
