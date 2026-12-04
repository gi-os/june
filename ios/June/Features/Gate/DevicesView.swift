import SwiftUI

/// Every phone, tablet or program that holds a token, with Unpair (contract 0.10, Devices).
struct DevicesView: View {
    @Environment(GateStore.self) private var gate
    @State private var asking: Device?

    var body: some View {
        SheetList {
            ForEach(gate.devices) { device in
                row(device)
            }
            if gate.devices.isEmpty, !gate.isLoading {
                Text("No devices.").foregroundStyle(Color.ink3)
            }
            if let message = gate.errorMessage {
                Text(message).foregroundStyle(Color.clayText)
            }
        }
        .navigationTitle("Devices")
        .navigationBarTitleDisplayMode(.inline)
        .task { await gate.loadDevices() }
        .refreshable { await gate.loadDevices() }
        .confirmationDialog(asking.map { "Unpair \(DeviceText.name($0))?" } ?? "", isPresented: Binding(
            get: { asking != nil }, set: { if !$0 { asking = nil } }), titleVisibility: .visible, presenting: asking) { device in
            Button("Unpair", role: .destructive) { Task { await gate.unpair(device) } }
            Button("Cancel", role: .cancel) {}
        } message: { _ in
            Text("Its access ends at once.")
        }
    }

    @ViewBuilder
    private func row(_ device: Device) -> some View {
        let content = VStack(alignment: .leading, spacing: 4) {
            HStack {
                Text(DeviceText.name(device)).font(.body.weight(.semibold))
                if device.thisDevice == true {
                    Text("This phone").font(.caption).foregroundStyle(Color.ink3)
                        .padding(.horizontal, 8).padding(.vertical, 2)
                        .background(Color.chip, in: Capsule())
                }
            }
            Text(DeviceText.kind(device)).font(.subheadline).foregroundStyle(Color.ink3)
            if let seen = DeviceText.seen(device) { Text(seen).font(.footnote).foregroundStyle(Color.ink3) }
            if let access = DeviceText.access(device) { Text(access).font(.footnote).foregroundStyle(Color.ink3) }
            if let warning = DeviceText.warning(device) { Text(warning).font(.footnote).foregroundStyle(Color.ochreText) }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .frame(minHeight: 44)

        if GateStore.canUnpair(device) {
            Button { asking = device } label: {
                HStack {
                    content
                    if gate.working.contains(device.id) { ProgressView() }
                }
            }
            .buttonStyle(.plain)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(DeviceText.spoken(device))
            .accessibilityHint("Opens Unpair")
            .accessibilityAddTraits(.isButton)
            .accessibilityIdentifier("device-\(device.id)")
        } else {
            content
                .accessibilityElement(children: .ignore)
                .accessibilityLabel(DeviceText.spoken(device))
                .accessibilityIdentifier("device-\(device.id)")
        }
    }
}

/// Words for one device, kept apart so they can be tested.
enum DeviceText {
    static func name(_ device: Device) -> String { (device.name ?? "").isEmpty ? "Device" : device.name! }

    static func kind(_ device: Device) -> String {
        switch device.scope {
        case "mcp":
            if device.via == "sign_in", let origin = device.returnsTo, let host = URL(string: origin)?.host() {
                return "Connected app, signed in from \(host)"
            }
            return "Connected app"
        case "read": return device.client == "web" ? "Web browser, view only" : "View only"
        default: return device.client == "web" ? "Web browser" : "Phone or tablet"
        }
    }

    static func seen(_ device: Device, now: Date = .now) -> String? {
        if device.thisDevice == true { return nil }
        if let last = device.lastSeenAt { return "Seen " + GateText.relative(last, now: now) }
        if let paired = device.pairedAt { return "Paired " + GateText.relative(paired, now: now) }
        return nil
    }

    /// What an outside app may read and write.
    static func access(_ device: Device) -> String? {
        guard device.scope == "mcp", let access = device.access else { return nil }
        var read: String
        switch access.read {
        case "none": read = "Reads nothing"
        case "some": read = "Reads " + (access.kinds ?? []).joined(separator: ", ") + " pages"
        default: read = "Reads all pages"
        }
        if access.read == "some", (access.kinds ?? []).isEmpty { read = "Reads some pages" }
        return read + (access.write == true ? ". Can add facts." : ".")
    }

    /// The word is this device's own: the app cannot know the other device's.
    static func warning(_ device: Device, biometry: Biometry = .current) -> String? {
        guard device.scope == nil || device.scope == "app" else { return nil }
        if device.canApprove == false { return "Waiting to be allowed on another device" }
        if device.signs == false || (device.signs == nil && device.canApprove == true && device.thisDevice != true) {
            return "Approves without \(biometry.name)"
        }
        return nil
    }

    /// One sentence for VoiceOver.
    static func spoken(_ device: Device, biometry: Biometry = .current) -> String {
        [name(device) + (device.thisDevice == true ? ", this phone" : ""), kind(device), seen(device), access(device),
         warning(device, biometry: biometry)]
            .compactMap { $0 }.joined(separator: ". ")
    }
}
