import AppKit
import UserNotifications

/// Standalone desktop app: double-click to launch, opens its own window with the
/// dashboard (an embedded web view — never your browser). Owns the local server
/// process, shows native notifications when a session needs you, and quits when
/// you close the window.
@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    // Read before any diagnostics/server initialization can create the profile.
    // This does not write the home or bypass legacy workspace admission.
    private let setupNewWorkspace = !FileManager.default.fileExists(atPath: AppIdentity.home.path)
    private lazy var runtimeSetup = RuntimeSetupController(
        preferences: RuntimeSetupPreferences(home: AppIdentity.home, newWorkspace: setupNewWorkspace),
        picker: { [weak self] runtime in await self?.window?.chooseAgentExecutable(runtime) }
    )
    private var terminatingAfterSetup = false
    private var hosts = RemoteHost.load()
    private var launchConnections: [String: RemoteConnection] = [:]
    private let launchAPI = LaunchDestination()
    private let projectTransfer = ProjectTransfer()
    private let sessionTransport = SessionTransport()
    private let collaborationSetup = CollaborationSetup()
    private let server = ServerProcess()
    private lazy var appUpdater = AppUpdater()
    private let editionSwitcher = EditionSwitcher()
    private var localStart: Task<Bool, Never>?
    private var pollers: [String: SessionPoller] = [:]
    private var window: DashboardWindow?
    private var bugReport: BugReportController?
    private var duckyPairing: DuckyPairingPresenting?
    private var duckyClaim: DuckyPairingController?
    private lazy var duckyAccount = DuckyAccountWatcher(makeTransport: {
        DuckyPairingProcess(command: { try await DuckyPairingProcess.bundledCommand(["ducky", "claims", "--json"]) }, unbounded: true)
    })
    /// Waiting phones already announced, so each gets one notification.
    private var announcedClaims: Set<String> = []
    private var capturingReport = false
    private var notified: [String: Set<String>] = [:]
    private var edition: DesktopEdition?
    let remoteSettings = RemoteSettingsControls()
    private let launchAdmission: WorkspaceLaunchAdmission
    private let editionRequest: ((URL) async throws -> Any)?
    private let localServerReadiness: (() async -> Bool)?
    private let makePairing: (@escaping () -> DesktopEdition?, @escaping () -> DuckyAccountStatus?,
                              @escaping () async throws -> Void) -> DuckyPairingPresenting

    override convenience init() {
        self.init(launchAdmission: WorkspaceLaunchAdmission(), editionRequest: nil,
                  makePairing: { DuckyPairingController(verifiedEdition: $0, account: $1, prepare: $2) })
    }

    init(launchAdmission: WorkspaceLaunchAdmission,
         editionRequest: ((URL) async throws -> Any)?,
         localServerReadiness: (() async -> Bool)? = nil,
         makePairing: @escaping (@escaping () -> DesktopEdition?, @escaping () -> DuckyAccountStatus?,
                                 @escaping () async throws -> Void) -> DuckyPairingPresenting) {
        self.launchAdmission = launchAdmission
        self.editionRequest = editionRequest
        self.localServerReadiness = localServerReadiness
        self.makePairing = makePairing
        super.init()
    }

    func applicationDidFinishLaunching(_ note: Notification) {
        guard launchAdmission.decide(
            notice: LegacyWorkspaceNotice.detect(profile: AppIdentity.profile, isTest: AppIdentity.isTest),
            present: { LegacyWorkspaceNoticeController(notice: $0).runModal() }
        ) else {
            NSApp.terminate(nil)
            return
        }
        // Admission is complete. Persist only preferences before the server
        // creates its home, so a failed first startup can resume setup.
        runtimeSetup.prepare()
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { _, _ in }
        UNUserNotificationCenter.current().delegate = self
        duckyAccount.onChange = { [weak self] in self?.duckyAccountChanged() }

        AppDiagnostics.shared.record("Application launched")
        Task.detached(priority: .utility) {
            do {
                if let bound = try ApprovalSigner.bindIfUnbound() { AppDiagnostics.shared.record("Approval key bound: \(bound)") }
            } catch { AppDiagnostics.shared.record("Approval key not bound") }
        }
        window = DashboardWindow(url: server.url, remoteSettings: remoteSettings)
        appUpdater.onChange = { [weak self] state in self?.window?.dispatch(name: "app-update", detail: state) }
        appUpdater.preflight = { [weak self] in
            guard let self else { throw LaunchDestination.Failure.message("App is closing") }
            try await self.checkAppUpdateReadiness()
        }
        appUpdater.prepareRestart = { [weak self] in
            guard let self else { throw LaunchDestination.Failure.message("App is closing") }
            try await self.checkAppUpdateReadiness()
            try await self.server.stopForUpdate()
        }
        appUpdater.recoverServer = { [weak self] in
            guard let self else { return }
            _ = await self.ensureLocalServer()
        }
        window?.onEditionSwitch = { [weak self] id in
            guard let self else { throw LaunchDestination.Failure.message("App is closing") }
            return try await self.editionSwitcher.perform(id,
                preflight: {
                    guard AppIdentity.profile?.isCanonicalFull == true,
                          self.server.ownsRunningServer, !self.runtimeSetup.isRunning,
                          !self.appUpdater.blocksEditionSwitch else {
                        throw LaunchDestination.Failure.message("Finish setup or updating first. If a separate server is running, quit it and reopen this app before switching.")
                    }
                    let response = try await self.launchAPI.perform(base: self.server.url, operation: "edition", params: [:])
                    let current = try DesktopEdition(response: response)
                    try current.validate(edition: AppIdentity.edition, profile: AppIdentity.profile)
                    guard current.includes("edition_switch"),
                          let raw = response as? [String: Any], raw.keys.contains("app_update_blocked") else {
                        throw LaunchDestination.Failure.message("Edition switching is unavailable on this installation.")
                    }
                    if let reason = raw["app_update_blocked"] as? String { throw LaunchDestination.Failure.message(reason) }
                },
                save: { _ = try await self.launchAPI.perform(base: self.server.url, operation: "edition-selection", params: ["id": id]) },
                stop: { try await self.server.stopForUpdate() },
                start: { await self.ensureLocalServer() },
                current: { try await self.refreshEdition().id })
        }
        window?.onAppUpdateRequest = { [weak self] operation in
            guard let self else { throw LaunchDestination.Failure.message("App is closing") }
            return try await self.appUpdater.perform(operation)
        }
        runtimeSetup.onEvent = { [weak self] event in self?.window?.dispatch(name: "runtime-setup", detail: event) }
        runtimeSetup.onOutput = { [weak self] event in await self?.window?.dispatchSetupOutput(detail: event) }
        runtimeSetup.onPreferences = { [weak self] state in
            self?.window?.agentSetupState = state
            self?.window?.refreshDesktop()
        }
        window?.onRuntimeSetupRequest = { [weak self] operation, params, isCurrent in
            guard let self, !self.editionSwitcher.isRunning else { throw RuntimeSetupController.Failure.unavailable }
            // Keystrokes and cancellation must not wait on independent HTTP
            // probes, which could reorder input or prevent stopping setup.
            if !["input", "resize", "cancel"].contains(operation) {
                try await self.requireFeature("harness_management")
            }
            guard isCurrent(), !self.editionSwitcher.isRunning else { throw RuntimeSetupController.Failure.stale }
            return try await self.runtimeSetup.perform(operation: operation, params: params)
        }
        window?.onFloatingRelease = { [weak self] ref in
            guard let identity = FloatingAgentRequest.identity(ref) else { return }
            self?.sessionTransport.closeSession(host: identity.host, key: identity.key)
        }
        window?.onFloatingAllowed = { [weak self] in
            guard let self else { throw LaunchDestination.Failure.message("App closed") }
            try await self.requireFeature("floating_agents")
        }
        window?.onReportBug = { [weak self] in self?.reportBug(nil) }
        window?.onClose = { [weak self] in self?.duckyPairing?.close(); self?.duckyClaim?.close() }
        window?.desktopHosts = []
        sessionTransport.onTerminal = { [weak self] event in self?.window?.dispatch(name: "remote-terminal", detail: event) }
        sessionTransport.onTerminalData = { [weak self] event in await self?.window?.dispatchAndWait(name: "remote-terminal", detail: event) }
        window?.onPageReset = { [weak self] in
            self?.runtimeSetup.reset()
            self?.sessionTransport.close()
            Task { @MainActor [weak self] in _ = try? await self?.refreshEdition() }
        }
        if hosts.isEmpty, AppIdentity.isTest,
           let alias = Bundle.main.object(forInfoDictionaryKey: "DucktermTestRemoteHost") as? String,
           let host = try? RemoteHost(name: alias, target: alias) {
            hosts.append(host)
            RemoteHost.save(hosts)
        }
        window?.onChooseLaunchTarget = { [weak self] target, draft, sessionKey in
            guard let self else { return }
            Task {
                do {
                    if target != "local" { try await self.requireFeature("remote_workspaces") }
                    if target == "add" { self.addHost(launchDraft: draft); return }
                    let host = self.hosts.first { $0.target == target }
                    guard target == "local" || host != nil else { return }
                    self.connectHost(host, launchDraft: draft.isEmpty ? nil : draft, selectedSession: sessionKey)
                } catch { self.showConnectionError(error) }
            }
        }
        window?.onLaunchRequest = { [weak self] target, operation, params in
            guard let self else { throw LaunchDestination.Failure.message("App closed") }
            if let feature = DesktopEdition.requiredFeature(target: target, operation: operation, params: params) {
                try await self.requireFeature(feature)
            }
            if operation == "collaboration-preview" || operation == "collaboration-connect" {
                guard let coordinator = self.hosts.first(where: { $0.target == target }) else {
                    throw LaunchDestination.Failure.message("Choose a saved remote coordinator")
                }
                let source = params["source"] as? String ?? "local"
                guard source == "local" || self.hosts.contains(where: { $0.target == source }) else {
                    throw LaunchDestination.Failure.message("Choose a saved computer to connect")
                }
                _ = await self.ensureLocalServer()
                var bases = ["local": self.server.url]
                for host in self.hosts where host.target == target || host.target == source {
                    if self.launchConnections[host.target] == nil {
                        let connection = try RemoteConnection(host: host)
                        self.launchConnections[host.target] = connection
                        connection.start()
                    }
                    bases[host.target] = self.launchConnections[host.target]!.url
                }
                if operation == "collaboration-preview" {
                    return try await self.collaborationSetup.preview(
                        coordinator: coordinator, source: source,
                        sourceName: source == "local" ? "This Mac" : self.hosts.first(where: { $0.target == source })!.name,
                        connection: source == "local" ? target : (params["coordinator_ssh"] as? String ?? ""),
                        bases: bases, groups: params["groups"] as? [String: [String: String]] ?? [:], api: self.launchAPI)
                }
                let result = try await self.collaborationSetup.confirm(id: params["plan_id"] as? String ?? "", bases: bases, api: self.launchAPI) { host, key, folder in
                    guard let base = bases[host] else { throw LaunchDestination.Failure.message("Computer disconnected") }
                    let body = String(decoding: try JSONSerialization.data(withJSONObject: ["group": folder]), as: UTF8.self)
                    let response = try await self.sessionTransport.perform(base: base, api: self.launchAPI,
                        params: ["method": "PATCH", "path": "/sessions/\(key)", "body": body])
                    guard let result = response as? [String: Any], result["status"] as? Int == 200 else {
                        throw LaunchDestination.Failure.message("Could not preserve the sidebar folder arrangement")
                    }
                }
                UserDefaults.standard.set(target, forKey: "collaborationCoordinatorTarget")
                let connected = UserDefaults.standard.stringArray(forKey: "collaborationConnectedTargets") ?? []
                UserDefaults.standard.set(Array(Set(connected + [source, target])), forKey: "collaborationConnectedTargets")
                return result
            }
            if operation == "project-pause", let id = params["id"] as? String {
                self.projectTransfer.pause(id)
                return ["paused": true]
            }
            if operation == "project-preview" || operation == "project-continue" {
                _ = await self.ensureLocalServer()
                return try await self.launchAPI.perform(base: self.server.url, operation: operation == "project-preview" ? "transfer-preview" : "transfer-continue", params: params)
            }
            let base: URL
            if target == "local" {
                _ = await self.ensureLocalServer()
                base = self.server.url
            } else {
                guard let host = self.hosts.first(where: { $0.target == target }) else {
                    throw LaunchDestination.Failure.message("Unknown computer")
                }
                if self.launchConnections[target] == nil {
                    let connection = try RemoteConnection(host: host)
                    self.launchConnections[target] = connection
                    connection.start()
                    self.startPolling(host: target, base: connection.url)
                }
                base = self.launchConnections[target]!.url
            }
            if operation == "collaboration-status" {
                var status = try await self.collaborationSetup.call(base: base, api: self.launchAPI, route: "/collaboration/status", method: "GET")
                status["configured_coordinator"] = UserDefaults.standard.string(forKey: "collaborationCoordinatorTarget")
                return status
            }
            if operation == "collaboration-folder" {
                guard UserDefaults.standard.string(forKey: "collaborationCoordinatorTarget") != nil else { return ["handled": false] }
                _ = await self.ensureLocalServer()
                let before = try await self.collaborationSetup.call(base: self.server.url, api: self.launchAPI, route: "/collaboration/status", method: "GET")
                guard before["enabled"] as? Bool == true else { return ["handled": false] }
                let result = try await self.collaborationSetup.call(base: self.server.url, api: self.launchAPI,
                    route: "/collaboration/owner-queue", body: params)
                await self.flushCollaboration()
                let status = try await self.collaborationSetup.call(base: self.server.url, api: self.launchAPI,
                    route: "/collaboration/status", method: "GET")
                return ["handled": true, "id": result["id"] ?? "", "pending": !(status["pending_changes"] as? [[String: Any]] ?? []).isEmpty]
            }
            if operation == "collaboration-retry" {
                await self.flushCollaboration(source: base)
                return try await self.collaborationSetup.call(base: base, api: self.launchAPI, route: "/collaboration/sync")
            }
            if operation == "collaboration-cancel" {
                return try await self.collaborationSetup.call(base: base, api: self.launchAPI, route: "/collaboration/owner-cancel", body: params)
            }
            if operation == "collaboration-keep-separately" {
                let result = try await self.collaborationSetup.call(base: base, api: self.launchAPI, route: "/collaboration/keep-separately", body: params)
                await self.flushCollaboration(source: base)
                return result
            }
            if operation == "collaboration-disconnect" {
                guard let hubTarget = UserDefaults.standard.string(forKey: "collaborationCoordinatorTarget"),
                      let hubHost = self.hosts.first(where: { $0.target == hubTarget }), target != hubTarget else {
                    throw LaunchDestination.Failure.message("Choose a connected computer, not the coordinator")
                }
                if self.launchConnections[hubTarget] == nil {
                    let connection = try RemoteConnection(host: hubHost)
                    self.launchConnections[hubTarget] = connection
                    connection.start()
                }
                let result = try await self.collaborationSetup.disconnect(source: base,
                    coordinator: self.launchConnections[hubTarget]!.url, api: self.launchAPI)
                let connected = UserDefaults.standard.stringArray(forKey: "collaborationConnectedTargets") ?? []
                UserDefaults.standard.set(connected.filter { $0 != target }, forKey: "collaborationConnectedTargets")
                return result
            }
            if operation == "collaboration-move" {
                guard (UserDefaults.standard.stringArray(forKey: "collaborationConnectedTargets") ?? []).contains(target) else { return ["handled": false] }
                let status = try await self.collaborationSetup.call(base: base, api: self.launchAPI, route: "/collaboration/status", method: "GET")
                guard status["enabled"] as? Bool == true else { return ["handled": false] }
                guard let key = params["key"] as? String, key.range(of: #"^[A-Za-z0-9._-]{1,128}$"#, options: .regularExpression) != nil,
                      let folder = params["folder"] as? String,
                      let computer = status["computer_id"] as? String,
                      let hubTarget = UserDefaults.standard.string(forKey: "collaborationCoordinatorTarget"),
                      let hubHost = self.hosts.first(where: { $0.target == hubTarget }) else {
                    throw LaunchDestination.Failure.message("Open Collaboration settings to reconnect this workspace")
                }
                if self.launchConnections[hubTarget] == nil {
                    let connection = try RemoteConnection(host: hubHost)
                    self.launchConnections[hubTarget] = connection
                    connection.start()
                }
                let hubBase = self.launchConnections[hubTarget]!.url
                if let root = folder.split(separator: "/").first {
                    _ = try await self.collaborationSetup.call(base: hubBase, api: self.launchAPI, route: "/collaboration/bind", body: ["computer_id": computer, "local_path": String(root), "canonical_path": String(root)])
                    _ = try await self.collaborationSetup.call(base: base, api: self.launchAPI, route: "/collaboration/sync")
                }
                let body = String(decoding: try JSONSerialization.data(withJSONObject: ["group": folder]), as: UTF8.self)
                let response = try await self.sessionTransport.perform(base: base, api: self.launchAPI,
                    params: ["method": "PATCH", "path": "/sessions/\(key)", "body": body])
                guard let result = response as? [String: Any], result["status"] as? Int == 200 else {
                    throw LaunchDestination.Failure.message("Folder move could not be saved on this computer")
                }
                return ["handled": true, "updated": true]
            }
            if operation == "session-request" {
                return try await self.sessionTransport.perform(base: base, api: self.launchAPI, params: params)
            }
            if operation.hasPrefix("terminal-") {
                return try await self.sessionTransport.terminal(host: target, base: base, api: self.launchAPI, operation: operation, params: params)
            }
            if operation == "project-transfer" {
                guard target != "local" else { throw LaunchDestination.Failure.message("Choose a remote computer") }
                _ = await self.ensureLocalServer()
                return try await self.projectTransfer.copy(api: self.launchAPI, local: self.server.url, remote: base, params: params)
            }
            if operation.hasPrefix("project-") {
                let mapped = operation.replacingOccurrences(of: "project-", with: "transfer-")
                let result = try await self.launchAPI.perform(base: base, operation: mapped, params: params)
                if operation == "project-launch", params["source_session"] as? String != nil,
                   let row = result as? [String: Any], let key = row["session_key"] as? String, let id = params["id"] as? String {
                    _ = await self.ensureLocalServer()
                    _ = try await self.launchAPI.perform(base: self.server.url, operation: "transfer-link", params: ["id": id, "target": target, "session_key": key])
                }
                return result
            }
            return try await self.launchAPI.perform(base: base, operation: operation, params: params)
        }
        window?.desktopHosts = edition?.includes("remote_workspaces") == true ? hosts : []
        NSApp.activate(ignoringOtherApps: true)

        Task {
            guard await ensureLocalServer() else {
                showConnectionError(LaunchDestination.Failure.message(server.startupError))
                return
            }
            _ = try? await refreshEdition()
            window?.show()
            window?.setTitle(AppIdentity.name)
            startPolling()
        }
    }

    func applicationWillTerminate(_ note: Notification) {
        runtimeSetup.reset()
        duckyPairing?.close()
        duckyClaim?.close()
        duckyAccount.stop()
        pollers.values.forEach { $0.stop() }
        sessionTransport.close()
        launchConnections.values.forEach { $0.stop() }
        server.stop()
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard runtimeSetup.isRunning else { return .terminateNow }
        if !terminatingAfterSetup {
            terminatingAfterSetup = true
            Task { @MainActor in
                await runtimeSetup.shutdown()
                sender.reply(toApplicationShouldTerminate: true)
            }
        }
        return .terminateLater
    }


    // Quit when the dashboard window is closed — it's the whole app.
    func applicationShouldTerminateAfterLastWindowClosed(_ app: NSApplication) -> Bool {
        launchAdmission.canStart
    }

    // Re-open the window if the user clicks the Dock icon after closing it.
    func applicationShouldHandleReopen(_ app: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        guard launchAdmission.canStart else { return false }
        if !flag {
            Task {
                if await ensureLocalServer() { window?.show() }
                else { showConnectionError(LaunchDestination.Failure.message(server.startupError)) }
            }
        }
        return true
    }

    private func checkAppUpdateReadiness() async throws {
        guard !runtimeSetup.isRunning, !editionSwitcher.isRunning, server.ownsRunningServer else {
            throw LaunchDestination.Failure.message("Finish agent setup, or quit the separately started server and reopen this app before updating.")
        }
        let response = try await launchAPI.perform(base: server.url, operation: "edition", params: [:])
        let current = try DesktopEdition(response: response)
        try current.validate(edition: AppIdentity.edition, profile: AppIdentity.profile)
        guard let raw = response as? [String: Any], raw.keys.contains("app_update_blocked") else {
            throw LaunchDestination.Failure.message("The running backend cannot confirm update readiness. Reopen the app.")
        }
        if let reason = raw["app_update_blocked"] as? String { throw LaunchDestination.Failure.message(reason) }
    }

    private func ensureLocalServer() async -> Bool {
        guard launchAdmission.canStart else { return false }
        if let localServerReadiness { return await localServerReadiness() }
        if let localStart { return await localStart.value }
        let pending = Task { await server.start() }
        localStart = pending
        defer { localStart = nil }
        return await pending.value
    }

    private func startPolling(host: String = "local", base: URL? = nil) {
        guard launchAdmission.canStart else { return }
        guard host == "local" || edition?.includes("remote_workspaces") == true else { return }
        guard pollers[host] == nil else { return }
        let p = SessionPoller(base: base ?? server.url)
        p.onUpdate = { [weak self] _, waiting in
            self?.notifyWaiting(waiting, host: host)
            Task { @MainActor [weak self] in await self?.flushCollaboration(source: base) }
        }
        p.start()
        pollers[host] = p
    }

    private func flushCollaboration(source: URL? = nil) async {
        guard (try? await refreshEdition())?.includes("cross_computer_collaboration") == true else { return }
        guard let target = UserDefaults.standard.string(forKey: "collaborationCoordinatorTarget"),
              let host = hosts.first(where: { $0.target == target }) else { return }
        if launchConnections[target] == nil {
            guard let connection = try? RemoteConnection(host: host) else { return }
            launchConnections[target] = connection
            connection.start()
        }
        guard let base = launchConnections[target]?.url else { return }
        // A failed request leaves the durable local action available for retry.
        try? await collaborationSetup.flush(local: source ?? server.url, coordinator: base, api: launchAPI)
    }

    @objc func pairIPhone(_ sender: Any?) {
        // A failed startup probe must not prevent an explicit pairing retry.
        // Preparation below validates the current edition before creating an invite.
        guard launchAdmission.canStart else { return }
        if let duckyPairing { duckyPairing.show(); return }
        let controller = makePairing({ [weak self] in self?.edition }, { [weak self] in self?.duckyAccount.status }) { [weak self] in
            guard let self, await self.ensureLocalServer() else { throw DuckyPairingEvent.Failure.invalid }
            let current = try await self.refreshEdition()
            guard current.includes("folders"), current.includes("session_status") else { throw DuckyPairingEvent.Failure.invalid }
        }
        duckyPairing = controller
        controller.onClose = { [weak self] in self?.duckyPairing = nil }
        controller.show()
    }

    private func duckyAccountChanged() {
        duckyPairing?.refresh()
        // A stopped watcher knows nothing; keep what was announced until it reports again.
        guard duckyAccount.status != nil else { return }
        let waiting = Set(duckyAccount.waiting.map(\.id))
        UNUserNotificationCenter.current().removeDeliveredNotifications(
            withIdentifiers: announcedClaims.subtracting(waiting).map { "ducky-claim-\($0)" })
        for device in duckyAccount.waiting where !announcedClaims.contains(device.id) { announce(claim: device) }
        announcedClaims = waiting
    }

    private func announce(claim device: DuckyPairingDevice) {
        let content = UNMutableNotificationContent()
        content.title = "\(device.name) wants to connect"
        content.body = "Signed in to GitHub as \(device.login ?? "you"). Click to review."
        content.sound = .default
        content.userInfo = ["ducky_claim": device.id]
        let request = UNNotificationRequest(identifier: "ducky-claim-\(device.id)", content: content, trigger: nil)
        UNUserNotificationCenter.current().getNotificationSettings { settings in
            let allowed = settings.authorizationStatus == .authorized
            Task { @MainActor [weak self] in
                // With notifications off, the request would go unseen: ask straight away.
                if allowed { try? await UNUserNotificationCenter.current().add(request) } else { self?.openClaim(device.id) }
            }
        }
    }

    func openClaim(_ id: String) {
        guard edition?.includes(DuckyAccount.feature) == true, duckyAccount.waiting.contains(where: { $0.id == id }) else { return }
        if let duckyClaim {
            if duckyClaim.claimID == id { duckyClaim.show(); return }
            duckyClaim.close()
        }
        let controller = DuckyPairingController(verifiedEdition: { [weak self] in self?.edition }, claim: id) { [weak self] in
            guard let self, try await self.refreshEdition().includes(DuckyAccount.feature) else { throw DuckyPairingEvent.Failure.invalid }
        }
        duckyClaim = controller
        controller.onClose = { [weak self, weak controller] in
            if self?.duckyClaim === controller { self?.duckyClaim = nil }
        }
        NSApp.activate(ignoringOtherApps: true)
        controller.show()
    }

    @objc func showSettings(_ sender: Any?) {
        guard edition?.includes("remote_workspaces") == true else { return }
        let alert = NSAlert()
        alert.messageText = "Settings"
        alert.informativeText = "Manage the computers available when you create a session."
        alert.addButton(withTitle: "Remote computers…")
        alert.addButton(withTitle: "Close")
        if alert.runModal() == .alertFirstButtonReturn { chooseHost(sender) }
    }

    @objc func chooseHost(_ sender: Any?) {
        guard edition?.includes("remote_workspaces") == true else { return }
        let alert = NSAlert()
        alert.messageText = "Remote computers"
        alert.informativeText = "Remote agents keep running when you close Duckterm. SSH authentication must already be configured."
        let picker = NSPopUpButton(frame: NSRect(x: 0, y: 0, width: 320, height: 28))
        picker.addItems(withTitles: ["This Mac"] + hosts.map { $0.name })
        alert.accessoryView = picker
        alert.addButton(withTitle: "Connect")
        alert.addButton(withTitle: "Add remote host…")
        alert.addButton(withTitle: "Cancel")
        alert.addButton(withTitle: "Forget selected host")
        let result = alert.runModal()
        if result == .alertSecondButtonReturn { addHost(); return }
        if result.rawValue == NSApplication.ModalResponse.alertFirstButtonReturn.rawValue + 3 {
            let index = picker.indexOfSelectedItem - 1
            if hosts.indices.contains(index) {
                let removed = hosts.remove(at: index)
                RemoteHost.save(hosts)
                launchConnections.removeValue(forKey: removed.target)?.stop()
                window?.desktopHosts = hosts
                pollers.removeValue(forKey: removed.target)?.stop()
                notified.removeValue(forKey: removed.target)
                sessionTransport.close(host: removed.target)
                window?.refreshDesktop()
            }
            return
        }
        guard result == .alertFirstButtonReturn else { return }
        connectHost(picker.indexOfSelectedItem == 0 ? nil : hosts[picker.indexOfSelectedItem - 1])
    }

    private func addHost(launchDraft: [String: String]? = nil) {
        guard edition?.includes("remote_workspaces") == true else { return }
        let alert = NSAlert()
        alert.messageText = "Add remote host"
        alert.informativeText = "Enter an alias from ~/.ssh/config or user@hostname. Run ssh to this host in Terminal first to authorize access and verify its host key. Duckterm must be serving on remote port 4300."
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 320, height: 24))
        field.placeholderString = "duckterm-dev"
        alert.accessoryView = field
        alert.addButton(withTitle: "Save and connect")
        alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        do {
            let target = field.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
            let host = try RemoteHost(name: target, target: target)
            if !hosts.contains(host) { hosts.append(host); RemoteHost.save(hosts) }
            connectHost(host, launchDraft: launchDraft)
        } catch { showConnectionError(error) }
    }

    private func connectHost(_ host: RemoteHost?, launchDraft: [String: String]? = nil, selectedSession: String? = nil) {
        guard host == nil || edition?.includes("remote_workspaces") == true else { return }
        // A host is a launch/session destination, never the dashboard origin.
        // Existing WKWebView, terminals, local server and sidebar stay mounted.
        window?.desktopHosts = edition?.includes("remote_workspaces") == true ? hosts : []
        window?.desktopTarget = "local"
        window?.launchDraft = launchDraft
        window?.launchTarget = host?.target ?? "local"
        if let host, launchConnections[host.target] == nil {
            do {
                let connection = try RemoteConnection(host: host)
                launchConnections[host.target] = connection
                connection.start()
                startPolling(host: host.target, base: connection.url)
            } catch { showConnectionError(error) }
        }
        window?.refreshDesktop()
        if let selectedSession {
            window?.dispatch(name: "native-select-session", detail: ["host": host?.target ?? "local", "key": selectedSession])
        }
    }

    private func showConnectionError(_ error: Error) {
        let alert = NSAlert()
        alert.messageText = "Could not connect"
        alert.informativeText = error.localizedDescription
        alert.runModal()
    }

    func refreshEdition() async throws -> DesktopEdition {
        do {
            let response: Any
            if let editionRequest {
                response = try await editionRequest(server.url)
            } else {
                response = try await launchAPI.perform(base: server.url, operation: "edition", params: [:])
            }
            let current = try DesktopEdition(response: response)
            try current.validate(edition: AppIdentity.edition, profile: AppIdentity.profile)
            appUpdater.verifyRelaunch(backend: (response as? [String: Any])?["runtime_version"] as? String)
            applyEdition(current)
            return current
        } catch {
            applyEdition(nil)
            throw error
        }
    }

    private func requireFeature(_ feature: String) async throws {
        guard await ensureLocalServer() else { throw LaunchDestination.Failure.message("Local server is unavailable") }
        let current = try await refreshEdition()
        guard current.includes(feature) else {
            // Preserve existing sentence casing until the reviewed brand flip.
            let name = current.displayName.replacingOccurrences(of: "DuckTerm ", with: "Duckterm ")
            throw LaunchDestination.Failure.message("This action is unavailable in \(name)")
        }
    }

    private func applyEdition(_ current: DesktopEdition?) {
        guard edition != current else { return }
        edition = current
        if current?.includes(DuckyAccount.feature) == true { duckyAccount.start() } else { duckyAccount.stop() }
        remoteSettings.update(allowed: current?.includes("remote_workspaces") == true)
        if current?.includes("harness_management") != true { runtimeSetup.reset() }
        window?.canSetUpAgents = current?.includes("harness_management") == true
        window?.agentSetupState = current?.includes("harness_management") == true ? runtimeSetup.state : nil
        window?.desktopHosts = current?.includes("remote_workspaces") == true ? hosts : []
        if current?.includes("remote_workspaces") != true {
            sessionTransport.close()
            for key in Array(pollers.keys) where key != "local" {
                pollers.removeValue(forKey: key)?.stop()
                notified.removeValue(forKey: key)
            }
            launchConnections.values.forEach { $0.stop() }
            launchConnections.removeAll()
        }
        window?.refreshDesktop()
    }

    private func notifyWaiting(_ waiting: [Session], host: String) {
        let current = Set(waiting.map(\.session_key))
        for s in waiting where !(notified[host] ?? []).contains(s.session_key) {
            notify(session: s, host: host)
        }
        notified[host] = current  // a session that waits again later re-notifies
    }

    @objc func reportBug(_ sender: Any?) {
        guard launchAdmission.canStart, !capturingReport else { return }
        if let bugReport, bugReport.isOpen { bugReport.show(); return }
        capturingReport = true
        window?.captureForReport { [weak self] image in
            guard let self else { return }
            self.capturingReport = false
            self.bugReport = BugReportController(screenshot: image, loadResumeReadiness: self.reportResumeReadiness, canSendReport: self.canSendReport)
            self.bugReport?.show()
        }
        if window == nil {
            capturingReport = false
            bugReport = BugReportController(screenshot: nil, loadResumeReadiness: reportResumeReadiness, canSendReport: canSendReport)
            bugReport?.show()
        }
    }

    private func canSendReport() async -> Bool {
        (try? await refreshEdition())?.includes("send_report") == true
    }

    private func reportResumeReadiness() async throws -> String? {
        // Native app diagnostics describe this Mac. Remote reports keep using
        // the web form's explicit selected-host context and transport.
        let path = await window?.reportContextPath() ?? "/bugreport/context"
        let response = try await sessionTransport.perform(base: server.url, api: launchAPI,
            params: ["method": "GET", "path": path])
        return BugReportData.resumeReadiness(from: response)
    }

    // ── Edit-menu clipboard bridge ──
    // WKWebView validates the standard copy:/paste: selectors against the DOM
    // (an xterm selection is canvas-rendered, so Copy stayed disabled and ⌘C
    // did nothing). These actions bypass that: ask the page for its selection
    // via the __rtCopy/__rtPaste globals the dashboard exposes.
    @objc func copyFromDashboard(_ sender: Any?) {
        if bugReport?.isKeyWindow == true || duckyPairing?.isKeyWindow == true {
            NSApp.sendAction(Selector(("copy:")), to: nil, from: sender)
            return
        }
        window?.evaluateInKeyWindow("window.__rtCopy ? window.__rtCopy() : ''") { result in
            guard let text = result as? String, !text.isEmpty else { return }
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(text, forType: .string)
        }
    }

    @objc func pasteToDashboard(_ sender: Any?) {
        if bugReport?.isKeyWindow == true || duckyPairing?.isKeyWindow == true {
            NSApp.sendAction(Selector(("paste:")), to: nil, from: sender)
            return
        }
        window?.evaluateInKeyWindow("window.__rtPasteTarget ? window.__rtPasteTarget() : null") { [weak self] result in
            guard let self, let target = result as? String else { return }
            if target == "field" {
                NSApp.sendAction(Selector(("paste:")), to: nil, from: sender)
                return
            }
            let pasteboard = NSPasteboard.general
            if target == "runtime-setup" {
                // Recheck setup focus after the asynchronous bridge round trip.
                // Never save an image or send setup text to an agent session.
                if let text = pasteboard.string(forType: .string), !text.isEmpty,
                   let data = try? JSONSerialization.data(withJSONObject: [text]) {
                    let json = String(decoding: data, as: UTF8.self)
                    self.window?.evaluateInKeyWindow("window.__rtPasteSetup && window.__rtPasteSetup((\(json))[0])")
                }
                return
            }
            do {
                if let png = try ClipboardImage.png(from: pasteboard) {
                    if target.hasPrefix("~remote~") {
                        let data = try JSONSerialization.data(withJSONObject: [png.base64EncodedString(), target])
                        let json = String(decoding: data, as: UTF8.self)
                        self.window?.evaluateInKeyWindow("window.__rtPasteImageData && window.__rtPasteImageData(...\(json))") { accepted in
                            if accepted as? Bool != true { self.pasteError(ClipboardImage.Failure.changedTarget) }
                        }
                        return
                    }
                    let path = try ClipboardImage.save(png, in: AppIdentity.home.appendingPathComponent("pastes"))
                    let data = try JSONSerialization.data(withJSONObject: [path.path, target])
                    let json = String(decoding: data, as: UTF8.self)
                    self.window?.evaluateInKeyWindow("window.__rtPasteImage && window.__rtPasteImage(...\(json))") { accepted in
                        if accepted as? Bool != true {
                            try? FileManager.default.removeItem(at: path)
                            self.pasteError(ClipboardImage.Failure.changedTarget)
                        }
                    }
                } else if let text = pasteboard.string(forType: .string), !text.isEmpty {
                    self.sendPaste(text)
                }
            } catch { self.pasteError(error) }
        }
    }

    private func pasteError(_ error: Error) {
        let alert = NSAlert()
        alert.messageText = "Could not paste image"
        alert.informativeText = error.localizedDescription
        alert.runModal()
    }

    private func sendPaste(_ text: String) {
        guard let data = try? JSONSerialization.data(withJSONObject: [text]),
            let json = String(data: data, encoding: .utf8)
        else { return }
        window?.evaluateInKeyWindow("window.__rtPaste && window.__rtPaste((\(json))[0])")
    }

    private func notify(session: Session, host: String) {
        let content = UNMutableNotificationContent()
        content.title = "\(session.label) needs you"
        content.body = "A session on \(host == "local" ? "This Mac" : host) is waiting on your input."
        content.sound = .default
        let req = UNNotificationRequest(
            identifier: "waiting-\(host)-\(session.session_key)", content: content, trigger: nil
        )
        UNUserNotificationCenter.current().add(req)
    }
}

