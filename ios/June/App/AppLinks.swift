import Foundation

/// Web pages the app points to. They live in the repo's docs folder.
enum AppLinks {
    static let setupGuide = URL(string: "https://github.com/gi-os/june/blob/main/docs/setup.md")!
    static let privacyPolicy = URL(string: "https://github.com/gi-os/june/blob/main/docs/privacy.md")!
    /// The line that installs June on the computer at home (`docs/setup.md`, "Install"). A test keeps it the same as the guide's.
    static let installCommand = "curl -fsSL https://raw.githubusercontent.com/gi-os/june/main/server/deploy/install.sh | sh"
    static let support = URL(string: "https://github.com/gi-os/june/blob/main/docs/support.md")!
}
