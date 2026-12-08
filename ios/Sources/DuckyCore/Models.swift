import Foundation

public enum DuckyError: LocalizedError {
    case invalidInvitation, expiredInvitation, invalidResponse, localCommandUnavailable, unavailable(Int), credentialStorage(Int32)
    /// An account retry got a different Mac nonce than the one this phone already revealed against.
    case macNonceChanged
    public var errorDescription: String? {
        switch self {
        case .invalidInvitation: return "This Ducky invitation is invalid. Create a new invitation on your Mac."
        case .expiredInvitation: return "This invitation has expired. Create a new invitation on your Mac."
        case .invalidResponse: return "The Mac returned an unsupported response. Your last view may be out of date."
        case .macNonceChanged: return "Your Mac’s request changed unexpectedly. Cancel, then ask your Mac again."
        case .localCommandUnavailable: return "Messages can’t start with !, / or #. Run commands on your Mac."
        case .unavailable(403): return "Access is unapproved, expired or revoked. Check Ducky devices on your Mac."
        case .unavailable(503): return "Ducky is unavailable on your Mac. Check whether it is enabled, then refresh."
        case .unavailable: return "The Mac is unavailable. Try refreshing."
        case .credentialStorage: return "Ducky could not save its device credential in Keychain."
        }
    }
}

public struct Invitation: Codable, Equatable {
    public let version: Int
    public let hostID: String
    public let invite: String
    public let expiresAt: Int
    public let url: URL
    public let certificateSHA256: String
    public let tlsName: String?
    public init(version: Int, hostID: String, invite: String, expiresAt: Int, url: URL,
                certificateSHA256: String, tlsName: String? = nil) {
        self.version = version; self.hostID = hostID; self.invite = invite
        self.expiresAt = expiresAt; self.url = url; self.certificateSHA256 = certificateSHA256
        self.tlsName = tlsName
    }
    enum CodingKeys: String, CodingKey {
        case version, invite, url
        case hostID = "host_id", expiresAt = "expires_at", certificateSHA256 = "certificate_sha256", tlsName = "tls_name"
    }
    public static func parse(_ text: String, now: Date = Date()) throws -> Invitation {
        guard text.utf8.count <= 4096,
              let link = URLComponents(string: text), link.scheme == "ducky", link.host == "pair",
              link.user == nil, link.password == nil, link.fragment == nil, link.path.isEmpty,
              link.queryItems?.count == 1, link.queryItems?.first?.name == "invite",
              let raw = link.queryItems?.first?.value else { throw DuckyError.invalidInvitation }
        let base64 = raw.replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
        guard let data = Data(base64Encoded: base64 + String(repeating: "=", count: (4 - base64.count % 4) % 4)),
              let value = try? JSONDecoder().decode(Invitation.self, from: data), value.version == 1,
              value.hostID.range(of: "^[a-f0-9]{32}$", options: .regularExpression) != nil,
              value.invite.range(of: "^[A-Za-z0-9_-]{43,128}$", options: .regularExpression) != nil,
              value.certificateSHA256.range(of: "^[a-f0-9]{64}$", options: .regularExpression) != nil,
              validEndpoint(value.url), LocalEndpoint.validTLSName(value.tlsName, for: value.url) else { throw DuckyError.invalidInvitation }
        guard Double(value.expiresAt) > now.timeIntervalSince1970 else { throw DuckyError.expiredInvitation }
        return value
    }
    public static func validEndpoint(_ url: URL) -> Bool {
        guard let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
              parts.scheme == "https", parts.user == nil, parts.password == nil,
              parts.query == nil, parts.fragment == nil, parts.path.isEmpty || parts.path == "/",
              let port = parts.port, (1024...65535).contains(port), let rawHost = parts.host else { return false }
        let host = rawHost.trimmingCharacters(in: CharacterSet(charactersIn: "[]"))
        return LocalEndpoint.privateLiteral(host) != nil || LocalEndpoint.isLocalName(host)
    }
}

