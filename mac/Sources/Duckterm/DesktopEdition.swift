import Foundation

/// The server owns feature availability. A missing description grants nothing.
struct DesktopEdition: Equatable {
    /// The server's ownership identity; absent from servers predating profiles.
    struct Instance: Equatable {
        let profile: String?
        let instance: String?
        let home: String
        let tmuxSocket: String
        let port: Int
    }

    let id: String
    let displayName: String
    let features: Set<String>
    let instance: Instance?

    init(response: Any) throws {
        let invalid = LaunchDestination.Failure.message("The server did not provide a valid edition")
        guard let object = response as? [String: Any],
              let id = object["id"] as? String, ["lite", "code", "full"].contains(id),
              let features = object["features"] as? [String] else { throw invalid }
        self.id = id
        self.displayName = (object["display_name"] as? String).flatMap {
            $0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? nil : $0
        } ?? EditionDisplayNames.name(id)
        self.features = Set(features)
        guard let raw = object["instance"] else {
            instance = nil
            return
        }
        guard let raw = raw as? [String: Any],
              raw["profile_id"] is String || raw["profile_id"] is NSNull,
              raw["instance_id"] is String || raw["instance_id"] is NSNull,
              let home = raw["home"] as? String, let socket = raw["tmux_socket"] as? String,
              let port = raw["port"] as? Int else { throw invalid }
        instance = Instance(profile: raw["profile_id"] as? String, instance: raw["instance_id"] as? String,
                            home: home, tmuxSocket: socket, port: port)
    }

    func includes(_ feature: String) -> Bool { features.contains(feature) }

    /// An app only uses the server of its own profile; it never falls back to
    /// another port or stops a server that belongs to a different profile.
    func validate(edition expected: String?, profile: AppProfile?) throws {
        guard let expected else { return } // Older, unlabelled app bundles.
        let running = instance?.profile.map { "\(displayName)\($0.hasPrefix("test") ? " Test" : "")" }
            ?? "an earlier or command-line \(displayName)"
        let port = profile?.port ?? instance?.port ?? 4300
        let conflict = LaunchDestination.Failure.message(
            "Port \(port) is in use by \(running). Quit that app or stop its server, then reopen this app. Your sessions and settings are retained.")
        guard profile.map({ expected == $0.edition && $0.acceptsEdition(id) }) ?? (id == expected) else { throw conflict }
        guard let profile else { return }
        guard let instance else {
            // A server predating profiles is only ever the legacy Full workspace.
            guard profile.isCanonicalFull else { throw conflict }
            return
        }
        // The global CLI's Full server reports no profile but the same legacy facets.
        let sameProfile = instance.profile == profile.id || (instance.profile == nil && profile.isCanonicalFull)
        guard sameProfile, instance.instance == profile.instance,
              URL(fileURLWithPath: instance.home).resolvingSymlinksInPath() == profile.home.resolvingSymlinksInPath(),
              instance.tmuxSocket == profile.tmuxSocket, instance.port == profile.port else { throw conflict }
    }

    static func requiredFeature(target: String, operation: String, params: [String: Any] = [:]) -> String? {
        if operation.hasPrefix("collaboration-") { return "cross_computer_collaboration" }
        if target != "local" { return "remote_workspaces" }
        if operation == "project-repositories" { return "connectors" }
        if operation == "project-clone", let repository = params["github_repository"],
           !(repository is NSNull), repository as? String != "" { return "connectors" }
        if operation.hasPrefix("project-") {
            // These operations prepare and launch a local checkout. Copying or
            // continuing a moved session still requires remote workspaces.
            switch operation {
            case "project-mkdir", "project-preflight",
                 "project-clone", "project-status", "project-launch":
                return "terminal"
            default:
                return "remote_workspaces"
            }
        }
        return nil
    }
}