extension AppDelegate: NSMenuItemValidation {
    func validateMenuItem(_ menuItem: NSMenuItem) -> Bool {
        if menuItem.action == #selector(showSettings(_:)) {
            return edition?.includes("remote_workspaces") == true
        }
        if menuItem.action == #selector(pairIPhone(_:)) {
            return launchAdmission.canStart
        }
        return true
    }
}

// A programmatic app has NO main menu, and on macOS ⌘C/⌘V/⌘X/⌘A/⌘Q/⌘W only
// exist as menu key equivalents — without these, copy/paste in the terminal
// was dead. The standard selectors route through the responder chain to the
// web view, which forwards them to the page (xterm handles the events).
@MainActor
private func buildMainMenu(remoteSettings: RemoteSettingsControls) -> NSMenu {
    let main = NSMenu()

    let appItem = NSMenuItem()
    main.addItem(appItem)
    let appMenu = NSMenu()
    appMenu.addItem(remoteSettings.menuItem)
    appMenu.addItem(withTitle: "Pair iPhone…", action: #selector(AppDelegate.pairIPhone(_:)), keyEquivalent: "")
    appMenu.addItem(.separator())
    appMenu.addItem(
        withTitle: "Hide \(AppIdentity.name)", action: #selector(NSApplication.hide(_:)),
        keyEquivalent: "h")
    appMenu.addItem(
        withTitle: "Quit \(AppIdentity.name)", action: #selector(NSApplication.terminate(_:)),
        keyEquivalent: "q")
    appItem.submenu = appMenu

    let editItem = NSMenuItem()
    main.addItem(editItem)
    let edit = NSMenu(title: "Edit")
    edit.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
    edit.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "Z")
    edit.addItem(.separator())
    edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
    // Copy/Paste route through the dashboard bridge (nil target → responder
    // chain → AppDelegate), not the WKWebView selectors — see copyFromDashboard.
    edit.addItem(
        withTitle: "Copy", action: #selector(AppDelegate.copyFromDashboard(_:)),
        keyEquivalent: "c")
    edit.addItem(
        withTitle: "Paste", action: #selector(AppDelegate.pasteToDashboard(_:)),
        keyEquivalent: "v")
    edit.addItem(
        withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
    editItem.submenu = edit

    let windowItem = NSMenuItem()
    main.addItem(windowItem)
    let windowMenu = NSMenu(title: "Window")
    windowMenu.addItem(
        withTitle: "Close", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
    windowMenu.addItem(
        withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)),
        keyEquivalent: "m")
    windowItem.submenu = windowMenu
    let helpItem = NSMenuItem()
    main.addItem(helpItem)
    let helpMenu = NSMenu(title: "Help")
    helpMenu.addItem(withTitle: "Report a bug…", action: #selector(AppDelegate.reportBug(_:)), keyEquivalent: "")
    helpItem.submenu = helpMenu
    return main
}

MainActor.assumeIsolated {
let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)  // a normal app: Dock icon + windows
app.mainMenu = buildMainMenu(remoteSettings: delegate.remoteSettings)
app.run()
}

extension AppDelegate: UNUserNotificationCenterDelegate {
    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                            withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        // Only a phone asking to connect shows while DuckTerm is in front; session alerts keep their old behaviour.
        completionHandler(notification.request.identifier.hasPrefix("ducky-claim-") ? [.banner, .sound] : [])
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                            withCompletionHandler completionHandler: @escaping () -> Void) {
        let claim = response.notification.request.content.userInfo["ducky_claim"] as? String
        Task { @MainActor [weak self] in
            if let claim { self?.openClaim(claim) }
            completionHandler()
        }
    }
}
