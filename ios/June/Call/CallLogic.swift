import Foundation

/// Decides when what you said is finished. Pure and clock-free: callers pass the time in.
///
/// Final recognition results pile up in `gathered`. Once nothing new has been heard for long enough
/// and no unfinished (volatile) text is pending, `tick` hands back everything gathered. How long is
/// long enough depends on how what you said ends (`quietNeeded`): `quickQuiet` after a question or a
/// sentence the recognizer closed, `longQuiet` after a word that promises more ("and", "so", "um"),
/// and `quiet` otherwise.
/// If the recognizer keeps unfinished text for `maxWait` seconds without finishing it, that text is
/// used as is, so a turn never hangs. When the recognizer later finishes those same words, they're
/// not sent again: only words beyond what was already used make a new turn.
struct TurnTaker: Equatable {
    var quiet: TimeInterval = 0.6
    var quickQuiet: TimeInterval = 0.3
    var longQuiet: TimeInterval = 1.2
    var maxWait: TimeInterval = 2.5

    private(set) var gathered = ""
    private(set) var volatile = ""
    /// When new words were last heard: the end of what you said, as far as the recognizer knows.
    private(set) var lastHeard: TimeInterval = 0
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
            }
            // Anything else counts as new speech. A reworded sentence may then be sent twice, but a
            // correction ("turn off the lights" after "turn on the lights") is never thrown away.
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

    /// How long to wait for more after `text` before it's sent.
    func quietNeeded(after text: String) -> TimeInterval {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let last = trimmed.split(whereSeparator: \.isWhitespace).last else { return quiet }
        if trimmed.last != "?", Self.goesOn.contains(Self.plain(String(last))) { return longQuiet }
        if let mark = trimmed.last, Self.finished.contains(mark) { return quickQuiet }
        return quiet
    }

    /// Words a sentence doesn't end on: you're still going.
    private static let goesOn: Set<String> = [
        "and", "so", "but", "or", "because", "cause", "um", "umm", "uh", "er", "erm", "the", "a", "an", "my", "your",
    ]
    private static let finished: Set<Character> = [".", "?", "!"]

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
        guard volatile.isEmpty, !gathered.isEmpty, idle >= quietNeeded(after: gathered) else { return nil }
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

/// Cuts June's answer into pieces to speak as the text arrives. A sentence is complete once its
/// ending mark is followed by white space ("3.5" and "71.2%" stay whole). The rest stays buffered
/// until more arrives or `flush` is called.
///
/// The first piece of an answer goes sooner: at the first comma (or semicolon, colon or dash) followed by white space,
/// or after `firstClauseWords` words, whichever comes first, so June starts talking before her first sentence is
/// written. Every later piece is a whole sentence, which sounds better. `flush` (the answer is done) and `reset`
/// (it was cut off) start a new answer.
struct SentenceSplitter: Equatable {
    /// The most words the first piece waits for. Nil: the first piece is a whole sentence too.
    var firstClauseWords: Int? = 6
    private var buffer = ""
    /// Whether this answer has handed out a piece yet.
    private var started = false

    /// Adds a piece and returns the pieces it completed, trimmed.
    mutating func add(_ piece: String) -> [String] {
        buffer += piece
        var out: [String] = []
        var start = buffer.startIndex
        var i = buffer.startIndex
        var words = 0          // words finished since `start`
        var inWord = false
        func cut(at end: String.Index, into out: inout [String]) {
            emit(start..<end, into: &out)
            start = end
            words = 0
            inWord = false
        }
        while i < buffer.endIndex {
            let c = buffer[i]
            let next = buffer.index(after: i)
            let early = !started && out.isEmpty && firstClauseWords != nil
            if c == "\n" {
                cut(at: i, into: &out)
                start = next
            } else if Self.enders.contains(c) {
                // Take a run of enders and closing quotes, then require white space after it.
                var end = next
                while end < buffer.endIndex, Self.enders.contains(buffer[end]) || Self.closers.contains(buffer[end]) {
                    end = buffer.index(after: end)
                }
                guard end < buffer.endIndex else { break }   // might continue ("3." then "5")
                if buffer[end].isWhitespace { cut(at: end, into: &out) } else { inWord = true }
                i = end
                continue
            } else if early, Self.pauses.contains(c), next < buffer.endIndex, buffer[next].isWhitespace {
                cut(at: next, into: &out)                    // "yeah," goes now ("1,000" stays whole)
            } else if c.isWhitespace, !Self.joiners.contains(c) {
                if inWord { words += 1; inWord = false }
                // Only where the next word has begun, so "50 %" keeps its unit, and never inside a number grouped
                // with spaces ("1 200", "€1 200"). "platform 4 10 minutes" is two numbers and can be cut between them.
                if early, let most = firstClauseWords, words >= most, wordStarts(at: next) == true {
                    let afterDigit = i > buffer.startIndex && buffer[buffer.index(before: i)].isNumber
                    if !(afterDigit && buffer[next].isNumber) || digitGroup(at: next) == false { cut(at: i, into: &out) }
                }
            } else {
                inWord = true
            }
            i = next
        }
        buffer = String(buffer[start...])
        if !out.isEmpty { started = true }
        return out
    }

