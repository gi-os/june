import UIKit

/// What this device is called when it pairs, so the card that asks you to let it approve, and the Devices list, tell a Mac from
/// an iPad from an iPhone. It is what the device is, never the name its owner gave it.
enum DeviceName {
    /// A Mac build (Mac Catalyst) reports the iPad idiom unless it is built for the Mac idiom, so it is asked first.
    static func name(idiom: UIUserInterfaceIdiom, isMacCatalyst: Bool) -> String {
        if isMacCatalyst { return "Mac" }
        switch idiom {
        case .phone: return "iPhone"
        case .pad: return "iPad"
        case .mac: return "Mac"
        default: return "Device"
        }
    }

    /// The name for the device this app runs on.
    @MainActor static var current: String {
        name(idiom: UIDevice.current.userInterfaceIdiom, isMacCatalyst: ProcessInfo.processInfo.isMacCatalystApp)
    }
}
