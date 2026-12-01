import SwiftUI
import UIKit

/// Loads an image through the store's API, since requests need the auth header (so no AsyncImage).
/// The store keeps an in-memory cache keyed by id and size.
struct JuneImage: View {
    @Environment(AppStore.self) private var store
    let ref: ImageRef
    var size: ImageSize = .thumb
    var contentMode: ContentMode = .fill
    var placeholder: Color = .chip
    @State private var image: UIImage?

    var body: some View {
        placeholder
            .overlay {
                if let image {
                    Image(uiImage: image).resizable().aspectRatio(contentMode: contentMode)
                        .transition(.opacity)
                }
            }
            .clipped()
            .animation(.easeOut(duration: 0.15), value: image != nil)
            .task(id: "\(ref.id)|\(size.rawValue)") { image = await store.image(for: ref, size: size) }
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(ref.alt ?? "Photo")
            .accessibilityAddTraits(.isImage)
    }
}

/// Full-screen viewer with a Done button.
struct ImageViewer: View {
    @Environment(\.dismiss) private var dismiss
    let ref: ImageRef

    var body: some View {
        ZStack(alignment: .topTrailing) {
            Color.black.ignoresSafeArea()
            JuneImage(ref: ref, size: .full, contentMode: .fit, placeholder: .black)
                .ignoresSafeArea(edges: .bottom)
            Button("Done") { dismiss() }
                .font(.body.weight(.semibold))
                .foregroundStyle(Color.cream)
                .padding(.horizontal, 16)
                .frame(minWidth: 44, minHeight: 44)
                .background(Color.white.opacity(0.18), in: Capsule())
                .padding(16)
        }
        .preferredColorScheme(.dark)
    }
}

extension View {
    /// Opens `ref` full screen while it's non-nil.
    func imageViewer(_ ref: Binding<ImageRef?>) -> some View {
        fullScreenCover(item: ref) { ImageViewer(ref: $0) }
    }
}