    /// Whatever is left, as the answer's last piece. The next piece added starts a new answer.
    mutating func flush() -> [String] {
        var out: [String] = []
        emit(buffer.startIndex..<buffer.endIndex, into: &out)
        buffer = ""
        started = false
        return out
    }

    /// Drops what's buffered and starts a new answer, whose first piece goes early again.
    mutating func reset() {
        buffer = ""
        started = false
    }

    var pending: String { buffer }

    private static let enders: Set<Character> = [".", "!", "?", "…"]
    private static let closers: Set<Character> = ["\"", "'", "”", "’", ")"]
    private static let pauses: Set<Character> = [",", ";", ":", "—", "–"]
    /// Spaces inside one value ("50 %", "1 000"): part of the word, never a place to cut.
    private static let joiners: Set<Character> = ["\u{00A0}", "\u{202F}", "\u{2007}"]
    private static let signs: Set<Character> = ["+", "-", "−"]

    /// Whether a word that can start a new piece begins at `j`: a letter, a digit, or a sign or currency symbol
    /// before a digit ("€12", "-3"). Nil while the text so far can't tell.
    private func wordStarts(at j: String.Index) -> Bool? {
        guard j < buffer.endIndex else { return nil }
        let c = buffer[j]
        if c.isLetter || c.isNumber { return true }
        guard c.isCurrencySymbol || Self.signs.contains(c) else { return false }
        let k = buffer.index(after: j)
        guard k < buffer.endIndex else { return nil }
        return buffer[k].isNumber
    }

    /// Whether the digits at `j` are a group of three that carries on a number ("1 200"). Nil while they may go on.
    private func digitGroup(at j: String.Index) -> Bool? {
        var k = j
        var count = 0
        while k < buffer.endIndex, buffer[k].isNumber {
            count += 1
            k = buffer.index(after: k)
        }
        guard k < buffer.endIndex else { return nil }
        return count == 3
    }

    private func emit(_ range: Range<String.Index>, into out: inout [String]) {
        let s = buffer[range].trimmingCharacters(in: .whitespacesAndNewlines)
        if s.contains(where: { $0.isLetter || $0.isNumber }) { out.append(s) }
    }
}

/// When each step of one call turn happened on this phone, in `systemUptime` seconds, for the debug readout.
/// The server logs its own steps for the same turn ("call t3: ..."), so the two can be put side by side.
struct TurnTiming: Equatable, Sendable {
    let turn: String
    /// The recognizer's last new words for this turn.
    var heard: TimeInterval?
    /// `say` handed to the socket.
    var sent: TimeInterval?
    /// June's first `words` for this turn.
    var firstWords: TimeInterval?
    /// The first piece of the answer handed to the synthesizer.
    var firstSpoken: TimeInterval?
    /// The first audio of the answer handed to the speaker.
    var firstAudio: TimeInterval?

    /// Each step that has both ends, in order, in seconds: the turn ending, the server, the phone waiting for a
    /// sentence, and the voice.
    var steps: [(name: String, seconds: TimeInterval)] {
        let marks: [(String, TimeInterval?)] = [("Wait", sent), ("Server", firstWords), ("Text", firstSpoken), ("Voice", firstAudio)]
        var out: [(name: String, seconds: TimeInterval)] = []
        var last = heard
        for (name, mark) in marks {
            if let last, let mark { out.append((name, mark - last)) }
            last = mark
        }
        return out
    }

    /// From the last words heard to June's first audio.
    var total: TimeInterval? {
        guard let heard, let firstAudio else { return nil }
        return firstAudio - heard
    }

    /// One line per step, then the total: "Wait 0.61 s".
    var lines: [String] {
        var out = steps.map { "\($0.name) \(Self.seconds($0.seconds))" }
        if let total { out.append("Total \(Self.seconds(total))") }
        return out
    }

    private static func seconds(_ value: TimeInterval) -> String {
        String(format: "%.2f s", max(0, value))
    }
}

/// Picks June's voice from the ones on this phone: the best quality there is for the language (premium, then
/// enhanced, then the compact default), and among those the system's default voice when it comes in that quality.
/// Novelty voices and Personal Voice are never picked. Pure, so it can be tested without the voices installed.
enum VoicePick {
    struct Voice: Equatable {
        let id: String
        let name: String
        /// "en-US"
        let language: String
        /// 1 default (compact), 2 enhanced, 3 premium, as `AVSpeechSynthesisVoiceQuality` numbers them.
        let quality: Int
        var novelty = false
    }

    /// The voice to use for `language`, or nil when none fits. `defaultName` is the system's own pick.
    static func best(of voices: [Voice], language: String, defaultName: String?) -> Voice? {
        let usable = voices.filter { !$0.novelty }
        var pool = usable.filter { $0.language == language }
        if pool.isEmpty {
            let base = language.split(separator: "-").first.map(String.init) ?? language
            pool = usable.filter { $0.language == base || $0.language.hasPrefix(base + "-") }
        }
        return pool.min { a, b in
            if a.quality != b.quality { return a.quality > b.quality }
            if (a.name == defaultName) != (b.name == defaultName) { return a.name == defaultName }
            return a.id < b.id
        }
    }
}
