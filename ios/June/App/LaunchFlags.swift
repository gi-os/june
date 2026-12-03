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

extension UserDefaults {
    /// A value the app saved itself. A Release build ignores launch arguments here (they would otherwise win over what is
    /// saved, as `-serverURL` or `-JuneWelcomed` do in the UI tests); a Debug build reads as usual.
    func savedObject(forKey key: String) -> Any? {
        #if DEBUG
        return object(forKey: key)
        #else
        if self === UserDefaults.standard, let id = Bundle.main.bundleIdentifier {
            return persistentDomain(forName: id)?[key]
        }
        return object(forKey: key)
        #endif
    }

    /// `savedObject` as a Bool, the way `bool(forKey:)` reads it (a string like "YES" counts).
    func savedBool(forKey key: String) -> Bool {
        #if DEBUG
        return bool(forKey: key)
        #else
        switch savedObject(forKey: key) {
        case let value as Bool: return value
        case let value as NSNumber: return value.boolValue
        case let value as String: return ["1", "true", "yes"].contains(value.lowercased())
        default: return false
        }
        #endif
    }
}
