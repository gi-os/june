import SwiftUI

/// What June may tell you about, and when to stay quiet. Pushed inside Settings, or wrapped in
/// `NotificationSettingsSheet` when `june://settings/notifications` opens it.
struct NotificationSettingsView: View {
    @Environment(AppStore.self) private var store
    @Environment(NotificationsStore.self) private var notifications

    private struct Kind: Identifiable {
        let id: String
        let title: String
        let caption: String
        let keyPath: WritableKeyPath<NotificationSettings.Kinds, Bool>
    }

    private let kinds: [Kind] = [
        Kind(id: "needsYou", title: "Needs You", caption: "Something is waiting for your OK", keyPath: \.needsYou),
        Kind(id: "reminders", title: "Reminders", caption: "The ones you asked for", keyPath: \.reminders),
        Kind(id: "done", title: "Finished", caption: "Something you started is done", keyPath: \.done),
        Kind(id: "suggestions", title: "Suggestions", caption: "Ideas from June", keyPath: \.suggestions),
        Kind(id: "recap", title: "Evening Recap", caption: "What June did today", keyPath: \.recap)
    ]

    var body: some View {
        Form {
            permissionSection
            if let settings = notifications.settings {
                Section {
                    Toggle("Notifications", isOn: Binding(get: { settings.on },
                                                          set: { on in Task { await notifications.setOn(on) } }))
                        .tint(.clay)
                        .frame(minHeight: 44)
                        .accessibilityIdentifier("notificationsOn")
                }
                if let isPrivate = settings.isPrivate {
                    Section {
                        Toggle(isOn: Binding(get: { isPrivate }, set: { on in Task { await notifications.setPrivate(on) } })) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text("Private notifications")
                                Text("Alerts only say June has something. The words come from your server.")
                                    .font(.footnote).foregroundStyle(Color.ink2)
                            }
                        }
                        .tint(.clay)
                        .frame(minHeight: 44)
                        .accessibilityIdentifier("privateNotifications")
                    } footer: {
                        if isPrivate, !store.canFetchPrivateNotifications {
                            Text("This phone can't fetch the words, so alerts show no text. It needs an https address (a Tailscale https address works), and a build signed for it.")
                                .accessibilityIdentifier("cannotFetchNote")
                        }
                    }
                    .disabled(!settings.on)
                }
                Section {
                    ForEach(kinds) { kind in
                        Toggle(isOn: Binding(get: { settings.kinds[keyPath: kind.keyPath] },
                                             set: { on in Task { await notifications.setKind(kind.keyPath, on) } })) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(kind.title)
                                Text(kind.caption).font(.footnote).foregroundStyle(Color.ink2)
                            }
                        }
                        .tint(.clay)
                        .frame(minHeight: 44)
                        .accessibilityLabel(kind.title)
                        .accessibilityHint(kind.caption)
                        .accessibilityIdentifier("kind-\(kind.id)")
                    }
                } header: {
                    Text("Tell me about").foregroundStyle(Color.ink2)
                }
                .disabled(!settings.on)
                quietSection(settings)
            } else if notifications.isLoading {
                Section { ProgressView().frame(maxWidth: .infinity) }
            } else if let message = notifications.errorMessage {
                Section {
                    Text(message).foregroundStyle(Color.ink2)
                    Button("Try again") { Task { await notifications.load() } }
                        .frame(minHeight: 44)
                }
            }
            if notifications.settings != nil, let message = notifications.errorMessage {
                Section { Text(message).font(.footnote).foregroundStyle(Color.clayText) }
            }
        }
        .scrollContentBackground(.hidden)
        .background(Color.paper.ignoresSafeArea())
        .navigationTitle("Notifications")
        .navigationBarTitleDisplayMode(.inline)
        .task(id: store.apiVersion) {
            await notifications.refresh()
            await notifications.load()
        }
    }

    @ViewBuilder private var permissionSection: some View {
        switch notifications.permission {
        case .notDetermined:
            Section {
                Button("Allow Notifications") { Task { await notifications.requestPermission() } }
                    .foregroundStyle(Color.clayText)
                    .frame(minHeight: 44)
                    .accessibilityIdentifier("allowNotifications")
            } footer: {
                Text("June can tell you when something needs you.").foregroundStyle(Color.ink2)
            }
        case .denied:
            Section {
                Button("Open iPhone Settings") { notifications.openSystemSettings() }
                    .foregroundStyle(Color.clayText)
                    .frame(minHeight: 44)
            } footer: {
                Text("Notifications are off for June on this iPhone.").foregroundStyle(Color.ink2)
            }
        case .allowed:
            EmptyView()
        }
    }

    @ViewBuilder private func quietSection(_ settings: NotificationSettings) -> some View {
        Section {
            Toggle("Quiet hours", isOn: Binding(get: { settings.quiet != nil },
                                                set: { on in Task { await notifications.setQuietHours(on) } }))
                .tint(.clay)
                .frame(minHeight: 44)
                .accessibilityIdentifier("quietHours")
            if let quiet = settings.quiet {
                // The words are our own text, so they follow Dynamic Type; the picker keeps "From" for VoiceOver.
                LabeledContent("From") {
                    DatePicker("From", selection: Binding(get: { QuietTime.date(quiet.from) },
                                                          set: { notifications.setQuiet(from: QuietTime.text($0)) }),
                               displayedComponents: .hourAndMinute)
                        .labelsHidden()
                        .accessibilityIdentifier("quietFrom")
                }
                .frame(minHeight: 44)
                LabeledContent("To") {
                    DatePicker("To", selection: Binding(get: { QuietTime.date(quiet.to) },
                                                        set: { notifications.setQuiet(to: QuietTime.text($0)) }),
                               displayedComponents: .hourAndMinute)
                        .labelsHidden()
                        .accessibilityIdentifier("quietTo")
                }
                .frame(minHeight: 44)
            }
        } footer: {
            Text("During quiet hours only reminders come through. Things that need you wait until they end.")
                .foregroundStyle(Color.ink2)
        }
        .disabled(!settings.on)
    }
}

/// The notification settings as a sheet of their own.
struct NotificationSettingsSheet: View {
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            NotificationSettingsView()
                .toolbar {
                    ToolbarItem(placement: .topBarTrailing) { Button("Done") { dismiss() }.frame(minHeight: 44) }
                }
        }
        .presentationDetents([.medium, .large])
        .presentationDragIndicator(.visible)
    }
}

/// The two rows Settings shows: the notification settings, and What June Did.
struct NotificationsSection: View {
    var body: some View {
        Section {
            NavigationLink("Notifications") { NotificationSettingsView() }
                .frame(minHeight: 44)
                .accessibilityIdentifier("openNotifications")
            NavigationLink("What June Did") { ActivityView() }
                .frame(minHeight: 44)
                .accessibilityIdentifier("openActivity")
        } footer: {
            Text("Choose what June tells you about, and see what she changed.")
        }
    }
}
