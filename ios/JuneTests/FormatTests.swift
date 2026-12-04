import Foundation
import Testing
@testable import June

private let us = Locale(identifier: "en_US")
private let gb = Locale(identifier: "en_GB")
private let de = Locale(identifier: "de_DE")

/// iOS puts a narrow no-break space before AM and PM and a no-break space before a currency sign.
private func plain(_ text: String) -> String {
    text.replacingOccurrences(of: "\u{202F}", with: " ").replacingOccurrences(of: "\u{00A0}", with: " ")
}

/// Counts, dates, times, numbers and money follow the phone's region, and "1 board" is not "1 boards" (issue 486).
struct CountTextTests {
    @Test func oneIsSingularAnythingElseIsPlural() {
        #expect(CountText.count(1, "board", locale: us) == "1 board")
        #expect(CountText.count(0, "board", locale: us) == "0 boards")
        #expect(CountText.count(12, "board", locale: us) == "12 boards")
        #expect(CountText.items(1, locale: us) == "1 item")
        #expect(CountText.items(2, locale: us) == "2 items")
        #expect(CountText.count(1, "question", locale: us) == "1 question")
        #expect(CountText.count(2, "person", plural: "people", locale: us) == "2 people")
    }

    @Test func theNumberFollowsThePhonesRegion() {
        #expect(CountText.items(1_234, locale: us) == "1,234 items")
        #expect(CountText.items(1_234, locale: de) == "1.234 items")
        #expect(CountText.number(1_234_567, locale: us) == "1,234,567")
    }

    @Test func theBotCheckSaysOneThingOrMany() {
        #expect(Night.Voice(checked: 1, flagged: 1, rewritten: 0).summary == "1 of 1 thing June wrote sounded like a bot, and she rewrote none")
        #expect(Night.Voice(checked: 120, flagged: 3, rewritten: 3).summary == "3 of 120 things June wrote sounded like a bot, and she rewrote 3")
        #expect(Night.Voice(checked: 0, flagged: 0, rewritten: 0, testFlagged: 1, testQuestions: 1).summary
                == "1 of 1 test answer sounded like a bot")
        #expect(Night.Voice(checked: 0, flagged: 0, rewritten: 0, testFlagged: 1, testQuestions: 20).summary
                == "1 of 20 test answers sounded like a bot")
    }
}

struct ClockTextTests {
    @Test func theServersHourAndMinuteFollowThePhonesClock() {
        #expect(plain(ClockText.format("07:45", locale: us)) == "7:45 AM")
        #expect(plain(ClockText.format("13:30", locale: us)) == "1:30 PM")
        #expect(plain(ClockText.format("00:05", locale: us)) == "12:05 AM")
        // German writes 24-hour time; its data decides whether the hour has a leading zero.
        #expect(["07:45", "7:45"].contains(ClockText.format("07:45", locale: de)))
        #expect(ClockText.format("13:30", locale: de) == "13:30")
        #expect(ClockText.format("13:30", locale: gb) == "13:30")
    }

    @Test func textThatIsNotATimeComesBackAsItIs() {
        #expect(ClockText.format("soon", locale: us) == "soon")
        #expect(ClockText.format("25:00", locale: us) == "25:00")
        #expect(ClockText.format("12:61", locale: us) == "12:61")
        #expect(ClockText.format("12:00:30", locale: us) == "12:00:30")
        #expect(ClockText.format("", locale: us) == "")
        #expect(plain(ClockText.format("7:45", locale: us)) == "7:45 AM")
    }
}

