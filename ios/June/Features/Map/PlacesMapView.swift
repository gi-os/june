import SwiftUI
import MapKit

/// Apple's map with one pin per place. Pins that are close merge into one with a count; tapping it zooms in.
/// It never asks for the phone's location: it only shows the places June already has.
struct PlacesMapView: UIViewRepresentable {
    var places: [MapPlace]
    /// Bumped to fit every place in view again.
    var fitToken: Int
    @Binding var selectedID: String?

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    func makeUIView(context: Context) -> FitMapView {
        let map = FitMapView()
        map.delegate = context.coordinator
        map.showsUserLocation = false
        map.showsCompass = true
        map.pointOfInterestFilter = .excludingAll
        map.preferredConfiguration = MKStandardMapConfiguration(emphasisStyle: .muted)
        map.register(MKMarkerAnnotationView.self, forAnnotationViewWithReuseIdentifier: Coordinator.pinID)
        map.accessibilityLabel = "Map of places"
        return map
    }

    func updateUIView(_ map: FitMapView, context: Context) {
        let coordinator = context.coordinator
        coordinator.parent = self
        coordinator.sync(places, in: map)
        if coordinator.fitToken != fitToken {
            coordinator.fitToken = fitToken
            map.fit(PlacesRegion.fit(places), animated: true)
        }
        let current = (map.selectedAnnotations.first as? PlaceAnnotation)?.place.id
        if current != selectedID {
            if let id = selectedID, let pin = coordinator.pins[id] {
                map.selectAnnotation(pin, animated: true)
            } else if let selected = map.selectedAnnotations.first {
                map.deselectAnnotation(selected, animated: true)
            }
        }
    }

    /// Sets its first region as soon as it has a size, so a map made before layout still opens on the places.
    final class FitMapView: MKMapView {
        private var pending: MKCoordinateRegion?

        func fit(_ region: MKCoordinateRegion?, animated: Bool) {
            guard let region else { return }
            if bounds.width > 0 && bounds.height > 0 { setRegion(region, animated: animated) } else { pending = region }
        }

        override func layoutSubviews() {
            super.layoutSubviews()
            if let region = pending, bounds.width > 0, bounds.height > 0 {
                pending = nil
                setRegion(region, animated: false)
            }
        }
    }

    final class PlaceAnnotation: NSObject, MKAnnotation {
        let place: MapPlace
        var coordinate: CLLocationCoordinate2D { place.coordinate }
        var title: String? { place.name }
        var subtitle: String? { PlacesText.detail(place) }
        init(_ place: MapPlace) { self.place = place }
    }

    @MainActor
    final class Coordinator: NSObject, MKMapViewDelegate {
        static let pinID = "place"
        var parent: PlacesMapView
        var pins: [String: PlaceAnnotation] = [:]
        var fitToken = 0
        private var fitted = false

        init(_ parent: PlacesMapView) { self.parent = parent }

        func sync(_ places: [MapPlace], in map: FitMapView) {
            let wanted = Dictionary(places.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
            // Drop pins that went away or changed (a moved place gets a new pin), add the new ones.
            for (id, pin) in pins where wanted[id] != pin.place {
                map.removeAnnotation(pin)
                pins[id] = nil
            }
            var added: [PlaceAnnotation] = []
            for place in places where pins[place.id] == nil {
                let pin = PlaceAnnotation(place)
                pins[place.id] = pin
                added.append(pin)
            }
            map.addAnnotations(added)
            if !fitted, !places.isEmpty {
                fitted = true
                map.fit(PlacesRegion.fit(places), animated: false)
            }
        }

        func mapView(_ map: MKMapView, viewFor annotation: any MKAnnotation) -> MKAnnotationView? {
            guard annotation is PlaceAnnotation else { return nil }   // clusters use the system's numbered pin
            let view = map.dequeueReusableAnnotationView(withIdentifier: Self.pinID, for: annotation) as? MKMarkerAnnotationView
            view?.annotation = annotation
            view?.clusteringIdentifier = "places"
            view?.canShowCallout = false
            view?.markerTintColor = UIColor(Color.clay)
            view?.glyphImage = UIImage(systemName: "mappin")
            view?.displayPriority = .required
            return view
        }

        func mapView(_ map: MKMapView, didSelect annotation: any MKAnnotation) {
            if let cluster = annotation as? MKClusterAnnotation {
                map.deselectAnnotation(cluster, animated: false)
                zoom(into: cluster, on: map)
            } else if let pin = annotation as? PlaceAnnotation {
                parent.selectedID = pin.place.id
            }
        }

        func mapView(_ map: MKMapView, didDeselect annotation: any MKAnnotation) {
            if let pin = annotation as? PlaceAnnotation, parent.selectedID == pin.place.id { parent.selectedID = nil }
        }

        /// Shows the cluster's places. Places at one point never part, so the first of them opens instead.
        private func zoom(into cluster: MKClusterAnnotation, on map: MKMapView) {
            let members = cluster.memberAnnotations.compactMap { $0 as? PlaceAnnotation }
            guard let first = members.first else { return }
            let same = members.allSatisfy { abs($0.coordinate.latitude - first.coordinate.latitude) < 1e-6
                && abs($0.coordinate.longitude - first.coordinate.longitude) < 1e-6 }
            if same { parent.selectedID = first.place.id; return }
            map.showAnnotations(members, animated: true)
        }
    }
}
