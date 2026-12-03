import Foundation
import Testing
@testable import June

/// Contract 0.4: the call carries text only.
struct CallCodecTests {

    private func json(_ message: URLSessionWebSocketTask.Message) throws -> [String: Any] {
        guard case .string(let text) = message else { Issue.record("expected a text frame"); return [:] }
        return try #require(JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any])
    }

    @Test func encodesWhatYouSay() throws {
        let body = try json(CallCodec.encode(.say(id: "t1", text: "what's on today")))
        #expect(body["type"] as? String == "say")
        #expect(body["id"] as? String == "t1")
        #expect(body["text"] as? String == "what's on today")
    }

    @Test func encodesInterruptAndImage() throws {
        let interrupt = try json(CallCodec.encode(.interrupt))
        #expect(interrupt["type"] as? String == "interrupt")
        #expect(interrupt.count == 1)
        let image = try json(CallCodec.encode(.image(id: "img_1")))
        #expect(image["type"] as? String == "image")
        #expect(image["id"] as? String == "img_1")
    }

    @Test func decodesStateWordsAndSaid() {
        #expect(CallCodec.decode(#"{"type":"state","state":"speaking"}"#) == .state(.speaking))
        #expect(CallCodec.decode(#"{"type":"words","turn":"t1","text":"it's at "}"#) == .words(turn: "t1", text: "it's at "))
        #expect(CallCodec.decode(#"{"type":"said","turn":"t1","text":"It's at 71.","interrupted":false}"#)
                == .said(turn: "t1", text: "It's at 71.", interrupted: false))
        #expect(CallCodec.decode(#"{"type":"said","turn":"t1","text":"It's","interrupted":true}"#)
                == .said(turn: "t1", text: "It's", interrupted: true))
    }

    @Test func decodesError() {
        #expect(CallCodec.decode(#"{"type":"error","code":"unavailable","message":"No model"}"#)
                == .error(code: "unavailable", message: "No model"))
    }

    @Test func ignoresRemovedAndUnknownTypes() {
        #expect(CallCodec.decode(#"{"type":"caption","who":"you","text":"hi","final":true}"#) == nil)
        #expect(CallCodec.decode(#"{"type":"something_new"}"#) == nil)
        #expect(CallCodec.decode("not json") == nil)
    }
}

struct TurnTakerTests {

    @Test func sendsOnceAfterQuietFollowingFinalText() {
        var t = TurnTaker()
        t.heard("what's on", final: false, at: 0)
        t.heard("what's on today", final: true, at: 0.5)
        #expect(t.tick(at: 0.9) == nil)          // 0.4 s of quiet
        #expect(t.tick(at: 1.1) == "what's on today")
        #expect(t.tick(at: 2.0) == nil)          // nothing sent twice
    }

    @Test func gathersFinalsThatArriveInPieces() {
        var t = TurnTaker()
        t.heard("check the weather", final: true, at: 0)
        t.heard("and my calendar", final: true, at: 0.4)
        #expect(t.tick(at: 0.8) == nil)
        #expect(t.tick(at: 1.0) == "check the weather and my calendar")
    }

    @Test func waitsWhileUnfinishedTextIsPending() {
        var t = TurnTaker()
        t.heard("hello", final: true, at: 0)
        t.heard("how are", final: false, at: 0.3)
        #expect(t.caption == "hello how are")
        #expect(t.tick(at: 1.5) == nil)
        t.heard("how are you", final: true, at: 1.6)
        #expect(t.tick(at: 2.3) == "hello how are you")
    }

    @Test func unfinishedTextIsUsedAfterTooLong() {
        var t = TurnTaker()
        t.heard("stuck words", final: false, at: 0)
        #expect(t.tick(at: 1.0) == nil)
        #expect(t.tick(at: 2.6) == "stuck words")
    }

    @Test func emptyResultsDoNotCount() {
        var t = TurnTaker()
        t.heard("  ", final: true, at: 0)
        #expect(!t.hasSpeech)
        #expect(t.tick(at: 5) == nil)
    }
}

/// How long the phone waits after you stop depends on how what you said ends.
struct TurnTakerQuietTests {

