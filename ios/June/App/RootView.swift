import SwiftUI

struct RootView: View {
    @Environment(AppStore.self) private var store
    @Environment(SetupStore.self) private var setupStore

    /// Presents setup when the server wants it (or `-JuneSetup YES`) and the person hasn't closed it.
    private var setupBinding: Binding<Bool> {
        Binding(get: { (store.needsSetup || setupStore.forceShow) && !store.setupDismissed },
                set: { if !$0 { store.setupDismissed = true } })
    }

    var body: some View {
        ZStack(alignment: .bottom) {
            Group {
                switch store.tab {
                case .today: TodayView()
                case .days: DaysView()
                case .chat: ChatView()
                case .map: MapView()
                case .learned: LearnedView()
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .transition(.opacity)

            TabBar(selection: Bindable(store).tab)
                .padding(.bottom, 6)
        }
        .animation(.easeInOut(duration: 0.18), value: store.tab)
        .background(Color.paper.ignoresSafeArea())
        .sheet(isPresented: Bindable(store).showSettings) {
            SettingsView()
        }
        .sheet(isPresented: setupBinding) {
            SetupView()
        }
        .sheet(isPresented: Binding(get: { store.proposalRoute != nil },
                                    set: { if !$0 { store.proposalRoute = nil } })) {
            if let id = store.proposalRoute { ProposalSheet(proposalID: id) }
        }
        .sheet(isPresented: Binding(get: { store.pendingConsent != nil },
                                    set: { if !$0, store.pendingConsent != nil { store.answerConsent(allow: false, remember: false) } })) {
            if let consent = store.pendingConsent { ConsentSheet(consent: consent) }
        }
        .sheet(item: Bindable(store).wikiRoute) { route in
            WikiPageView(pageID: route.id)
        }
        .sheet(item: Bindable(store).draftRoute) { route in
            DraftSheet(draftID: route.id, fallbackText: route.text)
        }
        .alert("Tasks open in Desk on iPad and Mac.", isPresented: Bindable(store).showDeskNotice) {
            Button("OK", role: .cancel) {}
        }
        .task {
            #if DEBUG
            // `-JuneServer <address> -JunePairCode <code>`: switch to a test server and pair at launch.
            let d = UserDefaults.standard
            if let server = d.string(forKey: "JuneServer"), let code = d.string(forKey: "JunePairCode") {
                await store.debugPair(server: server, code: code)
            }
            #endif
            // `-JuneWiki <id>`: wait for the window before presenting, or the sheet opens collapsed.
            if let id = store.launchWikiID {
                try? await Task.sleep(for: .milliseconds(800))
                store.openPage(id)
            }
        }
        .preferredColorScheme(.light)
    }
}

/// Floating pill: the active tab shows icon and label, the others icon only.
struct TabBar: View {
    @Binding var selection: JuneTab

    var body: some View {
        HStack(spacing: 2) {
            ForEach(JuneTab.allCases) { tab in
                let active = tab == selection
                Button {
                    selection = tab
                } label: {
                    HStack(spacing: 6) {
                        Image(systemName: tab.symbol)
                            .font(.system(size: 17, weight: .regular))
                        if active {
                            Text(tab.title)
                                .font(.subheadline.weight(.semibold))
                                .lineLimit(1)
                        }
                    }
                    .foregroundStyle(active ? Color.ink : Color.ink2)
                    .padding(.horizontal, active ? 16 : 0)
                    .frame(minWidth: 48, minHeight: 44)
                    .background(active ? Color.chip : .clear, in: Capsule())
                    .contentShape(Capsule())
                }
                .buttonStyle(.plain)
                .accessibilityLabel(tab.title)
                .accessibilityAddTraits(active ? [.isSelected] : [])
            }
        }
        .padding(4)
        .background(Color.card, in: Capsule())
        .overlay(Capsule().stroke(Color.line, lineWidth: 1))
        .shadow(color: Color(hex: 0x0A0E16, opacity: 0.2), radius: 13, y: 10)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Sections")
    }
}
