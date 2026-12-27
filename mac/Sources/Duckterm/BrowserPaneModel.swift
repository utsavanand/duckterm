import Foundation
import WebKit
import CryptoKit

/// User-facing web content never shares the dashboard's configuration or data store.
enum BrowserPanePolicy {
    static func webURL(_ raw: String) -> URL? {
        guard raw.utf8.count <= 8192, !raw.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) }),
              let value = URL(string: raw), ["http", "https"].contains(value.scheme?.lowercased() ?? ""),
              let host = value.host, !host.isEmpty, value.user == nil, value.password == nil else { return nil }
        return value
    }
    static func isDashboard(_ candidate: URL, dashboards: [URL]) -> Bool {
        let loopback: Set<String> = ["127.0.0.1", "localhost", "::1", "[::1]"]
        func port(_ u: URL) -> Int { u.port ?? (u.scheme == "https" ? 443 : 80) }
        return dashboards.contains { source in
            let a = candidate.host?.lowercased() ?? "", b = source.host?.lowercased() ?? ""
            return port(candidate) == port(source) && (a == b || (loopback.contains(a) && loopback.contains(b)))
        }
    }
    /// A website may return to the SPA, never navigate the authenticated view
    /// to an arbitrary API, login or download route supplied by that website.
    static func dashboardDestination(_ candidate: URL, dashboard: URL) -> URL? {
        guard isDashboard(candidate, dashboards: [dashboard]),
              var parts = URLComponents(url: dashboard, resolvingAgainstBaseURL: false) else { return nil }
        parts.path = "/"; parts.query = nil
        parts.fragment = candidate.path.isEmpty || candidate.path == "/" ? candidate.fragment : nil
        return parts.url
    }
    static func storeIdentifier(profile: String) -> UUID {
        let bytes = Array(SHA256.hash(data: Data(("duckterm.browser-pane.v1." + profile).utf8)).prefix(16))
        return UUID(uuid: (bytes[0], bytes[1], bytes[2], bytes[3], bytes[4], bytes[5], bytes[6], bytes[7], bytes[8], bytes[9], bytes[10], bytes[11], bytes[12], bytes[13], bytes[14], bytes[15]))
    }
}

struct BrowserPaneRequest {
    let operation: String
    let key: String
    let label: String
    let url: URL?
    let rect: CGRect?
    init?(_ body: Any) {
        guard let data = body as? [String: Any], Set(data.keys).isSubset(of: ["operation", "key", "label", "url", "rect"]),
              let operation = data["operation"] as? String,
              ["open", "select", "toggle", "clear", "disable", "embed", "unembed"].contains(operation),
              let key = data["key"] as? String, key.isEmpty || FloatingAgentRequest.validKey(key),
              let label = data["label"] as? String, label.utf8.count <= 256,
              !label.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) }) else { return nil }
        if operation == "open" {
            guard let raw = data["url"] as? String, let url = BrowserPanePolicy.webURL(raw) else { return nil }
            self.url = url
        } else {
            guard data["url"] == nil else { return nil }
            self.url = nil
        }
        if operation == "embed" {
            guard let r = data["rect"] as? [String: Double], Set(r.keys) == ["x", "y", "width", "height"],
                  r.values.allSatisfy({ $0.isFinite && $0 >= 0 && $0 <= 32768 }),
                  let x = r["x"], let y = r["y"], let w = r["width"], let h = r["height"] else { return nil }
            self.rect = CGRect(x: x, y: y, width: w, height: h)
        } else { guard data["rect"] == nil else { return nil }; self.rect = nil }
        self.operation = operation; self.key = key; self.label = label
    }
}

struct BrowserPaneTab: Codable, Equatable {
    var id = UUID().uuidString
    var url: String?
    var title = "New tab"
}
struct BrowserPaneState: Codable {
    var tabs: [BrowserPaneTab] = []
    var selected: String?
    var width: Double = 480
    var visible = false
    mutating func open(_ url: URL?) {
        if let url, let tab = tabs.first(where: { $0.url == url.absoluteString }) { selected = tab.id; visible = true; return }
        guard tabs.count < 32 else { return }
        let tab = BrowserPaneTab(url: url?.absoluteString, title: url?.host ?? "New tab")
        tabs.append(tab); selected = tab.id; visible = true
    }
    mutating func close(_ id: String) {
        tabs.removeAll { $0.id == id }
        if selected == id { selected = tabs.last?.id }
    }
}

@MainActor enum BrowserPaneStorage {
    private static var fallback: [String: WKWebsiteDataStore] = [:]
    static func store(profile: String) -> WKWebsiteDataStore {
        if #available(macOS 14.0, *) { return WKWebsiteDataStore(forIdentifier: BrowserPanePolicy.storeIdentifier(profile: profile)) }
        if let existing = fallback[profile] { return existing }
        let store = WKWebsiteDataStore.nonPersistent(); fallback[profile] = store; return store
    }
    static func configuration(profile: String) -> WKWebViewConfiguration {
        let config = WKWebViewConfiguration()
        config.preferences.javaScriptCanOpenWindowsAutomatically = false
        config.userContentController = WKUserContentController()
        config.websiteDataStore = store(profile: profile)
        // No scripts, handlers, custom protocol handlers or dashboard headers.
        return config
    }
}
