import SwiftUI

/// How form values travel: always strings, as the contract says.
enum AppValue {
    /// A number as a decimal string with a `.` point, whatever the keyboard typed: "12,50" and "12.50" both
    /// give "12.50", and "1,234.50" gives "1234.50". Spaces (also the narrow ones some locales group with) go.
    static func decimal(_ text: String) -> String {
        var t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        for space in [" ", "\u{00A0}", "\u{202F}", "\u{2009}"] { t = t.replacingOccurrences(of: space, with: "") }
        let commas = t.filter { $0 == "," }.count
        guard commas > 0 else { return t }
        if let dot = t.lastIndex(of: "."), let comma = t.lastIndex(of: ",") {
            // Both: the one that comes last is the point, the other one groups thousands.
            return dot > comma ? t.replacingOccurrences(of: ",", with: "")
                               : t.replacingOccurrences(of: ".", with: "").replacingOccurrences(of: ",", with: ".")
        }
        // Only commas: one is the decimal point (what a decimal pad types in many regions), several group thousands.
        return commas == 1 ? t.replacingOccurrences(of: ",", with: ".") : t.replacingOccurrences(of: ",", with: "")
    }
}

/// A form block: the fields in one card, and a button that sends them. A required field that is empty, or
/// a value the server turns down (`422`), puts its message under that field.
struct AppFormView: View {
    let fields: [Field]
    let submit: Block.Submit
    let context: AppContext

    /// What the person changed. A field they haven't touched shows the app's own `value`.
    @State private var values: [String: String] = [:]
    @State private var errors: [String: String] = [:]
    @State private var formError: String?
    @State private var sending = false
    @FocusState private var focused: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            PaperCard(radius: 16) {
                VStack(spacing: 0) {
                    ForEach(Array(fields.enumerated()), id: \.element.id) { index, field in
                        if index > 0 { Rectangle().fill(Color.line).frame(height: 1).accessibilityHidden(true) }
                        row(field)
                    }
                }
            }
            if let formError {
                errorLine(formError)
            }
            Button {
                Task { await send() }
            } label: {
                Text(submit.label).frame(maxWidth: .infinity, minHeight: 44)
            }
            .buttonStyle(PillButtonStyle(fill: .ink, foreground: .cream, height: 48))
            .disabled(context.busy || context.locked || sending)
            .accessibilityIdentifier("form-submit-\(submit.actionId)")
        }
        .disabled(context.locked)
        .toolbar {
            // The number pad has no Return key.
            ToolbarItemGroup(placement: .keyboard) {
                Spacer()
                Button("Done") { focused = nil }
            }
        }
    }

    // MARK: Values

    private func value(of field: Field) -> String {
        if let typed = values[field.id] { return typed }
        switch field.kind {
        case .toggle: return field.value == "true" ? "true" : "false"
        case .date: return field.value.flatMap { DayKey.date($0) != nil ? $0 : nil } ?? DayKey.key(.now)
        case .choice: return field.value ?? ""
        default: return field.value ?? ""
        }
    }

    private func binding(_ field: Field) -> Binding<String> {
        Binding(get: { value(of: field) }, set: { values[field.id] = $0; errors[field.id] = nil })
    }

    /// The strings the server gets, one per field.
    private func payload() -> [String: String] {
        var out: [String: String] = [:]
        for field in fields {
            let text = value(of: field)
            out[field.id] = (field.kind == .money || field.kind == .number) ? AppValue.decimal(text) : text
        }
        return out
    }

    private func send() async {
        focused = nil
        formError = nil
        errors = [:]
        let missing = fields.filter { $0.isRequired && value(of: $0).trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
        if !missing.isEmpty {
            for field in missing { errors[field.id] = "Required" }
            AccessibilityNotification.Announcement("\(missing[0].label) is required").post()
            return
        }
        sending = true
        defer { sending = false }
        switch await context.run(submit.actionId, payload()) {
        case .done:
            // The next entry starts from the app's own values again.
            values = [:]
        case .invalid(let field, let message):
            if fields.contains(where: { $0.id == field }) { errors[field] = message } else { formError = message }
            AccessibilityNotification.Announcement(message).post()
        case .failed(let message):
            formError = message
        }
    }

    // MARK: Rows

    @ViewBuilder private func row(_ field: Field) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            switch field.kind {
            case .toggle:
                Toggle(field.label, isOn: Binding(get: { value(of: field) == "true" },
                                                  set: { values[field.id] = $0 ? "true" : "false" }))
                    .font(.subheadline).foregroundStyle(Color.ink)
                    .tint(Color.sageDeep)
                    .frame(minHeight: 44)
                    .accessibilityIdentifier("field-\(field.id)")
            case .date:
                HStack {
                    Text(field.label).font(.subheadline).foregroundStyle(Color.ink).accessibilityHidden(true)
                    Spacer(minLength: 8)
                    DatePicker(field.label, selection: dateBinding(field), displayedComponents: .date)
                        .labelsHidden()
                        .tint(Color.clayText)
                        .accessibilityLabel(field.label)
                        .accessibilityIdentifier("field-\(field.id)")
                }
                .frame(minHeight: 44)
            case .choice:
                HStack {
                    Text(field.label).font(.subheadline).foregroundStyle(Color.ink).accessibilityHidden(true)
                    Spacer(minLength: 8)
                    Picker(field.label, selection: binding(field)) {
                        if !(field.choices ?? []).contains(value(of: field)) { Text("Select").tag(value(of: field)) }
                        ForEach(field.choices ?? [], id: \.self) { Text($0).tag($0) }
                    }
                    .labelsHidden()
                    .pickerStyle(.menu)
                    .tint(Color.clayText)
                    .accessibilityLabel(field.label)
                    .accessibilityIdentifier("field-\(field.id)")
                }
                .frame(minHeight: 44)
            case .text, .number, .money:
                VStack(alignment: .leading, spacing: 2) {
                    Text(field.label).font(.caption).foregroundStyle(Color.ink2).accessibilityHidden(true)
                    TextField("", text: binding(field), prompt: Text(field.isRequired ? "Required" : "Optional").foregroundStyle(Color.ink3))
                        .font(.body).foregroundStyle(Color.ink)
                        .keyboardType(field.kind == .text ? .default : .decimalPad)
                        .textInputAutocapitalization(field.kind == .text ? .sentences : .never)
                        .autocorrectionDisabled(field.kind != .text)
                        .submitLabel(.done)
                        .focused($focused, equals: field.id)
                        .onSubmit { focused = nil }
                        .accessibilityLabel(field.label)
                        .accessibilityHint(field.isRequired ? "Required" : "")
                        .accessibilityIdentifier("field-\(field.id)")
                }
                .frame(minHeight: 44, alignment: .leading)
                .contentShape(Rectangle())
                .onTapGesture { focused = field.id }
            }
            if let message = errors[field.id] { errorLine(message) }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 6)
    }

    private func errorLine(_ message: String) -> some View {
        Label(message, systemImage: "exclamationmark.circle")
            .font(.caption).foregroundStyle(Color.clayText)
            .padding(.bottom, 4)
            .accessibilityIdentifier("field-error")
    }

    private func dateBinding(_ field: Field) -> Binding<Date> {
        Binding(get: { DayKey.date(value(of: field)) ?? .now },
                set: { values[field.id] = DayKey.key($0); errors[field.id] = nil })
    }
}
