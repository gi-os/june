import Foundation

// What the widgets and Siri read (contract 0.11, "Siri, widgets and Live Activities"). Compiled into the app and into the
// widget extension.

/// `GET /glance`: Today's top cards and two counts. The server already follows the notification rules for the titles (a
/// card from a `never_send` source, a space that isn't allowed to go to the cloud, or Money says only "June has something
/// for you"), because a widget shows on the Lock Screen.
struct Glance: Decodable, Equatable, Sendable {
    struct Card: Decodable, Equatable, Sendable, Identifiable {
        var id: String
        var kind: String?
        var tag: String?
        /// A pebble name (`clay`, `sage`, ...), for a dot of color.
        var pebble: String?
        var title: String
        var proposalId: String?
    }

    var date: String?
    var cards: [Card]
    /// Proposals waiting for your OK.
    var waiting: Int
    /// Desk tasks that are working.
    var working: Int
    var updatedAt: Date?

    /// What a widget or Siri says when there is nothing to show.
    static let nothingToday = "Nothing waiting."

    /// One line for a small space: the count that needs you first, else the top card.
    var headline: String {
        if waiting > 0 { return waiting == 1 ? "1 waiting for you" : "\(waiting) waiting for you" }
        if let first = cards.first { return first.title }
        return Self.nothingToday
    }

    /// What Siri says for "What's on my Today".
    var spoken: String {
        var parts: [String] = []
        if waiting > 0 { parts.append(waiting == 1 ? "One thing is waiting for your OK." : "\(waiting) things are waiting for your OK.") }
        if working > 0 { parts.append(working == 1 ? "June is working on one task." : "June is working on \(working) tasks.") }
        let titles = cards.prefix(3).map(\.title)
        if !titles.isEmpty { parts.append("On Today: " + titles.joined(separator: ". ") + ".") }
        return parts.isEmpty ? Self.nothingToday : parts.joined(separator: " ")
    }
}

enum GlanceFetch {
    enum Failure: Error, Equatable { case noConnection, badAddress, notAvailable, badAnswer }

    /// Asks the home server for the glance with the device token. Plain `http` goes only to this phone itself: a widget
    /// fetches in the background and can't tell that Tailscale is on.
    static func fetch(connection: SharedConnection?, session: URLSession = .shared, timeout: TimeInterval = 10) async throws -> Glance {
        guard let connection else { throw Failure.noConnection }
        guard var base = URL(string: connection.server), let scheme = base.scheme?.lowercased(), let host = base.host(), !host.isEmpty,
              scheme == "https" || (scheme == "http" && PrivatePush.allowsBackgroundPlainHTTP(host: host)) else { throw Failure.badAddress }
        base.append(path: "v1/glance")
        var request = URLRequest(url: base, timeoutInterval: timeout)
        request.setValue("Bearer \(connection.token)", forHTTPHeaderField: "Authorization")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse, http.statusCode == 200 else { throw Failure.notAvailable }
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        decoder.dateDecodingStrategy = .custom { decoder in
            let raw = try decoder.singleValueContainer().decode(String.self)
            if let date = ISO8601DateFormatter().date(from: raw) { return date }
            let fractional = ISO8601DateFormatter()
            fractional.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
            if let date = fractional.date(from: raw) { return date }
            throw DecodingError.dataCorrupted(.init(codingPath: decoder.codingPath, debugDescription: "Bad date"))
        }
        guard let glance = try? decoder.decode(Glance.self, from: data) else { throw Failure.badAnswer }
        return glance
    }
}
