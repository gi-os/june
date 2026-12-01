import Foundation
import EventKit
import Contacts
import Photos
import CoreLocation

/// Why a phone reader could not run.
enum PhoneReadError: LocalizedError {
    case denied(String)
    case unavailable(String)

    var errorDescription: String? {
        switch self {
        case .denied(let name): "\(name) access is off. Turn it on in Settings."
        case .unavailable(let text): text
        }
    }

    var isDenied: Bool { if case .denied = self { true } else { false } }
}

/// Reads the phone's own data for June. Each reader asks for permission, reads the last 90 days
/// first (or the whole address book), and returns items with stable ids so a resend updates them.
/// Only titles, dates, places and names leave the phone. No photo bytes, no message text.
enum PhoneReaders {
    static let recentDays = 90

    static func since(days: Int = recentDays) -> Date {
        Calendar.current.date(byAdding: .day, value: -days, to: .now) ?? .now.addingTimeInterval(-90 * 86_400)
    }

    /// Reads one source. `health` has no reader yet. Photos and visits get place names (see PlaceNames).
    static func read(_ source: IngestSource) async throws -> [IngestItem] {
        switch source {
        case .calendar: return try await CalendarReader.read()
        case .reminders: return try await RemindersReader.read()
        case .contacts: return try await ContactsReader.read()
        case .photos:
            await PlaceNames.shared.startRun()
            return await PlaceNames.shared.label(try await PhotosReader.read())
        case .location:
            await PlaceNames.shared.startRun()
            return await PlaceNames.shared.label(try await LocationReader.read())
        case .health: throw PhoneReadError.unavailable("Health is coming later.")
        }
    }

    /// How far back the history goes, and how much of it one sync reads.
    static let historyYears = 3
    static let historyStepDays = 90

    /// Sources with a history to read further back, a stretch at a time.
    static func hasHistory(_ source: IngestSource) -> Bool { source == .calendar || source == .photos }

    /// One stretch of older history: the items between `from` and `to`.
    static func readHistory(_ source: IngestSource, from: Date, to: Date) async throws -> [IngestItem] {
        switch source {
        case .calendar: return try await CalendarReader.read(from: from, to: to)
        case .photos: return await PlaceNames.shared.label(try await PhotosReader.read(from: from, to: to))
        default: return []
        }
    }

    /// True when June already has permission to read this source, so reading won't ask for it.
    /// Keeping up uses this: opening the app should never pop a permission prompt.
    static func hasAccess(_ source: IngestSource) -> Bool {
        switch source {
        case .calendar: EKEventStore.authorizationStatus(for: .event) == .fullAccess
        case .reminders: EKEventStore.authorizationStatus(for: .reminder) == .fullAccess
        case .contacts: [.authorized, .limited].contains(CNContactStore.authorizationStatus(for: .contacts))
        case .photos: [.authorized, .limited].contains(PHPhotoLibrary.authorizationStatus(for: .readWrite))
        case .location: [.authorizedWhenInUse, .authorizedAlways].contains(CLLocationManager().authorizationStatus)
        case .health: false
        }
    }

    /// Source ids the phone can read today.
    static func canRead(_ sourceID: String) -> Bool {
        guard let source = IngestSource(rawValue: sourceID) else { return false }
        return source != .health
    }
}

// MARK: Calendar

enum CalendarReader {
    /// The last 90 days and the next 60.
    static func read() async throws -> [IngestItem] {
        let end = Calendar.current.date(byAdding: .day, value: 60, to: .now) ?? .now
        return try await read(from: PhoneReaders.since(), to: end)
    }

    static func read(from start: Date, to end: Date) async throws -> [IngestItem] {
        let store = EKEventStore()
        let granted = (try? await store.requestFullAccessToEvents()) ?? false
        guard granted else { throw PhoneReadError.denied("Calendar") }
        let predicate = store.predicateForEvents(withStart: start, end: end, calendars: nil)
        return store.events(matching: predicate).map { event in
            var data: [String: JSONValue] = [
                "all_day": .bool(event.isAllDay),
                "ends": .string(event.endDate.formatted(.iso8601))
            ]
            if let calendar = event.calendar?.title { data["calendar"] = .string(calendar) }
            let people = (event.attendees ?? []).compactMap { $0.isCurrentUser ? nil : $0.name }
            return IngestItem(id: "event:\(event.calendarItemIdentifier):\(event.startDate.timeIntervalSince1970)",
                              kind: .event, at: event.startDate, title: event.title, text: event.notes,
                              place: event.location, people: people.isEmpty ? nil : people, imageId: nil, data: data)
        }
    }
}

// MARK: Reminders

enum RemindersReader {
    static func read() async throws -> [IngestItem] {
        let store = EKEventStore()
        let granted = (try? await store.requestFullAccessToReminders()) ?? false
        guard granted else { throw PhoneReadError.denied("Reminders") }
        let cutoff = PhoneReaders.since()
        let predicate = store.predicateForReminders(in: nil)
        return await withCheckedContinuation { (continuation: CheckedContinuation<[IngestItem], Never>) in
            store.fetchReminders(matching: predicate) { reminders in
                let items: [IngestItem] = (reminders ?? []).compactMap { reminder in
                    let due = reminder.dueDateComponents?.date
                    let at = due ?? reminder.lastModifiedDate ?? reminder.creationDate ?? .now
                    // Open reminders always count; finished ones only when recent.
                    if reminder.isCompleted && at < cutoff { return nil }
                    return IngestItem(id: "reminder:\(reminder.calendarItemIdentifier)", kind: .reminder, at: at,
                                      title: reminder.title, text: reminder.notes, place: nil, people: nil, imageId: nil,
                                      // `due` says `at` is a real due date (otherwise it's when the reminder was last changed).
                                      data: due == nil ? ["done": .bool(reminder.isCompleted)]
                                                       : ["done": .bool(reminder.isCompleted), "due": .bool(true)])
                }
                continuation.resume(returning: items)
            }
        }
    }
}

