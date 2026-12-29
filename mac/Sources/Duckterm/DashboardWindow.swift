import AppKit
import WebKit

/// A single window hosting the dashboard in a WKWebView. Reused across opens —
/// clicking the menu item brings the existing window forward rather than
/// spawning duplicates.
final class DashboardWindow: NSObject, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler, WKScriptMessageHandlerWithReply {
    private var window: NSWindow?
    private weak var floatingOwner: DashboardWindow?
    private var floatingDesk: (id: String, members: [String])?
    private var restoredDesks = false
    private var floatingSession: String?
    private var floatingWindows: [String: DashboardWindow] = [:]
    private var floatingClosing = false
    private var titleObservation: NSKeyValueObservation?
    private var terminalIDs: [String: String] = [:]
    private var terminalOpenings: [String: Task<Any, Error>] = [:]
    var onFloatingRelease: ((String) -> Void)?
    var onFloatingAllowed: (() async throws -> Void)?
    private var restoredFloating = false
    private var floatingKeys: [String] { floatingWindows.flatMap { key, child in child.floatingDesk?.members ?? [key] }.sorted() }
    private var floatingDesks: [[String: Any]] { floatingWindows.values.compactMap { child in
        guard let desk = child.floatingDesk else { return nil }; return ["id": desk.id, "members": desk.members]
    } }
    private func windowKey(for session: String) -> String {
        floatingWindows.first(where: { $0.value.floatingDesk?.members.contains(session) == true })?.key ?? session
    }
    @MainActor private func broadcastFloating(docked: String? = nil, deleted: Bool = false) async {
        var detail: [String: Any] = ["keys": floatingKeys]
        if let docked, !docked.hasPrefix("desk:") { detail["docked"] = docked; detail["deleted"] = deleted }
        for target in [self] + Array(floatingWindows.values) {
            await target.dispatchAndWait(name: "floating-agents-changed", detail: detail)
            await target.dispatchAndWait(name: "floating-desks-changed", detail: ["desks": floatingDesks])
        }
    }

    private let remoteSettings: RemoteSettingsControls
    private var web: WKWebView?
    private var dashboardLoaded = false
    private var material: DashboardMaterial?
    private var browserPane: BrowserPaneController?
    var onBrowserAllowed: (() async throws -> Void)?
    private var glassRequested = false
    private var glassTheme = "dark"
    private var glassTranslucency = 35.0
    private lazy var artifactDownloads = ArtifactDownloads(
        chooseDestination: { [weak self] name, done in
            guard let host = self?.sheetHost() else { done(nil); return }
            let panel = NSSavePanel()
            panel.nameFieldStringValue = name
            panel.canCreateDirectories = true
            panel.beginSheetModal(for: host) { result in
                done(result == .OK ? panel.url : nil)
            }
        },
        showError: { [weak self] error in self?.showArtifactDownloadError(error) }
    )
    private var url: URL
    var desktopHosts: [RemoteHost] = []
    var desktopTarget = "local"
    var launchTarget: String?
    var onPageReset: (() -> Void)?
    var onReportBug: (() -> Void)?
    var onClose: (() -> Void)?
    var launchDraft: [String: String]?
    var selectedSession: String?
    var onChooseLaunchTarget: ((String, [String: String], String?) -> Void)?

    var onLaunchRequest: ((String, String, [String: Any]) async throws -> Any)?
    var onRuntimeSetupRequest: ((String, [String: Any], @escaping () -> Bool) async throws -> Any)?
    var onAppUpdateRequest: ((String) async throws -> [String: Any])?
    var canSetUpAgents = false
    var agentSetupState: [String: Any]?
    private var pageGeneration = 0

    private func desktopScript() -> WKUserScript {
        var state: [String: Any] = [
            "currentTarget": desktopTarget,
            "testBuild": AppIdentity.isTest,
            "canSetWindowAppearance": true,
            "canBrowseInApp": true,
            "canEmbedBrowser": true,
            "canFloatAgents": desktopTarget == "local",
            "canFloatDesks": desktopTarget == "local",
            "floatingDesks": floatingOwner?.floatingDesks ?? floatingDesks,
            "floatingKeys": floatingOwner?.floatingKeys ?? floatingKeys,
            "canCollaborate": true, "canReportBug": true, "canUpdateApp": true,
            "canApprove": ApprovalSigner.available,
            "targets": [["id": "local", "name": "This Mac"]] + desktopHosts.map {
                ["id": $0.target, "name": "Remote — \($0.name)"]
            }
        ]
        if let floatingSession {
            if let desk = floatingDesk { state["floatingDesk"] = ["id": desk.id, "members": desk.members] }
            else { state["floatingSession"] = floatingSession }
            state["floatingPinned"] = UserDefaults.standard.bool(forKey: "floatingPinned." + floatingSession)
        }
        if let launchDraft { state["draft"] = launchDraft }
        if let launchTarget { state["launchTarget"] = launchTarget }
        if let selectedSession { state["selectedSession"] = selectedSession }
        if desktopTarget == "local", canSetUpAgents {
            state["canSetUpAgents"] = true
            if let agentSetupState { state["agentSetup"] = agentSetupState }
        }
        let data = try! JSONSerialization.data(withJSONObject: state)
        return WKUserScript(source: "window.__rubbertermDesktop = \(String(decoding: data, as: UTF8.self));",
                            injectionTime: .atDocumentStart, forMainFrameOnly: true)
    }

