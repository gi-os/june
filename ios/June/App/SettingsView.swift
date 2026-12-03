import SwiftUI

struct SettingsView: View {
    @Environment(AppStore.self) private var store
    @Environment(PrivacyStore.self) private var privacy
    @Environment(JobsStore.self) private var jobs
    @Environment(PinnedStore.self) private var pinned
    @Environment(GateStore.self) private var gate
    @Environment(\.dismiss) private var dismiss
    @State private var code = ""
    @AppStorage("JuneCallTimings") private var showCallTimings = false

    var body: some View {
        @Bindable var store = store
        NavigationStack {
            Form {
                if let link = store.pairingLink {
                    Section {
                        LabeledContent("Server", value: link.serverName)
                        Button {
                            Task { await store.pair(with: link) }
                        } label: {
                            HStack {
                                Text("Pair")
                                if store.isPairing { Spacer(); ProgressView() }
                            }
                        }
                        .disabled(store.isPairing)
                        .accessibilityIdentifier("pairFromLink")
                        Button("Cancel", role: .cancel) {
                            store.pairingLink = nil
                            store.pairingNote = nil
                        }
                        .disabled(store.isPairing)
                    } header: {
                        Text("Pair with this server?")
                    } footer: {
                        Text(store.pairingNote ?? "June will use this server from now on.")
                    }
                } else if let message = store.pairingLinkMessage {
                    Section {
                        Text(message)
                        Button("OK") { store.pairingLinkMessage = nil }
                    } header: {
                        Text("Pairing link")
                    }
                }

                ConnectSection()

                if jobs.available != false {
                    Section {
                        NavigationLink("Jobs") { JobsView() }
                            .frame(minHeight: 44)
                            .accessibilityIdentifier("openJobs")
                    } footer: {
                        Text("What June does on her own, and when.")
                    }
                }

                if pinned.available != false {
                    Section {
                        // These texts are saved to the server in use, so the typed address has to be the one in use first.
                        if store.addressIsApplied {
                            NavigationLink("Profile and instructions") { PinnedView() }
                                .frame(minHeight: 44)
                                .accessibilityIdentifier("openPinned")
                        } else {
                            LabeledContent("Profile and instructions", value: "").foregroundStyle(Color.ink3).frame(minHeight: 44)
                        }
                    } footer: {
                        Text(store.addressIsApplied ? "Two short texts June always has in view." : "Press return on the address to use it, then open this.")
                    }
                }

                Section {
                    NavigationLink("Sources") { SourcesScreen() }
                        .frame(minHeight: 44)
                } footer: {
                    Text("Choose what June reads, on your phone, home server and Mac.")
                }

                if store.isPaired || store.useSampleData {
                    let rows = GateRows.settings(gateAvailable: gate.available, devicesAvailable: gate.devicesAvailable,
                                                 autonomyAvailable: gate.autonomyAvailable)
                    if rows == [.gate] {
                        Section {
                            if store.addressIsApplied {
                                NavigationLink {
                                    GateView()
                                } label: {
                                    LabeledContent("June's gate", value: gate.gate.map { $0.paused ? "Paused" : "" } ?? "")
                                }
                                .frame(minHeight: 44)
                                .accessibilityIdentifier("openGate")
                            } else {
                                LabeledContent("June's gate", value: "").foregroundStyle(Color.ink3).frame(minHeight: 44)
                            }
                        } footer: {
                            Text(store.addressIsApplied ? "Pause June, see your devices, and choose what she does on her own."
                                                        : "Press return on the address to use it, then open this.")
                        }
                    } else if !rows.isEmpty {
                        // A server with no gate: the devices and the autonomy settings are still here.
                        Section {
                            ForEach(rows, id: \.self) { row in
                                switch row {
                                case .devices:
                                    if store.addressIsApplied {
                                        NavigationLink("Devices") { DevicesView() }
                                            .frame(minHeight: 44)
                                            .accessibilityIdentifier("openDevices")
                                    } else {
                                        LabeledContent("Devices", value: "").foregroundStyle(Color.ink3).frame(minHeight: 44)
                                    }
                                case .autonomy:
                                    if store.addressIsApplied {
                                        NavigationLink("What June does on her own") { AutonomyView() }
                                            .frame(minHeight: 44)
                                            .accessibilityIdentifier("openAutonomy")
                                    } else {
                                        LabeledContent("What June does on her own", value: "").foregroundStyle(Color.ink3).frame(minHeight: 44)
                                    }
                                case .gate:
                                    EmptyView()
                                }
                            }
                        } footer: {
                            Text(store.addressIsApplied ? GateRows.footer(for: rows) : "Press return on the address to use it, then open this.")
                        }
                    }
                }

                Section {
                    Button("Reminders") { store.openReminders() }
                        .frame(minHeight: 44)
                        .accessibilityIdentifier("openReminders")
                } footer: {
                    Text("See your lists and check things off. June can add to them too.")
                }

                Section {
                    Button("June's browser") { store.openBrowser() }
                        .frame(minHeight: 44)
                        .accessibilityIdentifier("openBrowser")
                } footer: {
                    Text("Watch June's web browser and take it over.")
                }

                NotificationsSection()

                Section {
                    Picker("Cloud agents", selection: Binding(
                        get: { privacy.privacy?.cloud ?? .ask },
                        set: { value in Task { await privacy.setCloud(value) } })) {
                        Text("Never").tag(Privacy.Cloud.never)
                        Text("Ask first").tag(Privacy.Cloud.ask)
                        Text("Allowed").tag(Privacy.Cloud.allowed)
                    }
                    .pickerStyle(.segmented)
                    .disabled(privacy.privacy == nil)
                    ForEach(Privacy.categories, id: \.self) { category in
                        Toggle("Never send \(category.capitalized)", isOn: Binding(
                            get: { privacy.privacy?.neverSend.contains(category) ?? false },
                            set: { on in Task { await privacy.setNeverSend(category, on) } }))
                            .tint(.clay)
                            .disabled(privacy.privacy == nil)
                    }
                    ForEach(privacy.privacy?.remembered ?? []) { consent in
                        HStack(spacing: 12) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text("Always allow \(consent.agent == "claude" ? "Claude" : consent.agent.capitalized)")
                                    .font(.body)
                                if !consent.shares.isEmpty {
                                    Text(consent.shares.joined(separator: ", "))
                                        .font(.footnote).foregroundStyle(Color.ink2)
                                }
                            }
                            Spacer(minLength: 8)
                            Button("Remove", role: .destructive) { Task { await privacy.forget(consent) } }
                                .buttonStyle(.borderless)
                                .frame(minHeight: 44)
                        }
                    }
                } header: {
                    Text("Privacy")
                } footer: {
                    Text(store.runsInTheCloud
                         ? "June runs on Claude, in the cloud. What you turn off here never leaves home."
                         : "June answers with models on your machines at home. Cloud agents see only what you allow here.")
                }

                if let work = privacy.privacy?.spaces?.first(where: { $0.id == "work" }) {
                    Section {
                        WorkPrivacyControls(space: work)
                    } header: {
                        Text("\(work.label) privacy")
                    } footer: {
                        Text("These settings apply only to work meetings. Check your company’s rules before connecting a work account.")
                    }
                }

                Section {
                    Toggle("Use sample data", isOn: $store.useSampleData)
                        .tint(.clay)
                } footer: {
                    Text("Shows made-up data so you can look around without a server.")
                }

                Section {
                    Toggle("Show call timings", isOn: $showCallTimings)
                        .tint(.clay)
                } footer: {
                    Text("Shows how long each step of June’s answer takes during a call.")
                }

                Section {
                    TextField("Server address", text: $store.serverURL, prompt: Text("https://june.your-tailnet.ts.net"))
                        .keyboardType(.URL)
                        .textContentType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .onSubmit { store.applyServerAddress() }
                        // A pasted pairing link fills in the address and the code.
                        .onChange(of: store.serverURL) { old, text in
                            guard let link = PairingLink.pasted(replacing: old, with: text) else { return }
                            store.serverURL = link.server
                            code = link.code
                        }
                } header: {
                    Text("Server")
                } footer: {
                    if let problem = store.serverAddressProblem {
                        Label(problem.message, systemImage: "exclamationmark.triangle")
                            .foregroundStyle(Color.clayText)
                            .accessibilityIdentifier("serverAddressProblem")
                    } else {
                        Text("Use https or a Tailscale address. Each server needs its own pairing.")
                    }
                }

                Section {
                    TextField("Pairing code", text: $code)
                        .keyboardType(.numberPad)
                        .textContentType(.oneTimeCode)
                    Button {
                        Task { if await store.pair(code: code) { code = "" } }
                    } label: {
                        HStack {
                            Text("Pair")
                            if store.isPairing { Spacer(); ProgressView() }
                        }
                    }
                    .disabled(code.isEmpty || store.serverURL.isEmpty || store.serverAddressProblem != nil || store.isPairing)
                    if store.isPaired {
                        Button("Forget this phone", role: .destructive) { store.forgetPairing() }
                    }
                } header: {
                    Text("Pairing")
                } footer: {
                    if let note = store.pairingNote, store.pairingLink == nil {
                        Text(note)
                    } else {
                        Text(store.isPaired ? "This phone is paired." : "Enter the code your server shows.")
                    }
                }

                AppIconSection()

                AboutSection()
            }
            .navigationTitle("Settings")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                }
            }
        }
        .task { await privacy.load() }
        .task { await jobs.load() }
        .task { await pinned.load() }
        .task { await gate.load() }
        // Runs for Done and for a swipe down alike.
        .onDisappear {
            store.applyServerAddress()
            // A link you closed without pairing is dropped; open it again to pair.
            store.pairingLink = nil
            store.pairingLinkMessage = nil
        }
        .halfSheetDetents()
    }
}