// MARK: Contacts

enum ContactsReader {
    /// Name, organization and birthday only.
    static func read() async throws -> [IngestItem] {
        let store = CNContactStore()
        let granted = (try? await store.requestAccess(for: .contacts)) ?? false
        guard granted else { throw PhoneReadError.denied("Contacts") }
        let keys: [CNKeyDescriptor] = [
            CNContactIdentifierKey as CNKeyDescriptor, CNContactGivenNameKey as CNKeyDescriptor,
            CNContactFamilyNameKey as CNKeyDescriptor, CNContactOrganizationNameKey as CNKeyDescriptor,
            CNContactBirthdayKey as CNKeyDescriptor
        ]
        let request = CNContactFetchRequest(keysToFetch: keys)
        var items: [IngestItem] = []
        let now = Date.now
        try store.enumerateContacts(with: request) { contact, _ in
            let name = [contact.givenName, contact.familyName].filter { !$0.isEmpty }.joined(separator: " ")
            let org = contact.organizationName
            guard !name.isEmpty || !org.isEmpty else { return }
            var data: [String: JSONValue] = [:]
            if !org.isEmpty { data["organization"] = .string(org) }
            if let b = contact.birthday, let month = b.month, let day = b.day {
                let text = String(format: "%02d-%02d", month, day)
                data["birthday"] = .string(b.year.map { String(format: "%04d-", $0) + text } ?? text)
            }
            items.append(IngestItem(id: "contact:\(contact.identifier)", kind: .contact, at: now,
                                    title: name.isEmpty ? org : name, text: nil, place: nil, people: nil,
                                    imageId: nil, data: data.isEmpty ? nil : data))
        }
        return items
    }
}

// MARK: Photos

enum PhotosReader {
    /// Date and place only, no image bytes. The last 90 days, newest first, capped so a first run stays quick.
    static func read(limit: Int = 5000) async throws -> [IngestItem] {
        try await read(from: PhoneReaders.since(), to: .now.addingTimeInterval(3600), limit: limit)
    }

    static func read(from start: Date, to end: Date, limit: Int = 5000) async throws -> [IngestItem] {
        let status = await PHPhotoLibrary.requestAuthorization(for: .readWrite)
        guard status == .authorized || status == .limited else { throw PhoneReadError.denied("Photos") }
        let options = PHFetchOptions()
        options.predicate = NSPredicate(format: "creationDate >= %@ AND creationDate < %@", start as NSDate, end as NSDate)
        options.sortDescriptors = [NSSortDescriptor(key: "creationDate", ascending: false)]
        options.fetchLimit = limit
        let assets = PHAsset.fetchAssets(with: .image, options: options)
        var items: [IngestItem] = []
        items.reserveCapacity(assets.count)
        assets.enumerateObjects { asset, _, _ in
            guard let date = asset.creationDate else { return }
            var data: [String: JSONValue] = [
                "width": .number(Double(asset.pixelWidth)), "height": .number(Double(asset.pixelHeight)),
                "favorite": .bool(asset.isFavorite)
            ]
            if let coordinate = asset.location?.coordinate {
                data["lat"] = .number((coordinate.latitude * 1000).rounded() / 1000)
                data["lon"] = .number((coordinate.longitude * 1000).rounded() / 1000)
            }
            items.append(IngestItem(id: "photo:\(asset.localIdentifier)", kind: .photo, at: date, title: nil,
                                    text: nil, place: nil, people: nil, imageId: nil, data: data))
        }
        return items
    }
}

// MARK: Location

enum LocationReader {
    /// One visit for right now. Ongoing places come later from background visits.
    static func read() async throws -> [IngestItem] {
        let session = CLServiceSession(authorization: .whenInUse)
        defer { session.invalidate() }
        let location: CLLocation? = try await withThrowingTaskGroup(of: CLLocation?.self) { group in
            group.addTask {
                for try await update in CLLocationUpdate.liveUpdates() {
                    if update.authorizationDenied || update.authorizationDeniedGlobally {
                        throw PhoneReadError.denied("Location")
                    }
                    if let location = update.location { return location }
                }
                return nil
            }
            group.addTask {
                try await Task.sleep(for: .seconds(20))
                return nil
            }
            defer { group.cancelAll() }
            return try await group.next() ?? nil
        }
        guard let location else { throw PhoneReadError.unavailable("Could not find your location. Try again.") }
        let c = location.coordinate
        let hour = Calendar.current.dateInterval(of: .hour, for: location.timestamp)?.start ?? location.timestamp
        return [IngestItem(id: "visit:\(Int(hour.timeIntervalSince1970))", kind: .visit, at: location.timestamp,
                           title: nil, text: nil, place: nil, people: nil, imageId: nil,
                           data: ["lat": .number((c.latitude * 1000).rounded() / 1000),
                                  "lon": .number((c.longitude * 1000).rounded() / 1000)])]
    }
}
