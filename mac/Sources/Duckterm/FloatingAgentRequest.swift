import Foundation

/// Only the trusted dashboard can invoke this parser; external links remain
/// ordinary browser navigation and never become agent windows.
struct FloatingAgentRequest {
    let operation: String
    let key: String
    let pinned: Bool
    static func validKey(_ key: String) -> Bool {
        if key == "." || key == ".." { return false }
        return key.range(of: #"^(?:[A-Za-z0-9._-]{1,128}|~remote~(?:[a-f0-9]{2}){1,200}~(?:[a-f0-9]{2}){1,128})$"#, options: .regularExpression) != nil
    }
    static func identity(_ ref: String) -> (host: String, key: String)? {
        guard validKey(ref) else { return nil }
        if !ref.hasPrefix("~remote~") { return ("local", ref) }
        let parts = ref.split(separator: "~")
        guard parts.count == 3 else { return nil }
        func decode(_ value: Substring) -> String? {
            let text = Array(value)
            let bytes = stride(from: 0, to: text.count, by: 2).compactMap { UInt8(String(text[$0...($0 + 1)]), radix: 16) }
            return String(bytes: bytes, encoding: .utf8)
        }
        guard let host = decode(parts[1]), let key = decode(parts[2]), validKey(key), !key.hasPrefix("~remote~") else { return nil }
        return (host, key)
    }
    init?(_ body: Any) {
        guard let data = body as? [String: Any],
              let op = data["operation"] as? String,
              ["release", "restore", "open", "focus", "dock", "forget", "pin"].contains(op),
              Set(data.keys).isSubset(of: ["operation", "key", "pinned"]),
              let key = data["key"] as? String,
              (["restore", "release"].contains(op) && key.isEmpty) || Self.validKey(key),
              (op == "pin" ? data["pinned"] is Bool : data["pinned"] == nil) else { return nil }
        self.operation = op
        self.key = key
        self.pinned = data["pinned"] as? Bool ?? false
    }
}
