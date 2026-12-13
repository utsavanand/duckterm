import Foundation

/// Restart only the server owned by this app, then verify what actually loaded.
/// Saving a preference is not reported as a completed switch.
@MainActor
final class EditionSwitcher {
    private(set) var isRunning = false

    func perform(_ id: String,
                 preflight: () async throws -> Void,
                 save: () async throws -> Void,
                 stop: () async throws -> Void,
                 start: () async -> Bool,
                 current: () async throws -> String) async throws -> [String: Any] {
        guard ["code", "full"].contains(id), !isRunning else {
            throw LaunchDestination.Failure.message("An edition change is already running or the selection is invalid.")
        }
        isRunning = true
        defer { isRunning = false }
        try await preflight()
        do { try await save() }
        catch {
            throw LaunchDestination.Failure.message("Edition preference was not confirmed. The current server is still running. Retry the switch to confirm it.")
        }
        do { try await stop() }
        catch {
            throw LaunchDestination.Failure.message("The edition preference was saved, but the server did not stop. Retry the switch or reopen the app.")
        }
        guard await start() else {
            throw LaunchDestination.Failure.message("The edition preference was saved, but the server could not restart. Reopen the app to retry.")
        }
        guard (try? await current()) == id else {
            throw LaunchDestination.Failure.message("The server restarted, but the selected edition was not confirmed. Reopen the app to retry.")
        }
        return ["id": id, "confirmed": true]
    }
}
