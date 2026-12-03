import CryptoKit
import Foundation

/// The exact bytes of a signed approval (contract 0.10, Signed approvals): the canonical JSON form, the content digest
/// and the encodings of keys and signatures. Nothing here touches keys or screens, so tests can check it byte for byte.
enum ApprovalBytes {
    enum Failure: Error, Equatable {
        /// The intent has a field or a value this app can't sign.
        case unsignable([String])
        /// A key that isn't lowercase ASCII.
        case badKey(String)
        /// A string with a control character (U+0000 to U+001F). The server never sends one.
        case controlCharacter(String)
        case negativeNumber(String)
    }

    /// What the phone signs to approve: the intent's fields, `"decision": "approve"`, the grant (always there), and
    /// `grant_until` and `grant_cap` when set. Throws for an intent with problems; never signs a field it doesn't know.
    static func signedBytes(intent: Intent, grant: ApprovalGrant = .once, grantUntil: String? = nil,
                            grantCap: String? = nil) throws -> Data {
        guard intent.canSign else { throw Failure.unsignable(intent.problems) }
        var fields = intent.fields
        fields["decision"] = .string("approve")
        fields["grant"] = .string(grant.rawValue)
        if let grantUntil { fields["grant_until"] = .string(grantUntil) }
        if let grantCap { fields["grant_cap"] = .string(grantCap) }
        return try canonical(fields)
    }

    /// One flat JSON object in the contract's canonical form (RFC 8785 for this shape): keys sorted by their bytes,
    /// no whitespace, strings as raw UTF-8 with only `"` and `\` escaped, whole numbers in plain decimal.
    /// Written by hand, since `JSONEncoder` escapes `/` and doesn't promise an order.
    static func canonical(_ fields: [String: Intent.Value]) throws -> Data {
        for key in fields.keys {
            guard !key.isEmpty, key.utf8.allSatisfy({ $0 >= 0x20 && $0 < 0x7F && !(0x41...0x5A).contains($0) }),
                  !key.contains("\""), !key.contains("\\") else { throw Failure.badKey(key) }
        }
        let keys = fields.keys.sorted { $0.utf8.lexicographicallyPrecedes($1.utf8) }
        var out = Data("{".utf8)
        for (i, key) in keys.enumerated() {
            if i > 0 { out.append(UInt8(ascii: ",")) }
            try appendString(key, to: &out, field: key)
            out.append(UInt8(ascii: ":"))
            switch fields[key]! {
            case .string(let s):
                try appendString(s, to: &out, field: key)
            case .number(let n):
                guard n >= 0 else { throw Failure.negativeNumber(key) }
                out.append(contentsOf: String(n).utf8)
            }
        }
        out.append(UInt8(ascii: "}"))
        return out
    }

    private static func appendString(_ text: String, to out: inout Data, field: String) throws {
        out.append(UInt8(ascii: "\""))
        // The UTF-8 view keeps the scalars exactly as they arrived: no normalization, no escapes beyond these two.
        for byte in text.utf8 {
            switch byte {
            case 0x00..<0x20: throw Failure.controlCharacter(field)
            case UInt8(ascii: "\""), UInt8(ascii: "\\"):
                out.append(UInt8(ascii: "\\"))
                out.append(byte)
            default:
                out.append(byte)
            }
        }
        out.append(UInt8(ascii: "\""))
    }

    // MARK: Digest

    /// SHA-256 of exactly these bytes, as 64 lowercase hex characters.
    static func digest(_ data: Data) -> String {
        SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }

    /// Whether the content the server sent is what the intent's digest covers.
    static func matches(_ content: Data, digest: String) -> Bool {
        isDigest(digest) && Self.digest(content) == digest
    }

    static func isDigest(_ text: String) -> Bool {
        text.utf8.count == 64 && text.utf8.allSatisfy { (0x30...0x39).contains($0) || (0x61...0x66).contains($0) }
    }

    // MARK: Encodings

    /// Base64url without padding (RFC 4648 section 5).
    static func base64url(_ data: Data) -> String {
        data.base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }

    /// Strict base64url without padding: nil for anything else.
    static func fromBase64url(_ text: String) -> Data? {
        guard text.utf8.allSatisfy({ byte in
            (0x41...0x5A).contains(byte) || (0x61...0x7A).contains(byte) || (0x30...0x39).contains(byte)
                || byte == UInt8(ascii: "-") || byte == UInt8(ascii: "_")
        }), text.count % 4 != 1 else { return nil }
        var base64 = text.replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
        base64 += String(repeating: "=", count: (4 - base64.count % 4) % 4)
        return Data(base64Encoded: base64)
    }

    /// A public key as the contract sends it: the 65-byte uncompressed point (`0x04 ‖ X ‖ Y`) in base64url, 87 characters.
    static func publicKeyText(_ x963: Data) -> String { base64url(x963) }

    /// A key's fingerprint, shown when a device is added: SHA-256 of its 65 bytes, in hex.
    static func fingerprint(_ x963: Data) -> String { digest(x963) }

    /// A signature as the contract sends it: the 64-byte `r ‖ s` (not DER) in base64url, 86 characters.
    static func signatureText(_ raw: Data) -> String { base64url(raw) }

    /// Checks a signature the way the server does. For tests and the sample server.
    static func verify(signature: String, publicKey: String, bytes: Data) -> Bool {
        guard signature.count == 86, publicKey.count == 87,
              let raw = fromBase64url(signature), raw.count == 64,
              let point = fromBase64url(publicKey), point.count == 65, point.first == 0x04,
              let key = try? P256.Signing.PublicKey(x963Representation: point),
              let sig = try? P256.Signing.ECDSASignature(rawRepresentation: raw) else { return false }
        return key.isValidSignature(sig, for: bytes)
    }
}