struct DayKeyFormatTests {
    @Test func dayNamesAndDatesFollowThePhonesRegion() {
        #expect(DayKey.short("2026-11-24", locale: us) == "Nov 24")
        #expect(DayKey.long("2026-11-24", locale: us) == "Tuesday, Nov 24")
        #expect(DayKey.weekdayShort("2026-11-24", locale: us) == "Tue")
        #expect(DayKey.weekdayWide("2026-11-24", locale: us) == "Tuesday")
        #expect(DayKey.dayNumber("2026-11-24", locale: us) == "24")
        #expect(DayKey.monthYear("2026-11-24", locale: us) == "November 2026")
        #expect(DayKey.short("2026-11-24", locale: de) != DayKey.short("2026-11-24", locale: us))
        #expect(DayKey.long("2026-11-24", locale: de).contains("Dienstag"))
    }

    @Test func theKeysThemselvesDoNotChangeWithTheRegion() throws {
        let date = try #require(DayKey.date("2026-11-24"))
        #expect(DayKey.key(date) == "2026-11-24")
        #expect(DayKey.shift("2026-11-30", days: 1) == "2026-12-01")
        #expect(DayKey.short("not a day", locale: de) == "not a day")
    }
}

struct MoneyFormatTests {
    @Test func moneyFollowsThePhonesRegion() {
        let price = Money(amount: "1234.5", currency: "EUR")
        #expect(plain(price.text(in: us)) == "€1,234.50")
        #expect(plain(price.text(in: de)) == "1.234,50 €")
        #expect(plain(Money(amount: "6.75").text(in: us)) == "$6.75")
    }

    @Test func anAmountThatIsNotANumberKeepsItsText() {
        #expect(Money(amount: "lots", currency: "USD").text(in: de) == "lots USD")
    }

    @Test func chartNumbersFollowThePhonesRegion() {
        #expect(AppUnit.format(1_234.5, unit: "$", compact: false, locale: us) == "$1,234.5")
        #expect(AppUnit.format(1_234.5, unit: "$", compact: false, locale: de) == "$1.234,5")
        #expect(AppUnit.format(41.25, unit: nil, compact: false, locale: de) == "41,25")
    }
}

struct RelativeTextTests {
    private let now = Date(timeIntervalSince1970: 1_796_300_000)

    @Test func relativeTimesTakeTheLocaleTheyAreGiven() {
        #expect(JobText.relative(now.addingTimeInterval(3 * 3600), now: now, locale: us) == "in 3 hours")
        #expect(GateText.relative(now.addingTimeInterval(-5 * 60), now: now, locale: us) == "5 minutes ago")
        #expect(JobText.relative(now.addingTimeInterval(3 * 3600), now: now, locale: Locale(identifier: "fr_FR")) != "in 3 hours")
    }

    @Test func placeInLineStaysEnglishWhereTheLanguageIsEnglish() {
        #expect(QueueText.ordinal(2, locale: us) == "2nd")
        #expect(QueueText.ordinal(3, locale: gb) == "3rd")
        #expect(QueueText.line(position: 2) == "Queued · 2nd in line")
    }

    @Test func aRemindersDayAndTimeFollowTheCalendarsRegion() throws {
        func makeCalendar(_ identifier: String) -> Calendar {
            var calendar = Calendar(identifier: .gregorian)
            calendar.timeZone = TimeZone(identifier: "America/New_York")!
            calendar.locale = Locale(identifier: identifier)
            return calendar
        }
        let today = try #require(ISO8601DateFormatter().date(from: "2026-12-02T12:00:00-05:00"))
        let afternoon = try #require(ReminderDue.parse("2026-12-03T15:41:00-05:00"))
        #expect(plain(ReminderDueText.text(afternoon, now: today, calendar: makeCalendar("en_US"))) == "Tomorrow, 3:41 PM")
        #expect(ReminderDueText.text(afternoon, now: today, calendar: makeCalendar("en_GB")) == "Tomorrow, 15:41")
        let later = ReminderDue.day(year: 2026, month: 12, day: 7)
        #expect(ReminderDueText.text(later, now: today, calendar: makeCalendar("en_US")) == "Mon, Dec 7")
        #expect(ReminderDueText.text(later, now: today, calendar: makeCalendar("en_GB")) != "Mon, Dec 7")
    }
}
