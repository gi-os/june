import SwiftUI

struct SettingsView: View {
    @Environment(AppStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    @State private var code = ""

    var body: some View {
        @Bindable var store = store
        NavigationStack {
            Form {
                Section {
                    Toggle("Use sample data", isOn: $store.useSampleData)
                        .tint(.clay)
                } footer: {
                    Text("Shows made-up data so you can look around without a server.")
                }

                Section("Server") {
                    TextField("Server address", text: $store.serverURL, prompt: Text("http://server-address:8787"))
                        .keyboardType(.URL)
                        .textContentType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .onSubmit { store.serverAddressChanged() }
                }

                Section {
                    TextField("Pairing code", text: $code)
                        .keyboardType(.numberPad)
                        .textContentType(.oneTimeCode)
                    Button {
                        Task { await store.pair(code: code); if store.isPaired { code = "" } }
                    } label: {
                        HStack {
                            Text("Pair")
                            if store.isPairing { Spacer(); ProgressView() }
                        }
                    }
                    .disabled(code.isEmpty || store.serverURL.isEmpty || store.isPairing)
                    if store.isPaired {
                        Button("Forget this phone", role: .destructive) { store.forgetPairing() }
                    }
                } header: {
                    Text("Pairing")
                } footer: {
                    if let note = store.pairingNote {
                        Text(note)
                    } else {
                        Text(store.isPaired ? "This phone is paired." : "Enter the code your server shows.")
                    }
                }
            }
            .navigationTitle("Settings")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { if !store.useSampleData { store.serverAddressChanged() }; dismiss() }
                }
            }
        }
        .presentationDetents([.medium, .large])
    }
}