    private func configureDesktop(_ config: WKWebViewConfiguration) {
        config.userContentController.addUserScript(desktopScript())
        config.userContentController.add(self, name: "remoteSession")
        config.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "browserPane")
        config.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "agentWindow")
        config.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "deskWindow")
        config.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "windowAppearance")
        config.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "launchRequest")
        config.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "approval")
        config.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "runtimeSetup")
        config.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "appUpdate")
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        // Only the current dashboard's main frame may request a native action.
        let origin = message.frameInfo.securityOrigin
        guard message.webView === web, message.frameInfo.isMainFrame,
              origin.protocol == url.scheme, origin.host == url.host,
              origin.port == url.port,
              let body = message.body as? [String: Any] else { return }
        if body["action"] as? String == "copy-terminal-text" {
            guard Set(body.keys) == ["action", "text"], NSApp.isActive,
                  window?.isKeyWindow == true,
                  let text = body["text"] as? String, text.utf8.count <= 65536 else { return }
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(text, forType: .string)
            return
        }
        if body["action"] as? String == "report-bug" {
            guard Set(body.keys) == ["action"] else { return }
            onReportBug?()
            return
        }
        guard body["action"] as? String == "launch",
              let target = body["target"] as? String,
              target == "local" || target == "add" || desktopHosts.contains(where: { $0.target == target }),
              let draft = body["draft"] as? [String: String],
              Set(draft.keys).isSubset(of: ["agent", "command", "name", "prompt"]),
              draft.values.allSatisfy({ $0.utf8.count <= 16384 }) else { return }
        let sessionKey = body["session_key"] as? String
        if let sessionKey, sessionKey.isEmpty || sessionKey.utf8.count > 200 { return }
        onChooseLaunchTarget?(target, draft, sessionKey)
    }

    func userContentController(_ userContentController: WKUserContentController,
                               didReceive message: WKScriptMessage,
                               replyHandler: @escaping (Any?, String?) -> Void) {
        let origin = message.frameInfo.securityOrigin
        if message.name == "browserPane" {
            guard message.webView === web, message.frameInfo.isMainFrame,
                  origin.protocol == url.scheme, origin.host == url.host, origin.port == url.port,
                  let request = BrowserPaneRequest(message.body) else { replyHandler(nil, "Invalid browser request"); return }
            if request.operation == "disable" {
                browserPane?.disable(); replyHandler(["ok": true], nil); return
            }
            let generation = pageGeneration
            Task { @MainActor [weak self, weak source = message.webView] in
                guard let self else { replyHandler(nil, "Window closed"); return }
                do {
                    guard let check = self.onBrowserAllowed else { throw LaunchDestination.Failure.message("Browser unavailable") }
                    try await check()
                    guard self.pageGeneration == generation, self.web === source else { throw LaunchDestination.Failure.message("Window changed") }
                    let pane = self.ensureBrowserPane()
                    switch request.operation {
                    case "open": if let url = request.url { pane?.open(url, key: request.key, label: request.label) }
                    case "select": pane?.select(key: request.key, label: request.label)
                    case "embed":
                        if let rect = request.rect { pane?.embed(rect: rect, key: request.key, label: request.label) }
                    case "unembed": pane?.unembed()
                    case "toggle": pane?.select(key: request.key, label: request.label); pane?.toggle()
                    case "clear":
                        let alert = NSAlert(); alert.messageText = "Clear browsing data?"
                        alert.informativeText = "This signs you out of browser-pane websites and closes saved browser tabs. Agent sessions stay open."
                        alert.addButton(withTitle: "Clear"); alert.addButton(withTitle: "Cancel")
                        if let host = self.window {
                            let response = await withCheckedContinuation { continuation in alert.beginSheetModal(for: host) { continuation.resume(returning: $0) } }
                            if response == .alertFirstButtonReturn { await pane?.clearData() }
                        }
                    default: break
                    }
                    replyHandler(["ok": true], nil)
                } catch { self.browserPane?.disable(); replyHandler(nil, "Browser pane is unavailable. Check its feature flag.") }
            }
            return
        }
        if message.name == "deskWindow" {
            guard message.webView === web, message.frameInfo.isMainFrame,
                  origin.protocol == url.scheme, origin.host == url.host, origin.port == url.port,
                  desktopTarget == "local", let request = FloatingDeskRequest(message.body),
                  let owner = floatingOwner ?? (floatingSession == nil ? self : nil),
                  floatingSession == nil || floatingDesk?.id == request.id else {
                replyHandler(nil, "Invalid Desk window request"); return
            }
            let generation = pageGeneration
            Task { @MainActor [weak self] in
                guard let self else { replyHandler(nil, "Window closed"); return }
                do {
                    guard let check = owner.onFloatingAllowed else { throw LaunchDestination.Failure.message("Floating windows unavailable") }
                    try await check()
                    guard self.pageGeneration == generation, self.web === message.webView else { throw LaunchDestination.Failure.message("Window changed") }
                    let key = "desk:" + request.id
                    switch request.operation {
                    case "restore":
                        guard self === owner else { throw LaunchDestination.Failure.message("Open the main window") }
                        let ids = owner.restoredDesks ? [] : (UserDefaults.standard.stringArray(forKey: "floatingDeskWindows") ?? []).filter(FloatingDeskRequest.validID)
                        owner.restoredDesks = true
                        replyHandler(["restore": Array(ids.prefix(8))], nil); return
                    case "open":
                        guard self === owner, let members = request.members else { throw LaunchDestination.Failure.message("Open the main window") }
                        try await owner.openFloating(key, desk: (request.id, members))
                    case "focus": owner.floatingWindows[key]?.show()
                    case "dock": await owner.dockFloating(key)
                    case "pin":
                        guard let child = owner.floatingWindows[key] else { throw LaunchDestination.Failure.message("Window unavailable") }
                        child.window?.level = request.pinned ? .floating : .normal
                        UserDefaults.standard.set(request.pinned, forKey: "floatingPinned." + key)
                    case "edit":
                        guard self !== owner, let desk = request.desk,
                              let members = desk["members"] as? [String], members == self.floatingDesk?.members,
                              let writer = owner.web else { throw LaunchDestination.Failure.message("Dock the Desk before changing its agents") }
                        _ = try await writer.callAsyncJavaScript("if (!window.__ducktermUpdateDesk) throw new Error('Main window is loading'); window.__ducktermUpdateDesk(desk); return true;", arguments: ["desk": desk], in: nil, contentWorld: .page)
                    default: break
                    }
                    replyHandler(["ok": true], nil)
                } catch { replyHandler(nil, error.localizedDescription) }
            }
            return
        }
        if message.name == "agentWindow" {
            guard message.webView === web, message.frameInfo.isMainFrame,
                  origin.protocol == url.scheme, origin.host == url.host, origin.port == url.port,
                  desktopTarget == "local", let request = FloatingAgentRequest(message.body),
                  let owner = floatingOwner ?? (floatingSession == nil ? self : nil) else {
                replyHandler(nil, "Invalid agent window request"); return
            }
            let generation = pageGeneration
            Task { @MainActor [weak self] in
                guard let self else { replyHandler(nil, "Window closed"); return }
                do {
                    guard let check = owner.onFloatingAllowed else { throw LaunchDestination.Failure.message("Floating agents unavailable") }
                    if request.operation != "release" { try await check() }
                    guard self.pageGeneration == generation, self.web === message.webView else { throw LaunchDestination.Failure.message("Window changed") }
                    if let own = self.floatingSession, request.key != own { throw LaunchDestination.Failure.message("Choose this window's agent") }
                    switch request.operation {
                    case "release":
                        guard self === owner else { throw LaunchDestination.Failure.message("Open the main window") }
                        for key in Array(owner.floatingWindows.keys) { await owner.dockFloating(key) }
                    case "restore":
                        guard self === owner else { throw LaunchDestination.Failure.message("Open the main window") }
                        if !owner.restoredFloating {
                            owner.restoredFloating = true
                            // The page validates saved identities against loaded host data before opening.
                            let saved = UserDefaults.standard.stringArray(forKey: "floatingAgentWindows") ?? []
                            replyHandler(["restore": Array(saved.filter(FloatingAgentRequest.validKey).prefix(8)), "keys": owner.floatingKeys], nil)
                            return
                        }
                    case "open":
                        guard self === owner else { throw LaunchDestination.Failure.message("Open the main window") }
                        try await owner.openFloating(request.key)
                    case "focus":
                        if let child = owner.floatingWindows[owner.windowKey(for: request.key)], child.window != nil { child.show() }
                    case "dock", "forget":
                        await owner.dockFloating(owner.windowKey(for: request.key), deleted: request.operation == "forget")
                    case "pin":
                        let key = owner.windowKey(for: request.key)
                        guard let child = owner.floatingWindows[key] else { throw LaunchDestination.Failure.message("Window unavailable") }
                        child.window?.level = request.pinned ? .floating : .normal
                        UserDefaults.standard.set(request.pinned, forKey: "floatingPinned." + key)
                    default: break
                    }
                    replyHandler(["keys": owner.floatingKeys], nil)
                } catch { replyHandler(nil, error.localizedDescription) }
            }
            return
        }
        if message.name == "windowAppearance" {
            guard message.webView === web, message.frameInfo.isMainFrame,
                  origin.protocol == url.scheme, origin.host == url.host, origin.port == url.port,
                  let request = DashboardAppearanceRequest(message.body) else {
                replyHandler(nil, "Invalid window appearance request"); return
            }
            glassRequested = request.enabled
            glassTheme = request.theme
            glassTranslucency = request.translucency
            applyWindowAppearance()
            replyHandler(["enabled": material?.glassEnabled == true,
                          "reduceTransparency": NSWorkspace.shared.accessibilityDisplayShouldReduceTransparency], nil)
            return
        }
        if message.name == "appUpdate" {
            guard RuntimeSetupAccess.allows(expected: url, localPort: AppIdentity.localPort,
                  target: desktopTarget, enabled: true, currentWebView: message.webView === web,
                  mainFrame: message.frameInfo.isMainFrame, scheme: origin.protocol, host: origin.host, port: origin.port),
                  let body = message.body as? [String: Any], Set(body.keys) == ["operation"],
                  let operation = body["operation"] as? String,
                  ["status", "check", "install", "cancel"].contains(operation),
                  operation != "install" || (NSApp.isActive && window?.isKeyWindow == true),
                  let handler = onAppUpdateRequest else {
                replyHandler(nil, "Updates are available in the local DuckTerm Mac app."); return
            }
            Task { @MainActor in
                do { replyHandler(try await handler(operation), nil) }
                catch { replyHandler(nil, "The update action could not complete.") }
            }
            return
        }
        if message.name == "runtimeSetup" {
            runtimeSetupRequest(message, origin: origin, replyHandler: replyHandler)
            return
        }
        if message.name == "approval" {
            approvalRequest(message, origin: origin, replyHandler: replyHandler)
            return
        }
        guard message.webView === web, message.frameInfo.isMainFrame,
              origin.protocol == url.scheme, origin.host == url.host, origin.port == url.port,
              let body = message.body as? [String: Any],
              let target = body["target"] as? String,
              target == "local" || desktopHosts.contains(where: { $0.target == target }),
              let operation = body["operation"] as? String,
              ["collaboration-folder", "collaboration-retry", "collaboration-cancel", "collaboration-keep-separately", "collaboration-disconnect", "collaboration-status", "collaboration-move", "collaboration-preview", "collaboration-connect", "session-request", "terminal-open", "terminal-send", "terminal-close", "browse", "branches", "themes", "opencode-options", "launch", "project-mkdir", "project-repositories", "project-preview", "project-transfer", "project-clone", "project-launch", "project-status", "project-pause", "project-preflight", "project-continue"].contains(operation),
              let params = body["params"] as? [String: Any],
              let encoded = try? JSONSerialization.data(withJSONObject: params, options: [.withoutEscapingSlashes]),
              encoded.count <= SessionTransport.envelopeLimit(operation: operation, params: params),
              let handler = onLaunchRequest else {
            replyHandler(nil, "Invalid launch request"); return
        }
        let generation = pageGeneration
        Task { @MainActor in
            do {
                if operation == "terminal-open", let id = params["id"] as? String {
                    let opening = Task { @MainActor in try await handler(target, operation, params) }
                    terminalOpenings[id] = opening
                    defer { terminalOpenings.removeValue(forKey: id) }
                    let result = try await opening.value
                    guard generation == pageGeneration, web === message.webView, !floatingClosing else {
                        _ = try? await handler(target, "terminal-close", ["id": id])
                        throw LaunchDestination.Failure.message("Window changed")
                    }
                    terminalIDs[id] = target
                    replyHandler(result, nil)
                } else {
                    let result = try await handler(target, operation, params)
                    if operation == "terminal-close", let id = params["id"] as? String { terminalIDs.removeValue(forKey: id) }
                    replyHandler(result, nil)
                }
            } catch { replyHandler(nil, error.localizedDescription) }
        }
    }

    private func runtimeSetupRequest(_ message: WKScriptMessage, origin: WKSecurityOrigin,
                                     replyHandler: @escaping (Any?, String?) -> Void) {
        guard RuntimeSetupAccess.allows(expected: url, localPort: AppIdentity.localPort,
              target: desktopTarget, enabled: canSetUpAgents, currentWebView: message.webView === web,
              mainFrame: message.frameInfo.isMainFrame, scheme: origin.protocol, host: origin.host, port: origin.port),
              let body = message.body as? [String: Any], Set(body.keys) == ["operation", "params"],
              let operation = body["operation"] as? String, let params = body["params"] as? [String: Any],
              let data = try? JSONSerialization.data(withJSONObject: body), data.count <= 65536,
              let handler = onRuntimeSetupRequest else {
            replyHandler(nil, "Agent setup is available only in the local DuckTerm app."); return
        }
        let generation = pageGeneration
        Task { @MainActor [weak self, weak source = message.webView] in
            do {
                let result = try await handler(operation, params) { [weak self, weak source] in
                    guard let self, let source else { return false }
                    return self.web === source && self.pageGeneration == generation
                        && self.canSetUpAgents && self.desktopTarget == "local"
                }
                replyHandler(result, nil)
            } catch let error as RuntimeSetupController.Failure {
                replyHandler(nil, error.localizedDescription)
            } catch {
                // Provider output, filesystem paths and credentials must never
                // escape through a native exception string.
                replyHandler(nil, "Agent setup could not finish. Try again or use manual instructions.")
            }
        }
    }

    /// Touch ID approval: hand out the public key, or sign one server challenge.
    /// Only the local dashboard's main frame may ask; the prompt text comes
    /// from the payload the server will check, not from the page.
    private func approvalRequest(_ message: WKScriptMessage, origin: WKSecurityOrigin,
                                 replyHandler: @escaping (Any?, String?) -> Void) {
        guard message.webView === web, message.frameInfo.isMainFrame,
              origin.protocol == url.scheme, origin.host == url.host, origin.port == url.port,
              url.host == "127.0.0.1" || url.host == "localhost",
              let body = message.body as? [String: Any],
              let operation = body["operation"] as? String else {
            replyHandler(nil, "Invalid approval request"); return
        }
        Task { @MainActor in
            do {
                switch operation {
                case "public-key":
                    guard Set(body.keys) == ["operation"] else { throw ApprovalSigner.SignerError.malformed }
                    replyHandler(try ApprovalSigner.publicKey(), nil)
                case "sign":
                    guard Set(body.keys) == ["operation", "payload"],
                          let payload = body["payload"] as? String else { throw ApprovalSigner.SignerError.malformed }
                    replyHandler(try await ApprovalSigner.sign(payload), nil)
                default:
                    replyHandler(nil, "Invalid approval request")
                }
            } catch {
                replyHandler(nil, error.localizedDescription)
            }
        }
    }

    func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
        if webView === web { pageGeneration += 1; onPageReset?() }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        guard webView === web else { return }
        dashboardLoaded = true
        AppDiagnostics.shared.record("Dashboard loaded")
        // A host change carries form text once, never a machine-specific folder.
        launchDraft = nil
        selectedSession = nil
        webView.configuration.userContentController.removeAllUserScripts()
        webView.configuration.userContentController.addUserScript(desktopScript())
    }

    init(url: URL, remoteSettings: RemoteSettingsControls? = nil) {
        self.url = url
        self.remoteSettings = remoteSettings ?? RemoteSettingsControls()
        super.init()
        NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(transparencyChanged),
            name: NSWorkspace.accessibilityDisplayOptionsDidChangeNotification, object: nil)
    }

    deinit { NSWorkspace.shared.notificationCenter.removeObserver(self) }

    private func installMaterial(_ webView: WKWebView, in window: NSWindow) {
        glassRequested = false
        let material = DashboardMaterial(webView: webView)
        self.material = material
        browserPane?.disable(); browserPane = nil
        window.contentView = material
        applyWindowAppearance()
    }

    private func ensureBrowserPane() -> BrowserPaneController? {
        if let browserPane { return browserPane }
        guard let material, let window else { return nil }
        let pane = BrowserPaneController(dashboard: material, profile: AppIdentity.profile?.id ?? "full",
            scope: url.absoluteString, dashboards: { [weak self] in
                guard let self else { return [] }; return [self.url, URL(string: "http://127.0.0.1:\(AppIdentity.localPort)")!]
            }, openDashboard: { [weak self] destination in self?.openBrowserDashboard(destination) },
            allowed: { [weak self] in
                guard let check = self?.onBrowserAllowed else { throw LaunchDestination.Failure.message("Browser unavailable") }; try await check()
            })
        pane.applyTheme(glassTheme)
        browserPane = pane; window.contentView = pane.root
        return pane
    }
    private func openBrowserDashboard(_ destination: URL) {
        guard let window else { return }
        window.makeKeyAndOrderFront(nil)
        guard let target = BrowserPanePolicy.dashboardDestination(destination, dashboard: url) else { return }
        if web?.url != target { web?.load(URLRequest(url: target)) }
        window.makeFirstResponder(web)
    }

    private func applyWindowAppearance() {
        browserPane?.applyTheme(glassTheme)
        material?.apply(enabled: glassRequested, theme: glassTheme,
                        reduceTransparency: NSWorkspace.shared.accessibilityDisplayShouldReduceTransparency,
                        translucency: glassTranslucency)
    }

    @objc private func transparencyChanged() {
        applyWindowAppearance()
        dispatch(name: "desktop-transparency-changed", detail: [:])
    }

    func connect(url: URL, remote: Bool, title: String) {
        pageGeneration += 1
        onPageReset?()
        self.url = url
        dashboardLoaded = false
        web?.stopLoading()
        // Replace the web view to drop old sockets, callbacks and page state.
        // Remote sessions use an ephemeral browser store, never local cookies.
        guard let window else { return }
        let config = WKWebViewConfiguration()
        configureDesktop(config)
        if remote { config.websiteDataStore = .nonPersistent() }
        let replacement = WKWebView(frame: window.contentView?.frame ?? .zero, configuration: config)
        replacement.navigationDelegate = self
        replacement.uiDelegate = self
        self.web = replacement
        installMaterial(replacement, in: window)
        replacement.load(entryRequest())
        window.title = title
    }

    func refreshDesktop() {
        for child in floatingWindows.values {
            child.desktopHosts = desktopHosts
            child.refreshDesktop()
        }
        let script = desktopScript()
        web?.configuration.userContentController.removeAllUserScripts()
        web?.configuration.userContentController.addUserScript(script)
        web?.evaluateJavaScript(script.source + "; window.dispatchEvent(new Event('desktop-targets-changed'));", completionHandler: nil)
    }

    func dispatch(name: String, detail: [String: Any]) {
        if name == "remote-terminal" {
            for child in floatingWindows.values { child.dispatch(name: name, detail: detail) }
        }
        guard let data = try? JSONSerialization.data(withJSONObject: ["name": name, "detail": detail]) else { return }
        evaluate("(() => { const e = \(String(decoding: data, as: UTF8.self)); window.dispatchEvent(new CustomEvent(e.name, {detail:e.detail})); })()")
    }

    func dispatchAndWait(name: String, detail: [String: Any]) async {
        if name == "remote-terminal" {
            for child in floatingWindows.values { await child.dispatchAndWait(name: name, detail: detail) }
        }
        guard let web, let data = try? JSONSerialization.data(withJSONObject: ["name": name, "detail": detail]) else { return }
        let script = "(() => { const e = \(String(decoding: data, as: UTF8.self)); window.dispatchEvent(new CustomEvent(e.name, {detail:e.detail})); })()"
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            web.evaluateJavaScript(script) { _, _ in continuation.resume() }
        }
    }

    @MainActor func dispatchSetupOutput(detail: [String: Any]) async {
        guard let web, let data = try? JSONSerialization.data(withJSONObject: ["name": "runtime-setup", "detail": detail]) else { return }
        let script = "(() => { const e = \(String(decoding: data, as: UTF8.self)); window.dispatchEvent(new CustomEvent(e.name, {detail:e.detail})); })()"
        await RuntimeSetupDelivery.deliver { complete in
            web.evaluateJavaScript(script) { _, _ in complete() }
        }
    }

    func chooseAgentExecutable(_ runtime: RuntimeSetupRuntime) async -> URL? {
        guard let host = sheetHost() else { return nil }
        let panel = NSOpenPanel()
        panel.title = runtime == .claudeCode ? "Choose Claude Code executable" : "Choose Codex executable"
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        panel.treatsFilePackagesAsDirectories = true
        return await withCheckedContinuation { continuation in
            panel.beginSheetModal(for: host) { response in
                continuation.resume(returning: response == .OK ? panel.url : nil)
            }
        }
    }

    func setTitle(_ title: String) { window?.title = title }

    /// Run JS in the dashboard page — the Edit-menu clipboard bridge.
    func evaluate(_ js: String, done: ((Any?) -> Void)? = nil) {
        web?.evaluateJavaScript(js) { result, _ in done?(result) }
    }

    func evaluateInKeyWindow(_ js: String, done: ((Any?) -> Void)? = nil) {
        if let child = floatingWindows.values.first(where: { $0.window?.isKeyWindow == true }) { child.evaluate(js, done: done) }
        else { evaluate(js, done: done) }
    }

    func reportContextPath() async -> String {
        guard let web else { return "/bugreport/context" }
        return await withCheckedContinuation { continuation in
            web.evaluateJavaScript("localStorage.getItem('rd.selectedSession')") { result, _ in
                continuation.resume(returning: BugReportData.contextPath(selectionJSON: result as? String))
            }
        }
    }

    func captureForReport(_ done: @escaping (NSImage?) -> Void) {
        guard let web else { done(nil); return }
        // Capture only our dashboard, before the report UI opens. No desktop capture.
        web.takeSnapshot(with: nil) { image, error in
            if let error { AppDiagnostics.shared.record("Report screenshot failed", code: (error as NSError).code) }
            done(image)
        }
    }


    /// The local dashboard signs in through /login, which sets the owner cookie
    /// and redirects to /. GET / alone is the locked page.
    private func entryRequest() -> URLRequest {
        guard url.port == AppIdentity.localPort, let token = OwnerToken.local(),
              var components = URLComponents(url: url, resolvingAgainstBaseURL: false) else {
            return URLRequest(url: url)
        }
        components.path = "/login"
        components.queryItems = [URLQueryItem(name: "token", value: token)]
        return URLRequest(url: components.url ?? url)
    }

    func show() {
        if let window {
            window.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
            return
        }
        dashboardLoaded = false
        let config = WKWebViewConfiguration()
        configureDesktop(config)
        let web = WKWebView(frame: NSRect(x: 0, y: 0, width: floatingSession == nil || floatingDesk != nil ? 1100 : 720, height: floatingSession == nil || floatingDesk != nil ? 760 : 620), configuration: config)
        if #available(macOS 13.3, *) {
            web.isInspectable = true  // debuggable from Safari's Develop menu
        }
        web.navigationDelegate = self
        // Without a UI delegate, WKWebView silently no-ops window.confirm
        // (returns false) and window.prompt (returns null) — which made the
        // dashboard's delete-folder ✕ and rename prompts dead in the app
        // while working fine in a browser.
        web.uiDelegate = self
        self.web = web
        web.load(entryRequest())

        let win = NSWindow(
            contentRect: web.frame,
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        win.title = AppIdentity.name
        remoteSettings.attach(to: win)
        installMaterial(web, in: win)
        win.center()
        if let key = floatingSession {
            // A floated agent is always an independent OS window, even when
            // macOS prefers tabs or the main dashboard is in full screen.
            win.tabbingMode = .disallowed
            win.tabbingIdentifier = "floatingAgent." + key
            win.collectionBehavior.insert(.fullScreenAuxiliary)
            win.title = "\(floatingDesk == nil ? "Agent" : "Desk") — \(AppIdentity.name)"
            win.minSize = NSSize(width: floatingDesk == nil ? 480 : 800, height: 360)
            win.setFrameAutosaveName("floatingAgent." + key)
            win.level = UserDefaults.standard.bool(forKey: "floatingPinned." + key) ? .floating : .normal
        }
        win.delegate = self
        win.isReleasedWhenClosed = false
        window = win
        if floatingSession != nil {
            titleObservation = web.observe(\.title, options: [.new]) { [weak self] view, _ in
                self?.window?.title = String((view.title ?? "Agent — \(AppIdentity.name)").prefix(200))
            }
        }
        win.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    // The first load races the server the app is itself starting (the window
    // opens immediately; the server takes a few seconds to bind). A failed
    // local load otherwise stays a blank page forever — keep retrying until
    // the server answers.
    func webView(
        _ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!,
        withError error: Error
    ) {
        // A download policy change may cancel navigation after the dashboard
        // loaded. Never reload a working terminal in response to that event.
        guard !dashboardLoaded else { return }
        let failedURL = url
        AppDiagnostics.shared.record("Dashboard connection failed", code: (error as NSError).code)
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.7) { [weak self] in
            guard let self, self.url == failedURL, self.web === webView else { return }
            webView.load(self.entryRequest())
        }
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        // Preserve authenticated artifact downloads without permitting a page
        // outside the current dashboard to navigate the native view.
        if navigationAction.shouldPerformDownload {
            let origin = navigationAction.sourceFrame.securityOrigin
            let trusted = webView === web && navigationAction.sourceFrame.isMainFrame
                && origin.protocol == url.scheme && origin.host == url.host && origin.port == url.port
            decisionHandler(trusted && navigationAction.request.url?.scheme == "blob" ? .download : .cancel)
            return
        }
        guard let destination = navigationAction.request.url else { decisionHandler(.cancel); return }
        if destination.scheme == "mailto" {
            let origin = navigationAction.sourceFrame.securityOrigin
            if webView === web, navigationAction.sourceFrame.isMainFrame,
               origin.protocol == url.scheme, origin.host == url.host, origin.port == url.port,
               navigationAction.navigationType == .linkActivated {
                NSWorkspace.shared.open(destination)
            }
            decisionHandler(.cancel)
            return
        }
        if dashboardAllowsNavigation(to: destination, dashboard: url,
                                     inMainFrame: navigationAction.targetFrame?.isMainFrame ?? true) {
            decisionHandler(.allow)
        } else {
            let origin = navigationAction.sourceFrame.securityOrigin
            if ["https", "http"].contains(destination.scheme ?? ""),
               webView === web,
               dashboardAllowsExternalNavigation(sourceMainFrame: navigationAction.sourceFrame.isMainFrame,
                   sourceScheme: origin.protocol, sourceHost: origin.host, sourcePort: origin.port, dashboard: url) {
                NSWorkspace.shared.open(destination)
            }
            decisionHandler(.cancel)
        }
    }

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        let origin = navigationAction.sourceFrame.securityOrigin
        if let destination = navigationAction.request.url,
           ["https", "http"].contains(destination.scheme ?? ""), webView === web,
           dashboardAllowsExternalNavigation(sourceMainFrame: navigationAction.sourceFrame.isMainFrame,
               sourceScheme: origin.protocol, sourceHost: origin.host, sourcePort: origin.port, dashboard: url) {
            NSWorkspace.shared.open(destination)
        }
        return nil
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        if let key = floatingSession, let owner = floatingOwner, !floatingClosing {
            Task { @MainActor in await owner.dockFloating(key) }
            return false
        }
        return true
    }

    func windowWillClose(_ notification: Notification) {
        onClose?()
        browserPane?.disable(); browserPane = nil
        window = nil  // rebuild fresh next open so it reloads the dashboard
        web = nil
    }

    func webView(
        _ webView: WKWebView, navigationAction: WKNavigationAction,
        didBecome download: WKDownload
    ) {
        download.delegate = artifactDownloads
    }

    @MainActor private func openFloating(_ requestedKey: String, desk: (id: String, members: [String])? = nil) async throws {
        let key = desk == nil ? windowKey(for: requestedKey) : requestedKey
        if let desk, floatingWindows[key] == nil, desk.members.contains(where: { floatingKeys.contains($0) }) {
            throw LaunchDestination.Failure.message("Dock the overlapping agent or Desk before floating this Desk")
        }
        if let child = floatingWindows[key] { if child.window != nil { child.show() }; return }
        guard floatingWindows.count < 8 else { throw LaunchDestination.Failure.message("Up to eight agent windows can be open") }
        let child = DashboardWindow(url: url)
        child.floatingOwner = self
        child.floatingSession = key
        child.floatingDesk = desk
        child.desktopHosts = desktopHosts
        child.onLaunchRequest = onLaunchRequest
        child.onBrowserAllowed = onBrowserAllowed
        child.onReportBug = onReportBug
        floatingWindows[key] = child
        // Flush the main React tree before opening a second native view. Its
        // terminal cleanup runs synchronously in the handoff event listener.
        await broadcastFloating()
        do { try await waitForTerminalRelease() }
        catch {
            floatingWindows.removeValue(forKey: key)
            await broadcastFloating()
            throw error
        }
        guard floatingWindows[key] === child, !child.floatingClosing else { return }
        for opening in terminalOpenings.values { _ = try? await opening.value }
        guard floatingWindows[key] === child, !child.floatingClosing else { return }
        for member in child.floatingDesk?.members ?? [key] { onFloatingRelease?(member) }
        persistFloating()
        child.show()
    }

    @MainActor private func waitForTerminalRelease() async throws {
        guard let web else { return }
        _ = try await web.callAsyncJavaScript("if (!window.__ducktermReleaseTerminals) throw new Error('Update the dashboard'); await window.__ducktermReleaseTerminals(); return true;", arguments: [:], in: nil, contentWorld: .page)
    }

    @MainActor private func closeOwnedTerminals() async {
        pageGeneration += 1
        for opening in terminalOpenings.values { _ = try? await opening.value }
        if let handler = onLaunchRequest {
            for (id, target) in terminalIDs { _ = try? await handler(target, "terminal-close", ["id": id]) }
        }
        terminalIDs.removeAll()
    }

    @MainActor private func dockFloating(_ key: String, deleted: Bool = false) async {
        guard let child = floatingWindows[key], !child.floatingClosing else { return }
        child.floatingClosing = true
        // Dispose local and remote viewers before letting the main window attach.
        await child.dispatchAndWait(name: "floating-agent-closing", detail: [:])
        // A failed disconnect leaves the main placeholder in place until the
        // native sockets and web view are torn down below.
        do { try await child.waitForTerminalRelease() }
        catch {
            child.floatingClosing = false
            child.dispatch(name: "floating-agent-reopen", detail: ["error": "Terminal is still disconnecting. Try Dock again."])
            return
        }
        await child.closeOwnedTerminals()
        for member in child.floatingDesk?.members ?? [key] { onFloatingRelease?(member) }
        child.web?.stopLoading()
        child.web?.configuration.userContentController.removeAllScriptMessageHandlers()
        child.window?.close()
        floatingWindows.removeValue(forKey: key)
        persistFloating()
        refreshDesktop()
        await broadcastFloating(docked: key, deleted: deleted)
        if !deleted { show() }
    }

    private func persistFloating() {
        UserDefaults.standard.set(floatingWindows.filter { $0.value.floatingDesk == nil }.map { $0.key }.sorted(), forKey: "floatingAgentWindows")
        UserDefaults.standard.set(floatingWindows.values.compactMap { $0.floatingDesk?.id }.sorted(), forKey: "floatingDeskWindows")
    }

    private func showArtifactDownloadError(_ error: Error) {
        let alert = NSAlert()
        alert.messageText = "Could not save artifact"
        alert.informativeText = error.localizedDescription
        if let host = sheetHost() { alert.beginSheetModal(for: host) }
    }

    // ── JS dialog panels (WKUIDelegate) — native sheets for alert/confirm/prompt ──

    private func sheetHost() -> NSWindow? {
        window ?? NSApp.mainWindow
    }

    func webView(
        _ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
        initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void
    ) {
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "OK")
        guard let host = sheetHost() else { return completionHandler() }
        alert.beginSheetModal(for: host) { _ in completionHandler() }
    }

    func webView(
        _ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
        initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void
    ) {
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "Cancel")
        guard let host = sheetHost() else { return completionHandler(false) }
        alert.beginSheetModal(for: host) { response in
            completionHandler(response == .alertFirstButtonReturn)
        }
    }

    func webView(
        _ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String,
        defaultText: String?, initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping (String?) -> Void
    ) {
        let alert = NSAlert()
        alert.messageText = prompt
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "Cancel")
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 260, height: 24))
        field.stringValue = defaultText ?? ""
        alert.accessoryView = field
        alert.window.initialFirstResponder = field
        guard let host = sheetHost() else { return completionHandler(nil) }
        alert.beginSheetModal(for: host) { response in
            completionHandler(
                response == .alertFirstButtonReturn ? field.stringValue : nil)
        }
    }
}
