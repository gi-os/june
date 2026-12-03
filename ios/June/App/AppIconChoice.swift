import SwiftUI
import UIKit

/// The app icons you can pick in Settings: the same icon with the pebble in each of June's pebble colors.
///
/// Clay is the app's own icon (`AppIcon.icon`). The others are alternate icons: `Scripts/alternate-icons.py` makes
/// their files and `project.yml` names them (`ASSETCATALOG_COMPILER_ALTERNATE_APPICON_NAMES`). `AppIconTests` fails
/// when this list and the built app disagree.
enum AppIconChoice: String, CaseIterable, Identifiable, Sendable {
    case clay, ochre, sage, mist, lilac

    var id: String { rawValue }

    /// The name iOS knows the icon by. `nil` is the app's own icon.
    var iconName: String? {
        switch self {
        case .clay: nil
        case .ochre: "AppIconOchre"
        case .sage: "AppIconSage"
        case .mist: "AppIconMist"
        case .lilac: "AppIconLilac"
        }
    }

    var label: String {
        switch self {
        case .clay: "Clay"
        case .ochre: "Ochre"
        case .sage: "Sage"
        case .mist: "Mist"
        case .lilac: "Lilac"
        }
    }

    var pebble: Pebble {
        switch self {
        case .clay: .clay
        case .ochre: .ochre
        case .sage: .sage
        case .mist: .mist
        case .lilac: .lilac
        }
    }

    /// The choice for the icon name iOS reports. A name this build doesn't know reads as clay.
    init(iconName: String?) {
        self = Self.allCases.first { $0.iconName == iconName } ?? .clay
    }
}

/// The part of `UIApplication` that changes the icon, so tests can stand in for it.
@MainActor
protocol AppIconSwitching {
    var supportsAlternateIcons: Bool { get }
    var alternateIconName: String? { get }
    func setAlternateIconName(_ alternateIconName: String?) async throws
}

extension UIApplication: AppIconSwitching {}

/// Which icon is on the home screen, and changing it.
///
/// iOS only changes the icon while the app is open, and shows its own message every time. So the icon is something
/// you pick, not something that follows what June is doing.
@MainActor
@Observable
final class AppIconModel {
    private(set) var current: AppIconChoice
    private(set) var isChanging = false
    /// iOS refused the last change.
    var failed = false

    private let app: any AppIconSwitching

    init(app: any AppIconSwitching = UIApplication.shared) {
        self.app = app
        current = AppIconChoice(iconName: app.alternateIconName)
    }

    var canChange: Bool { app.supportsAlternateIcons }

    func select(_ choice: AppIconChoice) async {
        guard choice != current, !isChanging else { return }
        isChanging = true
        defer { isChanging = false }
        do {
            try await app.setAlternateIconName(choice.iconName)
            current = choice
        } catch {
            failed = true
        }
    }
}

/// The "App icon" section of Settings: one preview for each pebble color.
struct AppIconSection: View {
    @State private var model = AppIconModel()

    var body: some View {
        if model.canChange {
            Section {
                LabeledContent("Pebble", value: model.current.label)
                HStack(spacing: 8) {
                    ForEach(AppIconChoice.allCases) { choice in
                        let selected = choice == model.current
                        Button {
                            Task { await model.select(choice) }
                        } label: {
                            AppIconPreview(pebble: choice.pebble, selected: selected)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel(choice.label)
                        .accessibilityAddTraits(selected ? .isSelected : [])
                        .accessibilityIdentifier("appIcon-\(choice.rawValue)")
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .disabled(model.isChanging)
                .alert("Could not change the icon", isPresented: $model.failed) {
                    Button("OK", role: .cancel) {}
                }
            } header: {
                Text("App icon")
            } footer: {
                Text("iOS shows a message each time the icon changes.")
            }
        }
    }
}

/// A small drawing of the app icon with one pebble color: the wash, the pebble and the ripples of `AppIcon.icon`,
/// in the same places. Drawn with the app's own pebble, so there are no extra images to keep in step. It shows the
/// light look only, like the rest of the app.
struct AppIconPreview: View {
    var pebble: Pebble
    var selected = false

    // The ripple layers of AppIcon.icon, as fractions of the icon's width.
    private static let ripples: [(x: Double, y: Double, width: Double, height: Double, opacity: Double)] = [
        (0.155, 0.795, 0.690, 0.010, 0.26), (0.206, 0.846, 0.577, 0.008, 0.14),
        (0.156, 0.892, 0.566, 0.007, 0.11), (0.207, 0.932, 0.455, 0.006, 0.08),
    ]
    private static let wash: [Gradient.Stop] = [
        .init(color: Color(hex: 0xF7EFE3), location: 0), .init(color: Color(hex: 0xF2E0CD), location: 0.4),
        .init(color: Color(hex: 0xB9C9D4), location: 1),
    ]

    var body: some View {
        Color.clear
            .aspectRatio(1, contentMode: .fit)
            .frame(maxWidth: 60)
            .overlay {
                GeometryReader { geo in
                    let s = geo.size.width
                    let shape = RoundedRectangle(cornerRadius: s * 0.225, style: .continuous)
                    ZStack(alignment: .topLeading) {
                        shape.fill(LinearGradient(stops: Self.wash, startPoint: .top, endPoint: .bottom))
                        ForEach(Self.ripples.indices, id: \.self) { index in
                            let ripple = Self.ripples[index]
                            Capsule()
                                .fill(Color(hex: 0x7F97A6).opacity(ripple.opacity))
                                .frame(width: s * ripple.width, height: max(0.5, s * ripple.height))
                                .offset(x: s * ripple.x, y: s * ripple.y)
                        }
                        // The pebble's own drop shadow is made for big pebbles and blurs a small one.
                        PebbleView(pebble: pebble, width: s * 0.56, height: s * 0.46, dropShadow: false)
                            .shadow(color: pebble.shadowTint.opacity(0.28), radius: s * 0.035, x: 0, y: s * 0.03)
                            .offset(x: s * 0.22, y: s * 0.27)
                    }
                    .clipShape(shape)
                    .overlay { shape.strokeBorder(Color.ink.opacity(0.12), lineWidth: 0.5) }
                }
            }
            .padding(4)
            .overlay {
                if selected {
                    RoundedRectangle(cornerRadius: 17, style: .continuous).strokeBorder(Color.clay, lineWidth: 2)
                }
            }
            .contentShape(Rectangle())
    }
}

#Preview {
    Form { AppIconSection() }
}
