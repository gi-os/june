import Foundation
#if canImport(ActivityKit) && !targetEnvironment(macCatalyst)
import ActivityKit
#endif

/// What a Live Activity shows (contract 0.11). The app starts one while it is open (an order, a task that is working);
/// the server then updates it with a `LiveState`, which holds a status, a step number and a time, never words.
struct JuneLiveAttributes: Hashable {
    /// The `LiveState` of the contract: what the server sends in each Live Activity push.
    struct ContentState: Codable, Hashable {
        enum Status: String, Codable, Hashable {
            case working, needsYou = "needs_you", done, failed
        }
        var status: Status
        /// Which of `steps` is the current one, counting from 1.
        var step: Int?
        var eta: Date?

        init(status: Status, step: Int? = nil, eta: Date? = nil) { self.status = status; self.step = step; self.eta = eta }

        /// A status this app doesn't know reads as working, so an update from a newer server still shows something.
        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            let raw = try c.decodeIfPresent(String.self, forKey: .status) ?? "working"
            status = Status(rawValue: raw) ?? .working
            step = try? c.decodeIfPresent(Int.self, forKey: .step)
            eta = try? c.decodeIfPresent(Date.self, forKey: .eta)
        }

        var isFinished: Bool { status == .done || status == .failed }
    }

    /// The words, set when the activity starts: "Order from Café Rouge".
    var title: String
    var steps: [String]?
    /// `june://…`, opened when the activity is tapped.
    var link: String

    /// The step name for a content state, or nil.
    func stepName(for state: ContentState) -> String? {
        guard let steps, let step = state.step, steps.indices.contains(step - 1) else { return nil }
        return steps[step - 1]
    }
}

#if canImport(ActivityKit) && !targetEnvironment(macCatalyst)
// ActivityKit isn't on the Mac, so only the type's words and logic are shared there.
extension JuneLiveAttributes: ActivityAttributes {}
#endif
