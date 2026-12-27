import Foundation

/// A Desk owns a fixed set of terminal viewers while floating. A child can
/// edit its layout, but cannot add other sessions or control another window.
struct FloatingDeskRequest {
    let operation: String
    let id: String
    let members: [String]?
    let pinned: Bool
    let desk: [String: Any]?
    static func validID(_ id: String) -> Bool {
        id.range(of: #"^[A-Za-z0-9_-]{1,80}$"#, options: .regularExpression) != nil
    }
    init?(_ body: Any) {
        guard let data = body as? [String: Any], let op = data["operation"] as? String,
              ["open", "focus", "dock", "pin", "restore", "edit"].contains(op),
              let id = data["id"] as? String, op == "restore" ? id.isEmpty : Self.validID(id) else { return nil }
        let extra = op == "open" ? "members" : op == "pin" ? "pinned" : op == "edit" ? "desk" : ""
        guard Set(data.keys).isSubset(of: Set(["operation", "id", extra])) else { return nil }
        var members: [String]? = nil
        if op == "open" {
            guard let keys = data["members"] as? [String], keys.count <= 500,
                  Set(keys).count == keys.count, keys.allSatisfy(FloatingAgentRequest.validKey) else { return nil }
            members = keys
        }
        if op == "pin", !(data["pinned"] is Bool) { return nil }
        var desk: [String: Any]? = nil
        if op == "edit" {
            guard let value = data["desk"] as? [String: Any], value["id"] as? String == id,
                  let bytes = try? JSONSerialization.data(withJSONObject: value), bytes.count <= 1_000_000 else { return nil }
            desk = value
        }
        self.operation = op; self.id = id; self.members = members
        self.pinned = data["pinned"] as? Bool ?? false; self.desk = desk
    }
}