struct WorkPrivacyControls: View {
    @Environment(PrivacyStore.self) private var privacy
    @State private var confirmingCloud = false
    let space: Privacy.Space

    private var cloudLabel: String {
        switch space.cloud {
        case .never: "Never"
        case .ask: "Ask first"
        case .allowed: "Allowed"
        }
    }

    var body: some View {
        LabeledContent("Work cloud agents") {
            Picker("Work cloud agents", selection: Binding(
                get: { space.cloud },
                set: { value in
                    if value == .allowed {
                        confirmingCloud = true
                    } else {
                        setCloud(value)
                    }
                })) {
                Text("Never").tag(Privacy.Cloud.never)
                Text("Ask first").tag(Privacy.Cloud.ask)
                Text("Allowed").tag(Privacy.Cloud.allowed)
            }
            .pickerStyle(.menu)
            .labelsHidden()
            .accessibilityValue(cloudLabel)
            .accessibilityIdentifier("workCloud")
        }
        .alert("Send work meetings to Claude?", isPresented: $confirmingCloud) {
            Button("Allow") { setCloud(.allowed) }
            Button("Cancel", role: .cancel) {}
        }
        Toggle("Keep my action items", isOn: Binding(
            get: { space.keepActionItems },
            set: { value in Task { await privacy.setSpace(.init(id: space.id, keepActionItems: value)) } }))
            .tint(.clay)
        if let error = privacy.errorMessage {
            Text(error).font(.footnote).foregroundStyle(Color.clayText)
        }
    }

    private func setCloud(_ cloud: Privacy.Cloud) {
        Task { await privacy.setSpace(.init(id: space.id, cloud: cloud)) }
    }
}
