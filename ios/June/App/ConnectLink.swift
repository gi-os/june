import Foundation

/// `june://connect/<source id>`: a Today card's link that starts connecting that source, as Setup does.
enum ConnectLink {
    /// The source id in a connect link, or nil if the link is something else or the id is not one the server would send.
    static func sourceID(in url: URL) -> String? {
        guard url.scheme?.lowercased() == "june", url.host()?.lowercased() == "connect" else { return nil }
        let parts = url.pathComponents.filter { $0 != "/" }
        guard parts.count == 1, isValid(parts[0]) else { return nil }
        return parts[0]
    }

    /// Letters, digits, `_` and `-`, up to 64: the id goes into a request path.
    static func isValid(_ id: String) -> Bool {
        !id.isEmpty && id.utf8.count <= 64
            && id.unicodeScalars.allSatisfy { $0.isASCII && ($0.properties.isAlphabetic || ("0"..."9").contains($0) || $0 == "_" || $0 == "-") }
    }
}

/// A connect that a link started and that did not end with the service connected.
struct ConnectFailure: Identifiable, Equatable {
    var id: String
    var name: String?
    /// What the server said, when it said something.
    var reason: String?

    var message: String {
        if let reason, !reason.isEmpty { return reason }
        if let name { return "\(name) is not connected." }
        return "That service is not available."
    }
}
