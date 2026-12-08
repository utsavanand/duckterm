import CryptoKit
import Foundation
import UserNotifications

/// Opens what the Mac sealed for this iPhone (duckterm/mobile/sealed.py). The Mac's server has
/// no AES, so both sides use encrypt-then-MAC from HMAC-SHA256: HKDF keys, an HMAC keystream,
/// and a full HMAC tag over version, nonce and ciphertext. PushSealTests holds the shared vector.
public enum PushSeal {
    static let version: UInt8 = 1
    static let nonceBytes = 16, tagBytes = 32

    public static func newKey() -> Data { SymmetricKey(size: .bits256).withUnsafeBytes { Data($0) } }
    public static func encode(_ data: Data) -> String {
        data.base64EncodedString().replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "")
    }
    static func decode(_ text: String) -> Data? {
        var base64 = text.replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
        base64 += String(repeating: "=", count: (4 - base64.count % 4) % 4)
        return Data(base64Encoded: base64)
    }

    private static func derive(_ key: Data, _ label: String) -> SymmetricKey {
        HKDF<SHA256>.deriveKey(inputKeyMaterial: SymmetricKey(data: key), salt: Data(),
                               info: Data(label.utf8), outputByteCount: 32)
    }
    private static func keystream(_ key: Data, nonce: Data, count: Int) -> [UInt8] {
        let enc = derive(key, "ducky push enc v1")
        var stream: [UInt8] = []
        var counter: UInt32 = 0
        while stream.count < count {
            stream += HMAC<SHA256>.authenticationCode(for: nonce + withUnsafeBytes(of: counter.bigEndian) { Data($0) }, using: enc)
            counter += 1
        }
        return Array(stream.prefix(count))
    }

    static func seal(_ plaintext: Data, key: Data, nonce: Data) -> String {
        let stream = keystream(key, nonce: nonce, count: plaintext.count)
        let body = Data([version]) + nonce + Data(zip(plaintext, stream).map { $0 ^ $1 })
        let tag = HMAC<SHA256>.authenticationCode(for: body, using: derive(key, "ducky push mac v1"))
        return encode(body + Data(tag))
    }

    public static func unseal(_ sealed: String, key: Data) throws -> Data {
        guard let raw = decode(sealed), raw.count >= 1 + nonceBytes + tagBytes, raw.first == version else { throw DuckyError.invalidResponse }
        let body = raw.prefix(raw.count - tagBytes), tag = raw.suffix(tagBytes)
        // isValidAuthenticationCode compares in constant time.
        guard HMAC<SHA256>.isValidAuthenticationCode(tag, authenticating: body, using: derive(key, "ducky push mac v1")) else { throw DuckyError.invalidResponse }
        let nonce = body.dropFirst().prefix(nonceBytes), ciphertext = body.dropFirst(1 + nonceBytes)
        return Data(zip(ciphertext, keystream(key, nonce: Data(nonce), count: ciphertext.count)).map { $0 ^ $1 })
    }

    /// The Mac's per-agent tag for `day` (UTC, YYYY-MM-DD); it changes daily (sealed.py).
    static func thread(_ sessionKey: String, key: Data, day: String) -> String {
        let tag = HMAC<SHA256>.authenticationCode(for: Data(sessionKey.utf8), using: derive(key, "ducky push thread v1 " + day))
        return tag.prefix(8).map { String(format: "%02x", $0) }.joined()
    }
}

/// Which agent a push is about and why, as the Mac sealed it.
public struct PushContent: Codable, Equatable {
    public let kind: String
    public let session: String
    public let name: String
    public let reason: String
    public let reply: Bool
    /// The Mac's clock when it sealed the push, in seconds.
    public let at: Int64

    public static let replyCategory = "ducky.reply"
    public static let openCategory = "ducky.open"
    /// Older than this, a sealed push is treated as a replay: fixed words, no actions.
    public static let maxAge: TimeInterval = 600

    public static func open(_ sealed: String, key: Data) throws -> PushContent {
        try JSONDecoder().decode(PushContent.self, from: PushSeal.unseal(sealed, key: key))
    }

    /// The only source of which agent a push names, for the extension and for taps and
    /// replies alike. The relay controls everything else in the payload (its own alert,
    /// category and any plain "session"), so nothing but the sealed message is trusted,
    /// and only when it was sealed recently relative to `now` (when the push arrived).
    public static func trusted(_ userInfo: [AnyHashable: Any], key: Data?, now: Date) -> PushContent? {
        guard let push = sealed(userInfo, key: key) else { return nil }
        let age = now.timeIntervalSince1970 - TimeInterval(push.at)
        return (-60...maxAge).contains(age) ? push : nil
    }

    /// What the Mac sealed, however old: only its kind is used for an old push's fixed words.
    public static func sealed(_ userInfo: [AnyHashable: Any], key: Data?) -> PushContent? {
        guard let sealed = userInfo["sealed"] as? String, let key else { return nil }
        return try? open(sealed, key: key)
    }

    /// Replaces the relay's fixed words; Reply is offered only when the Mac said a typed answer can land.
    public func apply(to content: UNMutableNotificationContent) {
        content.title = name
        content.body = reason
        content.threadIdentifier = session
        content.categoryIdentifier = reply ? Self.replyCategory : Self.openCategory
    }

    /// For a push that isn't trusted: the fixed words (whatever alert the relay sent), no
    /// actions, and nothing the relay added that names an agent. `kind` comes from an old
    /// but genuine sealed message; without one the push reads as needing the owner.
    public static func distrust(_ content: UNMutableNotificationContent, kind: String? = nil) {
        content.title = "Ducky"
        content.body = kind == "finished" ? "An agent finished its turn" : "An agent needs you"
        content.categoryIdentifier = ""
        content.userInfo["session"] = nil
        content.userInfo["name"] = nil
    }
}

/// The push key, readable by the notification extension while the phone is locked
/// (after its first unlock) and never synced or restored to another device.
public struct PushKeyStore {
    public static let group = "C8CT7D82V3.com.rubberduckhq.ducky.shared"
    private let item = KeychainItem<Data>(account: "push-key", service: "com.rubberduckhq.ducky.push",
                                          group: PushKeyStore.group,
                                          accessible: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly)
    public init() {}
    public func load() -> Data? { (try? item.load()).flatMap { $0 } }
    /// This phone's key as the Mac takes it, made on first use.
    public func ensure() throws -> String {
        if let key = load() { return PushSeal.encode(key) }
        let key = PushSeal.newKey()
        try item.save(key)
        return PushSeal.encode(key)
    }
}
