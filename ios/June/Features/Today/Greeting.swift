import Foundation

/// What Today says until the server has answered, and what the sample says: the hour decides, with the server's own
/// cut-offs (before 5 "Still up?", before 12 "Good morning.", before 18 "Good afternoon.", then "Good evening.").
enum Greeting {
    static func text(at date: Date = .now, calendar: Calendar = .autoupdatingCurrent) -> String {
        switch calendar.component(.hour, from: date) {
        case ..<5: "Still up?"
        case ..<12: "Good morning."
        case ..<18: "Good afternoon."
        default: "Good evening."
        }
    }
}
