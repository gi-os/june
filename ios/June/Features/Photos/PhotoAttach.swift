import SwiftUI
import PhotosUI
import UIKit

/// Turns pictures into upload-ready JPEG data.
enum ImagePrep {
    static let maxSide: CGFloat = 2048
    static let quality: CGFloat = 0.8

    /// JPEG with the longest side at most `maxSide` px, quality about 0.8.
    static func jpeg(from image: UIImage, maxSide: CGFloat = ImagePrep.maxSide) -> Data? {
        let size = image.size
        let longest = max(size.width, size.height)
        guard longest > 0 else { return nil }
        let scale = min(1, maxSide / longest)
        let target = CGSize(width: (size.width * scale).rounded(), height: (size.height * scale).rounded())
        let format = UIGraphicsImageRendererFormat.default()
        format.scale = 1
        format.opaque = true
        let rendered = UIGraphicsImageRenderer(size: target, format: format).image { _ in
            image.draw(in: CGRect(origin: .zero, size: target))
        }
        return rendered.jpegData(compressionQuality: quality)
    }

    /// Same, from raw bytes (any format UIKit reads, HEIC included). Runs off the main thread.
    static func jpeg(from data: Data) async -> Data? {
        await Task.detached(priority: .userInitiated) {
            UIImage(data: data).flatMap { jpeg(from: $0) }
        }.value
    }
}

/// A photo picked for a message and not sent yet.
struct PendingPhoto: Identifiable {
    let id = UUID()
    let data: Data
    let preview: UIImage?
    init(data: Data) {
        self.data = data
        self.preview = UIImage(data: data)
    }
}

/// Wraps `UIImagePickerController` for the camera.
struct CameraPicker: UIViewControllerRepresentable {
    var onPick: (UIImage) -> Void
    @Environment(\.dismiss) private var dismiss

    static var isAvailable: Bool { UIImagePickerController.isSourceTypeAvailable(.camera) }

    func makeUIViewController(context: Context) -> UIImagePickerController {
        let picker = UIImagePickerController()
        picker.sourceType = .camera
        picker.delegate = context.coordinator
        return picker
    }

    func updateUIViewController(_ controller: UIImagePickerController, context: Context) {}

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    final class Coordinator: NSObject, UIImagePickerControllerDelegate, UINavigationControllerDelegate {
        let parent: CameraPicker
        init(_ parent: CameraPicker) { self.parent = parent }

        func imagePickerController(_ picker: UIImagePickerController,
                                   didFinishPickingMediaWithInfo info: [UIImagePickerController.InfoKey: Any]) {
            if let image = info[.originalImage] as? UIImage { parent.onPick(image) }
            parent.dismiss()
        }

        func imagePickerControllerDidCancel(_ picker: UIImagePickerController) {
            parent.dismiss()
        }
    }
}

/// Drives the camera and the library picker. Set `takePhoto()` or `choosePhotos()` from a button.
struct PhotoSources {
    var showCamera = false
    var showLibrary = false

    /// Opens the camera, or the library when there's no camera (the simulator).
    mutating func takePhoto() {
        if CameraPicker.isAvailable { showCamera = true } else { showLibrary = true }
    }

    mutating func choosePhotos() { showLibrary = true }
}

private struct PhotoSourcesModifier: ViewModifier {
    @Binding var sources: PhotoSources
    let maxCount: Int
    let onPick: ([Data]) -> Void
    @State private var selection: [PhotosPickerItem] = []

    func body(content: Content) -> some View {
        content
            .photosPicker(isPresented: $sources.showLibrary, selection: $selection,
                          maxSelectionCount: maxCount, matching: .images)
            .fullScreenCover(isPresented: $sources.showCamera) {
                CameraPicker { image in
                    if let data = ImagePrep.jpeg(from: image) { onPick([data]) }
                }
                .ignoresSafeArea()
            }
            .onChange(of: selection) { _, items in
                guard !items.isEmpty else { return }
                selection = []
                Task {
                    var out: [Data] = []
                    for item in items {
                        if let raw = try? await item.loadTransferable(type: Data.self),
                           let jpeg = await ImagePrep.jpeg(from: raw) {
                            out.append(jpeg)
                        }
                    }
                    if !out.isEmpty { onPick(out) }
                }
            }
    }
}

extension View {
    /// Attaches the camera and library pickers. Picked images arrive as JPEG data (longest side 2048 px).
    func photoSources(_ sources: Binding<PhotoSources>, maxCount: Int = 4,
                      onPick: @escaping ([Data]) -> Void) -> some View {
        modifier(PhotoSourcesModifier(sources: sources, maxCount: maxCount, onPick: onPick))
    }
}
