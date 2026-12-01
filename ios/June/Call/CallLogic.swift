import Foundation

/// Decides when what you said is finished. Pure and clock-free: callers pass the time in.
///
/// Final recognition results pile up in `gathered`. Once nothing new has been heard for `quiet`
/// seconds and no unfinished (volatile) text is pending, `tick` hands back everything gathered.
/// If the recognizer keeps unfinished text for `maxWait` seconds without finishing it, that text is
/// used as is, so a turn never hangs. When the recognizer later finishes those same words, they're
/// not sent again: only words beyond what was already used make a new turn.
struct TurnTaker: Equatable {
    var quiet: TimeInterval = 0.6
    var maxWait: TimeInterval = 2.5

    private(set) var gathered = ""
    private(set) var volatile = ""
    private var lastHeard: TimeInterval = 0
    /// Unfinished words already used for a turn, waiting for the recognizer's final version of them.
    private var usedEarly: [String] = []

    /// Everything heard in this turn so far, for the live caption.
    var caption: String { [gathered, volatile].filter { !$0.isEmpty }.joined(separator: " ") }
    var hasSpeech: Bool { !caption.isEmpty }

    /// A recognition result. Empty text is ignored. Returns true when it's new speech, false when it
    /// only finishes words already used for a turn (so it isn't you talking over June).
    @discardableResult
    mutating func heard(_ text: String, final: Bool, at now: TimeInterval) -> Bool {
        var text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if !usedEarly.isEmpty {
            let words = text.split(whereSeparator: \.isWhitespace).map(String.init)
            let said = words.map(Self.plain), early = usedEarly.map(Self.plain)
            if said.starts(with: early) {
                text = words.dropFirst(early.count).joined(separator: " ")   // only what's new
            } else if early.starts(with: said) {
                text = ""   // still the same words, finished or not
            } else if Self.overlap(early, said) >= 0.5 {
                // The recognizer reworded what it already heard ("what's on my" → "what is on my"):
                // everything up to the last word already sent stands for it; what follows is new.
                let cut = early.last.flatMap { said.lastIndex(of: $0) }.map { $0 + 1 } ?? min(early.count, words.count)
                text = words.dropFirst(cut).joined(separator: " ")
            }
            if final { usedEarly = [] }
            guard !text.isEmpty else {
                if final { volatile = "" }
                return false
            }
        }
        if final {
            volatile = ""
            guard !text.isEmpty else { return false }
            gathered = gathered.isEmpty ? text : gathered + " " + text
        } else {
            volatile = text
            guard !text.isEmpty else { return false }
        }
        lastHeard = now
        return true
    }

    /// How many of the words already sent are in a new recognition, as a share of them.
    private static func overlap(_ early: [String], _ said: [String]) -> Double {
        guard !early.isEmpty else { return 0 }
        let heard = Set(said)
        return Double(early.filter { heard.contains($0) }.count) / Double(early.count)
    }

    /// A word without case or punctuation, to compare recognitions of the same speech.
    private static func plain(_ word: String) -> String {
        word.lowercased().filter { $0.isLetter || $0.isNumber }
    }

    /// Returns the text to send as one `say` when the turn is over.
    mutating func tick(at now: TimeInterval) -> String? {
        let idle = now - lastHeard
        if !volatile.isEmpty, idle >= maxWait {
            // Added to what was sent early before, so a sentence sent early twice is still matched whole.
            usedEarly += volatile.split(whereSeparator: \.isWhitespace).map(String.init)
            gathered = gathered.isEmpty ? volatile : gathered + " " + volatile
            volatile = ""
        }
        guard volatile.isEmpty, !gathered.isEmpty, idle >= quiet else { return nil }
        let out = gathered
        gathered = ""
        return out
    }

    mutating func reset() {
        gathered = ""
        volatile = ""
        usedEarly = []
    }
}

/// Cuts June's answer into sentences as the pieces arrive. A sentence is complete once its
/// ending mark is followed by white space ("3.5" and "71.2%" stay whole). The rest stays buffered
/// until more arrives or `flush` is called.
struct SentenceSplitter: Equatable {
    private var buffer = ""

    /// Adds a piece and returns the sentences it completed, trimmed.
    mutating func add(_ piece: String) -> [String] {
        buffer += piece
        var out: [String] = []
        var start = buffer.startIndex
        var i = buffer.startIndex
        while i < buffer.endIndex {
            let c = buffer[i]
            let next = buffer.index(after: i)
            if c == "\n" {
                emit(start..<i, into: &out)
                start = next
            } else if Self.enders.contains(c) {
                // Take a run of enders and closing quotes, then require white space after it.
                var end = next
                while end < buffer.endIndex, Self.enders.contains(buffer[end]) || Self.closers.contains(buffer[end]) {
                    end = buffer.index(after: end)
                }
                guard end < buffer.endIndex else { break }   // might continue ("3." then "5")
                if buffer[end].isWhitespace {
                    emit(start..<end, into: &out)
                    start = end
                }
                i = end
                continue
            }
            i = next
        }
        buffer = String(buffer[start...])
        return out
    }

    /// Whatever is left, as a last sentence.
    mutating func flush() -> [String] {
        var out: [String] = []
        emit(buffer.startIndex..<buffer.endIndex, into: &out)
        buffer = ""
        return out
    }

    mutating func reset() { buffer = "" }

    var pending: String { buffer }

    private static let enders: Set<Character> = [".", "!", "?", "…"]
    private static let closers: Set<Character> = ["\"", "'", "”", "’", ")"]

    private func emit(_ range: Range<String.Index>, into out: inout [String]) {
        let s = buffer[range].trimmingCharacters(in: .whitespacesAndNewlines)
        if s.contains(where: { $0.isLetter || $0.isNumber }) { out.append(s) }
    }
}
