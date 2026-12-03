import SwiftUI

/// First launch: what June is, and the two ways forward. Shown once, over the sample data a fresh install starts with.
struct WelcomeView: View {
    @Environment(AppStore.self) private var store
    @Environment(\.openURL) private var openURL

    var body: some View {
        ZStack {
            PaintingBackground(name: "Sunrise", focus: UnitPoint(x: 0.44, y: 0.5))
            VStack(spacing: 0) {
                ScrollView {
                    PaperCard(radius: 24) {
                        VStack(alignment: .leading, spacing: 14) {
                            PebbleView(pebble: .clay, width: 40, dropShadow: false)
                                .frame(width: 56, height: 44, alignment: .leading)
                                .accessibilityHidden(true)
                            Text("Welcome to June")
                                .serif(30, relativeTo: .largeTitle)
                                .foregroundStyle(Color.ink)
                                .accessibilityAddTraits(.isHeader)
                            Text("Your days, notes and chats in one place.")
                                .serif(18, italic: true, relativeTo: .title3)
                                .foregroundStyle(Color.ink3)
                            Text("June is a personal assistant that runs on a server you set up. The app talks only to that server.")
                                .font(.body)
                                .foregroundStyle(Color.ink2)
                            Text("For now you're looking at sample data, so you can try every screen without a server.")
                                .font(.body)
                                .foregroundStyle(Color.ink2)
                        }
                        .padding(20)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .padding(.horizontal, 16)
                    .padding(.top, 24)
                    .padding(.bottom, 12)
                }
                .scrollBounceBehavior(.basedOnSize)
                buttons
            }
        }
        .presentationDetents([.large])
    }

    private var buttons: some View {
        VStack(spacing: 8) {
            Button { store.showWelcome = false } label: {
                Text("Look around").frame(maxWidth: .infinity, minHeight: 44)
            }
            .buttonStyle(PillButtonStyle(fill: .clay, foreground: .white, height: 48))
            .accessibilityIdentifier("welcomeLookAround")
            Button {
                store.showWelcome = false
                store.showFirstRun = true
            } label: {
                Text("Set up June at home").frame(maxWidth: .infinity, minHeight: 44)
            }
            .buttonStyle(PillButtonStyle(fill: .card, foreground: .ink, height: 48))
            .accessibilityIdentifier("welcomeSetUp")
            Button {
                store.showWelcome = false
                store.showSettings = true
            } label: {
                Text("Connect your June").frame(maxWidth: .infinity, minHeight: 44)
            }
            .buttonStyle(PillButtonStyle(fill: .card, foreground: .ink, height: 48))
            .accessibilityIdentifier("welcomeConnect")
            Button { openURL(AppLinks.setupGuide) } label: {
                Text("Read the setup guide").frame(minHeight: 44).padding(.horizontal, 24)
            }
            .buttonStyle(.plain)
            .font(.subheadline.weight(.medium))
            .foregroundStyle(.white)
            .shadow(color: .black.opacity(0.35), radius: 3, y: 1)
            .accessibilityIdentifier("welcomeGuide")
        }
        .padding(.horizontal, 16)
        .padding(.bottom, 12)
    }
}
