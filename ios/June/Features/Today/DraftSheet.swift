import SwiftUI
import UIKit

/// A draft to edit and copy. There's no send endpoint yet.
struct DraftSheet: View {
    @Environment(\.dismiss) private var dismiss
    @State var text: String
    @State private var copied = false

    init(text: String) {
        _text = State(initialValue: text)
    }

    var body: some View {
        NavigationStack {
            VStack(alignment: .leading, spacing: 14) {
                TextEditor(text: $text)
                    .font(.body)
                    .scrollContentBackground(.hidden)
                    .padding(10)
                    .background(Color.card, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                    .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).stroke(Color.line, lineWidth: 1))
                    .accessibilityLabel("Draft")
                Button {
                    UIPasteboard.general.string = text
                    copied = true
                } label: {
                    Label(copied ? "Copied" : "Copy", systemImage: copied ? "checkmark" : "doc.on.doc")
                }
                .buttonStyle(PillButtonStyle(fill: .ink, foreground: .cream, height: 44))
                .onChange(of: text) { _, _ in copied = false }
            }
            .padding(20)
            .background(Color.paper.ignoresSafeArea())
            .navigationTitle("Draft")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("Done") { dismiss() }.frame(minHeight: 44)
                }
            }
        }
        .presentationDetents([.medium, .large])
        .presentationDragIndicator(.visible)
    }
}