    @Test func aFinishedQuestionGoesSooner() {
        var t = TurnTaker()
        t.heard("Is training done?", final: true, at: 0)
        #expect(t.tick(at: 0.2) == nil)
        #expect(t.tick(at: 0.3) == "Is training done?")
    }

    @Test func aClosedSentenceGoesSooner() {
        #expect(TurnTaker().quietNeeded(after: "Turn off the lights.") == 0.3)
        #expect(TurnTaker().quietNeeded(after: "Wait!") == 0.3)
    }

    @Test func wordsThatMayGoOnWaitAsBefore() {
        var t = TurnTaker()
        t.heard("what's on today", final: true, at: 0)
        #expect(t.tick(at: 0.5) == nil)
        #expect(t.tick(at: 0.6) == "what's on today")
    }

    @Test func aTrailingAndSoOrUmWaitsLonger() {
        for said in ["check the weather and", "I was going to say so", "it's um", "What's on my"] {
            #expect(TurnTaker().quietNeeded(after: said) == 1.2, "\(said)")
        }
        var t = TurnTaker()
        t.heard("Check the weather and.", final: true, at: 0)   // a full stop the recognizer added doesn't count
        #expect(t.tick(at: 0.9) == nil)
        t.heard("my calendar.", final: true, at: 1.0)
        #expect(t.tick(at: 1.2) == nil)
        #expect(t.tick(at: 1.3) == "Check the weather and. my calendar.")
    }

    @Test func aQuestionEndingOnSoStillGoesSooner() {
        #expect(TurnTaker().quietNeeded(after: "Why so?") == 0.3)
    }
}

struct SentenceSplitterTests {

    @Test func speaksCompleteSentencesAndKeepsTheRest() {
        var s = SentenceSplitter()
        #expect(s.add("it's at ") == [])
        #expect(s.add("71 percent. done ") == ["it's at 71 percent."])
        #expect(s.pending.trimmingCharacters(in: .whitespaces) == "done")
        #expect(s.add("around two") == [])
        #expect(s.flush() == ["done around two"])
        #expect(s.pending == "")
    }

    @Test func waitsForWhiteSpaceAfterTheMark() {
        var s = SentenceSplitter()
        #expect(s.add("It is 3.") == [])           // could be 3.5
        #expect(s.add("5 degrees. Cold") == ["It is 3.5 degrees."])
        #expect(s.flush() == ["Cold"])
    }

    @Test func splitsSeveralSentencesInOnePiece() {
        var s = SentenceSplitter()
        #expect(s.add("One. Two! Three? Four") == ["One.", "Two!", "Three?"])
        #expect(s.flush() == ["Four"])
    }

    @Test func keepsQuotesAndEllipsesWithTheirSentence() {
        var s = SentenceSplitter()
        #expect(s.add("She said \"go.\" Then left... Okay ") == ["She said \"go.\"", "Then left..."])
        #expect(s.flush() == ["Okay"])
    }

    @Test func newlinesEndASentence() {
        var s = SentenceSplitter()
        #expect(s.add("- milk\n- eggs\nDone") == ["- milk", "- eggs"])
        #expect(s.flush() == ["Done"])
    }

    @Test func resetDropsTheBuffer() {
        var s = SentenceSplitter()
        _ = s.add("half a sent")
        s.reset()
        #expect(s.flush() == [])
    }
}

/// June starts talking before her first sentence is written: the first piece of an answer is its first clause.
struct FirstClauseTests {

    @Test func theFirstPieceEndsAtAComma() {
        var s = SentenceSplitter()
        #expect(s.add("yeah, it's at ") == ["yeah,"])
        // Later pieces are whole sentences: this comma doesn't cut.
        #expect(s.add("71 percent, done around two. Then ") == ["it's at 71 percent, done around two."])
        #expect(s.flush() == ["Then"])
    }

    @Test func theFirstPieceEndsAfterSixWords() {
        var s = SentenceSplitter()
        #expect(s.add("the longer cable lands on") == [])
        #expect(s.add(" thursday morning ") == ["the longer cable lands on thursday"])
        #expect(s.add("at nine. ") == ["morning at nine."])
    }

