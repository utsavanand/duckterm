import Foundation

/// What Home shows: the agents waiting on the owner, and pull requests merged lately.
public struct HomeDigest: Decodable, Equatable {
    public let version: Int
    public let hostID: String
    public let needs: [NeedsYou]
    public let merged: [MergedPullRequest]
    enum CodingKeys: String, CodingKey { case version, needs, merged; case hostID = "host_id" }
    public init(version: Int = 1, hostID: String, needs: [NeedsYou], merged: [MergedPullRequest]) {
        self.version = version; self.hostID = hostID; self.needs = needs; self.merged = merged
    }
    public func validate(hostID expected: String) throws {
        guard version == 1, hostID == expected else { throw DuckyError.invalidResponse }
    }
    /// The Mac sends a day of merges; Home lists the ones from the phone's today.
    public func mergedToday(now: Date = Date(), calendar: Calendar = .current) -> [MergedPullRequest] {
        merged.filter { calendar.isDate($0.date, inSameDayAs: now) }.sorted { $0.at > $1.at }
    }
}

public struct NeedsYou: Decodable, Identifiable, Equatable {
    public let id: String
    public let sessionID: String
    public let name: String
    public let folder: String
    /// "question", "choice" or "approval".
    public let kind: String
    /// Nil when this phone may see status but not conversations.
    public let text: String?
    public let createdAt: Int64
    enum CodingKeys: String, CodingKey {
        case id, name, folder, kind, text
        case sessionID = "session_id", createdAt = "created_at"
    }
    public init(id: String, sessionID: String, name: String, folder: String, kind: String, text: String?, createdAt: Int64) {
        self.id = id; self.sessionID = sessionID; self.name = name; self.folder = folder
        self.kind = kind; self.text = text; self.createdAt = createdAt
    }
    public var isApproval: Bool { kind == "approval" }
    public var kindLabel: String {
        switch kind {
        case "approval": return "Wants to run"
        case "choice": return "Asks you to choose"
        case "waiting": return "Needs you"
        default: return "Asked"
        }
    }
    /// The last folder segment: the full path rarely fits a card.
    public var folderLabel: String { folder.split(separator: "/").last.map(String.init) ?? "" }
    public func age(now: Date = Date()) -> String {
        let seconds = max(0, Int(now.timeIntervalSince1970) - Int(createdAt / 1000))
        if seconds < 60 { return "now" }
        if seconds < 3600 { return "\(seconds / 60)m" }
        if seconds < 86400 { return "\(seconds / 3600)h" }
        return "\(seconds / 86400)d"
    }
}

public struct MergedPullRequest: Decodable, Identifiable, Equatable {
    public let number: Int?
    public let title: String
    public let repo: String
    public let at: Int64
    public init(number: Int?, title: String, repo: String, at: Int64) {
        self.number = number; self.title = title; self.repo = repo; self.at = at
    }
    public var id: String { "\(repo)#\(number.map(String.init) ?? title)@\(at)" }
    public var date: Date { Date(timeIntervalSince1970: Double(at) / 1000) }
}

/// Ask DuckTerm's history, shared with the dashboard's Ask Oracle. An exchange with
/// `to` was sent to that agent's inbox; its reply fills in when the agent answers.
public struct OracleChat: Decodable, Equatable {
    public let version: Int
    public let hostID: String
    public let messages: [OracleExchange]
    enum CodingKeys: String, CodingKey { case version, messages; case hostID = "host_id" }
    public init(version: Int = 1, hostID: String, messages: [OracleExchange]) {
        self.version = version; self.hostID = hostID; self.messages = messages
    }
    public func validate(hostID expected: String) throws {
        guard version == 1, hostID == expected else { throw DuckyError.invalidResponse }
    }
}

public struct OracleExchange: Decodable, Identifiable, Equatable {
    public struct Reply: Decodable, Equatable {
        public let status: String
        /// Nil until the agent answers, and always for a phone that can't read conversations.
        public let answer: String?
        public init(status: String, answer: String?) { self.status = status; self.answer = answer }
        /// The broker's final states: the chat stops waiting for an answer.
        public var settled: Bool { ["answered", "declined", "expired", "cancelled"].contains(status) }
    }
    public let id: String
    public let q: String
    /// Nil for a message to an agent on a phone that can't read conversations; then `q`
    /// is only "@name".
    public let a: String?
    public let at: Int64
    public let to: String?
    public let reply: Reply?
    public init(id: String, q: String, a: String?, at: Int64, to: String? = nil, reply: Reply? = nil) {
        self.id = id; self.q = q; self.a = a; self.at = at; self.to = to; self.reply = reply
    }
    public var awaitingReply: Bool { to != nil && reply?.settled != true }
}
