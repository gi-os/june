import Foundation

/// A count with its noun, for lines like "1 board · 12 items". The noun takes an "s" for any count but one, and the
/// number follows the phone's region ("1,234" or "1.234"). The words stay English: the app has no other language.
enum CountText {
    /// "1 board", "12 boards". `plural` is for a noun that does not just add an "s".
    static func count(_ n: Int, _ noun: String, plural: String? = nil, locale: Locale = .autoupdatingCurrent) -> String {
        "\(number(n, locale: locale)) \(n == 1 ? noun : (plural ?? noun + "s"))"
    }

    /// "1 item", "1,234 items".
    static func items(_ n: Int, locale: Locale = .autoupdatingCurrent) -> String {
        count(n, "item", locale: locale)
    }

    /// "1,234" in the phone's own format.
    static func number(_ n: Int, locale: Locale = .autoupdatingCurrent) -> String {
        n.formatted(.number.locale(locale))
    }
}

/// A time of day the server sends as "HH:MM" ("07:45", "13:30"), shown the way the phone shows times.
enum ClockText {
    /// "7:45 AM" or "07:45", by the phone's region and its 12 or 24 hour setting. Text that is not "HH:MM" comes back as it is.
    static func format(_ time: String, locale: Locale = .autoupdatingCurrent) -> String {
        let parts = time.split(separator: ":", omittingEmptySubsequences: false).map { Int($0) }
        guard parts.count == 2, let hour = parts[0], let minute = parts[1], (0..<24).contains(hour), (0..<60).contains(minute) else {
            return time
        }
        // The same wall-clock time on a fixed day in one time zone, so a daylight saving change on the phone never moves it.
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = .gmt
        guard let date = calendar.date(from: DateComponents(year: 2001, month: 1, day: 1, hour: hour, minute: minute)) else { return time }
        return date.formatted(Date.FormatStyle(date: .omitted, time: .shortened, locale: locale, calendar: calendar, timeZone: .gmt))
    }
}

/// Lines made of short parts joined by " · " ("Everything · 4 boards · 19 pages").
enum LineText {
    /// The parts of a line, split at its " · ". With `keepNumbersWithNouns`, each part also keeps its numbers to their nouns.
    static func parts(_ line: String, keepNumbersWithNouns keep: Bool = false) -> [String] {
        line.components(separatedBy: " · ").map { keep ? keepNumbersWithNouns($0) : $0 }.filter { !$0.isEmpty }
    }

    /// A non-breaking space between a number and the word after it, so "2 reminders due" never breaks after the 2.
    static func keepNumbersWithNouns(_ text: String) -> String {
        let characters = Array(text)
        var result = ""
        for (index, character) in characters.enumerated() {
            if character == " ", index > 0, index + 1 < characters.count, characters[index - 1].isNumber, characters[index + 1].isLetter {
                result.append("\u{00A0}")
            } else {
                result.append(character)
            }
        }
        return result
    }
}