    @Test func aShortFirstSentenceStillGoesWhole() {
        var s = SentenceSplitter()
        #expect(s.add("it still needs ethernet. the longer ") == ["it still needs ethernet."])
    }

    @Test func numbersAndTimesStayWhole() {
        var s = SentenceSplitter()
        #expect(s.add("about 1,000 at 3:30 ") == [])
        #expect(s.add("today. ") == ["about 1,000 at 3:30 today."])
    }

    @Test func aNumberKeepsItsUnit() {
        var s = SentenceSplitter()
        #expect(s.add("le taux prévu est de 50\u{202F}%. Ensuite ") == ["le taux prévu est de 50\u{202F}%."])
        var t = SentenceSplitter()
        #expect(t.add("the rate we expect is 50 ") == [])     // the next word hasn't begun yet
        #expect(t.add("%. then ") == ["the rate we expect is 50 %."])
    }

    @Test func numbersStayWithWhatFollows() {
        var s = SentenceSplitter()
        #expect(s.add("we copied about five more 1\u{00A0}000 photos from ") == ["we copied about five more 1\u{00A0}000 photos"])
        var t = SentenceSplitter()
        #expect(t.add("we copied about five more 1 200 photos from ") == ["we copied about five more 1 200 photos"])
    }

    @Test func aPriceStaysWhole() {
        var s = SentenceSplitter()
        #expect(s.add("the total for this repair is €") == [])
        #expect(s.add("1 200. ") == ["the total for this repair is €1 200."])
    }

    @Test func twoNumbersInARowStayWithTheirUnit() {
        var s = SentenceSplitter()
        #expect(s.add("the train leaves from platform 4 1") == [])
        #expect(s.add("0 minutes before yours. ") == ["the train leaves from platform 4 10 minutes", "before yours."])
    }

    @Test func aMixedFractionStaysWhole() {
        var s = SentenceSplitter()
        #expect(s.add("for this recipe you need 1 1") == [])
        #expect(s.add("/2 cups of milk. ") == ["for this recipe you need 1 1/2 cups", "of milk."])
    }

    @Test func aNewAnswerStartsEarlyAgain() {
        var s = SentenceSplitter()
        #expect(s.add("sure, ") == ["sure,"])
        #expect(s.add("one, two ") == [])
        #expect(s.flush() == ["one, two"])       // the answer is done
        #expect(s.add("okay, ") == ["okay,"])
        s.reset()                                // or it was cut off
        #expect(s.add("right, ") == ["right,"])
    }

    @Test func itCanBeTurnedOff() {
        var s = SentenceSplitter()
        s.firstClauseWords = nil
        #expect(s.add("yeah, the longer cable lands on thursday morning ") == [])
        #expect(s.add("at nine. ") == ["yeah, the longer cable lands on thursday morning at nine."])
    }
}


/// Words sent early (after the wait for unfinished text) aren't sent again when they're finished.
struct TurnTakerLateFinishTests {

    @Test func aLateFinishOfTheSameWordsIsNotANewTurn() {
        var turns = TurnTaker()
        let first = turns.heard("what's on my", final: false, at: 0)
        let early = turns.tick(at: 2.6)                            // used early, unfinished
        let finished = turns.heard("What's on my", final: true, at: 3)   // the same words, finished
        let after = turns.tick(at: 4)
        #expect(first && early == "what's on my")
        #expect(!finished && after == nil && !turns.hasSpeech)
    }

    @Test func onlyTheNewWordsMakeTheNextTurn() {
        var turns = TurnTaker()
        turns.heard("what's on my", final: false, at: 0)
        _ = turns.tick(at: 2.6)
        let isNew = turns.heard("What's on my calendar today?", final: true, at: 3)
        let next = turns.tick(at: 3.7)
        #expect(isNew && next == "calendar today?")
    }

    @Test func somethingElseEntirelyIsANewTurn() {
        var turns = TurnTaker()
        turns.heard("hang on", final: false, at: 0)
        _ = turns.tick(at: 2.6)
        let isNew = turns.heard("never mind", final: true, at: 3)
        let next = turns.tick(at: 3.7)
        #expect(isNew && next == "never mind")
    }

