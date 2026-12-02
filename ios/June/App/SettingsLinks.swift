import SwiftUI

/// "Connect your June": where someone with no server yet finds the setup guide. Settings shows it
/// while the phone is on sample data or isn't paired.
struct ConnectSection: View {
    @Environment(AppStore.self) private var store

    var body: some View {
        if store.useSampleData || !store.isPaired {
            Section {
                Link(destination: AppLinks.setupGuide) {
                    Label("Read the setup guide", systemImage: "book")
                }
                .frame(minHeight: 44)
                .accessibilityIdentifier("setupGuideLink")
            } header: {
                Text("Connect your June")
            } footer: {
                Text("June runs on a server you set up. Follow the guide, then enter its address and pairing code below.")
            }
        }
    }
}

/// Privacy policy, support and the version, at the bottom of Settings.
struct AboutSection: View {
    private var version: String {
        let info = Bundle.main.infoDictionary
        let short = info?["CFBundleShortVersionString"] as? String ?? ""
        let build = info?["CFBundleVersion"] as? String ?? ""
        return build.isEmpty ? short : "\(short) (\(build))"
    }

    var body: some View {
        Section {
            Link("Privacy policy", destination: AppLinks.privacyPolicy)
                .frame(minHeight: 44)
            Link("Support", destination: AppLinks.support)
                .frame(minHeight: 44)
            LabeledContent("Version", value: version)
        } header: {
            Text("About")
        }
    }
}
