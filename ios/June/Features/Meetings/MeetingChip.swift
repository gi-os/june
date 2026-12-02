import SwiftUI

extension Meeting {
    /// "Recording…" / "Notes ready" / "Prep ready", or nil when there is nothing yet.
    var statusLabel: String? {
        if recording == .processing { return "Processing" }
        if notes != nil { return "Notes ready" }
        if prep != nil { return "Prep ready" }
        return nil
    }

    var chipLabels: [String] {
        [service?.name, space == "work" ? "Work" : nil, statusLabel].compactMap { $0 }
    }

    var timeText: String {
        startsAt.formatted(.dateTime.hour().minute())
    }
}

struct MeetingChip: View {
    let text: String
    var body: some View {
        Text(text).font(.caption.weight(.semibold))
            .foregroundStyle(Color.sageText)
            .padding(.horizontal, 8).frame(minHeight: 22)
            .background(Color(hex: 0xE9F0E4), in: Capsule())
    }
}
