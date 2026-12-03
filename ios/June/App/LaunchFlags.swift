import Foundation

/// Launch arguments for screenshots and UI tests (`-JuneWiki pg_x`, `-JuneMoney YES`, ...). They exist only in Debug
/// builds. In a Release build every flag reads as off, so a shipped app has no hidden switches.
enum LaunchFlags {
    static func bool(_ key: String, in defaults: UserDefaults = .standard) -> Bool {
        #if DEBUG
        defaults.bool(forKey: key)
        #else
        false
        #endif
    }

    static func string(_ key: String, in defaults: UserDefaults = .standard) -> String? {
        #if DEBUG
        defaults.string(forKey: key)
        #else
        nil
        #endif
    }

    /// True in builds where the flags work.
    static var enabled: Bool {
        #if DEBUG
        true
        #else
        false
        #endif
    }
}