public struct PairedHost: Codable, Equatable {
    public let url: URL
    public let hostID: String
    public let certificateSHA256: String
    public let token: String
    public let tlsName: String?
    /// Set when the Mac was found through a signed-in account rather than an invitation.
    public let macName: String?
    public let accountLogin: String?
    /// Account pairing: the nonce this phone committed to, and the Mac's answer to the commitment.
    public let phoneNonce: String?
    public let macNonce: String?
    public init(invitation: Invitation, token: String) {
        url = invitation.url; hostID = invitation.hostID
        certificateSHA256 = invitation.certificateSHA256; self.token = token; tlsName = invitation.tlsName
        macName = nil; accountLogin = nil; phoneNonce = nil; macNonce = nil
    }
    public init(mac: AccountMac, token: String, login: String, phoneNonce: String) {
        url = mac.url; hostID = mac.hostID; certificateSHA256 = mac.certificateSHA256
        self.token = token; tlsName = mac.tlsName; macName = mac.name; accountLogin = login
        self.phoneNonce = phoneNonce; macNonce = nil
    }
    private init(_ host: PairedHost, macNonce: String) {
        url = host.url; hostID = host.hostID; certificateSHA256 = host.certificateSHA256; token = host.token
        tlsName = host.tlsName; macName = host.macName; accountLogin = host.accountLogin
        phoneNonce = host.phoneNonce; self.macNonce = macNonce
    }
    public func with(macNonce: String) -> PairedHost { PairedHost(self, macNonce: macNonce) }
    /// The four digits the owner compares with the Mac's approval window, once both nonces are known.
    public var matchingCode: String? {
        guard let phoneNonce, let macNonce else { return nil }
        return AccountPairing.matchingCode(token: token, certificateSHA256: certificateSHA256, phoneNonce: phoneNonce, macNonce: macNonce)
    }
}
public struct PairStatus: Decodable {
    public let id: String
    public let status: String
    public let hostID: String
    public let capabilities: [String]?
    public let apiVersion: Int?
    public let rePair: Bool?
    public let authorizationRevision: Int?
    /// Account claims: the Mac's nonce, answering the phone's commitment.
    public let macNonce: String?
    enum CodingKeys: String, CodingKey { case id, status, capabilities; case hostID = "host_id", apiVersion = "api_version", rePair = "re_pair", authorizationRevision = "authorization_revision", macNonce = "mac_nonce" }
}
public struct AgentStatus: Decodable, Identifiable, Equatable {
    public let id: String
    public let name: String
    public let folder: String
    public let runtime: String
    public let state: String
    public let observedAt: Int64
    public let approvalVisibility: String
    public let canSend: Bool?
    public let canRead: Bool?
    public let sendContext: String?
    public let sendReason: String?
    enum CodingKeys: String, CodingKey {
        case id, name, folder, runtime, state
        case observedAt = "observed_at", approvalVisibility = "approval_visibility"
        case canSend = "can_send", canRead = "can_read", sendContext = "send_context", sendReason = "send_reason"
    }
}
public struct Notice: Decodable, Identifiable, Equatable {
    public let id: String
    public let sessionID: String
    public let kind: String
    public let at: Int64
    enum CodingKeys: String, CodingKey { case id, kind, at; case sessionID = "session_id" }
    public var genericText: String {
        kind == "attention" ? "An agent may need your attention. Open Ducky to check its status." : "An agent's turn finished. Open Ducky to check its status."
    }
}
public struct HostSnapshot: Decodable {
    public let version: Int
    public let hostID: String
    public let generatedAt: Int64
    public let readOnly: Bool
    public let sessions: [AgentStatus]
    public let folders: [String]
    public let truncated: Bool
    public let cursor: String?
    public let reset: Bool
    public let notices: [Notice]
    public let notificationDelivery: String
    public let features: [String]?
    public let capabilities: [String]?
    public let analysis: AnalysisAccess?
    public let authorizationRevision: Int?
    public var supportsAnalysis: Bool { version == 2 && features?.contains("analysis_jobs") == true }
    public func allowsAnalysis(_ scope: AnalysisScope) -> Bool {
        supportsAnalysis && capabilities?.contains(scope.capability) == true &&
            (scope == .oracle ? analysis?.oracleQuestions == true : analysis?.folderQuestions == true)
    }
    /// The Mac supports questions but this iPhone was paired without the permission; re-pairing can add it.
    public func analysisNotGranted(_ scope: AnalysisScope) -> Bool {
        supportsAnalysis && capabilities?.contains(scope.capability) != true
    }
    public var supportsConversations: Bool { version == 2 && features?.contains("conversations") == true }
    public func allows(_ capability: String) -> Bool { supportsConversations && capabilities?.contains(capability) == true }
    enum CodingKeys: String, CodingKey {
        case version, sessions, folders, truncated, cursor, reset, notices, features, capabilities, analysis
        case hostID = "host_id", generatedAt = "generated_at", readOnly = "read_only", notificationDelivery = "notification_delivery", authorizationRevision = "authorization_revision"
    }
    public func validate(hostID expected: String) throws {
        guard [1, 2].contains(version), hostID == expected, readOnly,
              authorizationRevision.map({ $0 >= 0 }) ?? true,
              sessions.count <= 1000, folders.count <= 1000, notices.count <= 500,
              Set(sessions.map(\.id)).count == sessions.count,
              notices.allSatisfy({ ["attention", "turn_finished"].contains($0.kind) }) else { throw DuckyError.invalidResponse }
    }
}
/// The Mac's answer to a wait for changes: whether anything follows the phone's cursor.
public struct EventsResult: Decodable {
    public let version: Int
    public let hostID: String
    public let changed: Bool
    public let cursor: String
    enum CodingKeys: String, CodingKey { case version, changed, cursor; case hostID = "host_id" }
    public func validate(hostID expected: String) throws {
        guard version == 1, hostID == expected, !cursor.isEmpty, cursor.count <= 64 else { throw DuckyError.invalidResponse }
    }
}
public struct NoticeTracker {
    private var seen: [String] = []
    public init() {}
    public mutating func newNotices(in snapshot: HostSnapshot) -> [Notice] {
        let known = Set(seen)
        let fresh = snapshot.reset ? [] : snapshot.notices.filter { !known.contains($0.id) }
        seen = Array((seen + snapshot.notices.map(\.id)).suffix(1000))
        return fresh
    }
}
