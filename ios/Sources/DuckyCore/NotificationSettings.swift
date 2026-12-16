import Foundation

/// How each kind of notification arrives on this iPhone. The Mac applies it, since iOS can't
/// drop a notification once it arrives: Off isn't sent, Quiet comes without sound.
public struct NotificationSettings: Codable, Equatable, Sendable {
    public enum Level: String, Codable, CaseIterable, Sendable { case on, quiet, off }
    public enum Kind: String, CaseIterable, Sendable { case gating, actionable, informational }

    // The defaults are what the Mac does for a phone that never sent settings.
    public private(set) var gating: Level = .on
    public private(set) var actionable: Level = .on
    public private(set) var informational: Level = .quiet

    public init() {}

    public subscript(kind: Kind) -> Level {
        switch kind {
        case .gating: gating
        case .actionable: actionable
        case .informational: informational
        }
    }

    /// Gating is never Off: an agent stopped on the owner would wait with no sign.
    public static func allows(_ level: Level, for kind: Kind) -> Bool { !(kind == .gating && level == .off) }

    public mutating func set(_ level: Level, for kind: Kind) {
        guard Self.allows(level, for: kind) else { return }
        switch kind {
        case .gating: gating = level
        case .actionable: actionable = level
        case .informational: informational = level
        }
    }

    public var payload: [String: String] {
        Dictionary(uniqueKeysWithValues: Kind.allCases.map { ($0.rawValue, self[$0].rawValue) })
    }
}

public struct NotificationSettingsStore {
    private let defaults: UserDefaults
    private let name = "ducky.notification-settings"
    public init(defaults: UserDefaults = .standard) { self.defaults = defaults }

    public func load() -> NotificationSettings {
        guard let data = defaults.data(forKey: name),
              let saved = try? JSONDecoder().decode(NotificationSettings.self, from: data),
              NotificationSettings.allows(saved.gating, for: .gating) else { return NotificationSettings() }
        return saved
    }

    public func save(_ settings: NotificationSettings) {
        defaults.set(try? JSONEncoder().encode(settings), forKey: name)
    }
}