    @Test func aCorrectionAfterAnEarlySendGoesThrough() {
        var turns = TurnTaker()
        turns.heard("turn on the lights", final: false, at: 0)
        _ = turns.tick(at: 2.6)
        let isNew = turns.heard("turn off the lights", final: true, at: 3)
        let next = turns.tick(at: 3.7)
        #expect(isNew && next == "turn off the lights")
    }

    @Test func aSentenceSentEarlyTwiceIsMatchedWhole() {
        var turns = TurnTaker()
        turns.heard("what's on my", final: false, at: 0)
        let first = turns.tick(at: 2.6)
        turns.heard("what's on my calendar", final: false, at: 3)
        let second = turns.tick(at: 5.6)
        let isNew = turns.heard("What's on my calendar today?", final: true, at: 6)
        let third = turns.tick(at: 6.7)
        #expect(first == "what's on my" && second == "calendar")
        #expect(isNew && third == "today?")
    }
}

/// What the debug readout shows for one turn.
struct TurnTimingTests {

    @Test func stepsRunFromWhatYouSaidToJunesVoice() {
        let t = TurnTiming(turn: "t1", heard: 10, sent: 10.6, firstWords: 10.85, firstSpoken: 11.2, firstAudio: 11.3)
        #expect(t.steps.map(\.name) == ["Wait", "Server", "Text", "Voice"])
        #expect(t.lines == ["Wait 0.60 s", "Server 0.25 s", "Text 0.35 s", "Voice 0.10 s", "Total 1.30 s"])
    }

    @Test func aStepWithoutBothEndsIsLeftOut() {
        let sentOnly = TurnTiming(turn: "t1", heard: 10, sent: 10.6)
        #expect(sentOnly.lines == ["Wait 0.60 s"])
        #expect(sentOnly.total == nil)
        let noSend = TurnTiming(turn: "t2", heard: 10, firstWords: 11, firstSpoken: 11.5)
        #expect(noSend.lines == ["Text 0.50 s"])
    }
}

/// June speaks with the best voice installed.
struct VoicePickTests {
    private let compact = VoicePick.Voice(id: "compact.samantha", name: "Samantha", language: "en-US", quality: 1)
    private let enhanced = VoicePick.Voice(id: "enhanced.samantha", name: "Samantha", language: "en-US", quality: 2)
    private let premium = VoicePick.Voice(id: "premium.ava", name: "Ava", language: "en-US", quality: 3)
    private let british = VoicePick.Voice(id: "premium.serena", name: "Serena", language: "en-GB", quality: 3)

    @Test func premiumThenEnhancedThenCompact() {
        #expect(VoicePick.best(of: [compact, enhanced, premium], language: "en-US", defaultName: "Samantha") == premium)
        #expect(VoicePick.best(of: [compact, enhanced], language: "en-US", defaultName: "Samantha") == enhanced)
        #expect(VoicePick.best(of: [compact], language: "en-US", defaultName: "Samantha") == compact)
    }

    @Test func theLanguageComesFirst() {
        #expect(VoicePick.best(of: [compact, british], language: "en-US", defaultName: "Samantha") == compact)
        #expect(VoicePick.best(of: [british], language: "en-IE", defaultName: nil) == british)
        #expect(VoicePick.best(of: [british], language: "fr-FR", defaultName: nil) == nil)
    }

    @Test func theDefaultVoiceWinsATie() {
        let zoe = VoicePick.Voice(id: "enhanced.zoe", name: "Zoe", language: "en-US", quality: 2)
        #expect(VoicePick.best(of: [zoe, enhanced], language: "en-US", defaultName: "Samantha") == enhanced)
        #expect(VoicePick.best(of: [zoe, enhanced], language: "en-US", defaultName: "Zoe") == zoe)
    }

    @Test func noveltyVoicesAreNeverPicked() {
        let bells = VoicePick.Voice(id: "novelty.bells", name: "Bells", language: "en-US", quality: 3, novelty: true)
        #expect(VoicePick.best(of: [bells, compact], language: "en-US", defaultName: nil) == compact)
    }
}
