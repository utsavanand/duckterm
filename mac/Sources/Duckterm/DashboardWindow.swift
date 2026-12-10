import AppKit
import WebKit

/// A single window hosting the dashboard in a WKWebView. Reused across opens —
/// clicking the menu item brings the existing window forward rather than
/// spawning duplicates.
final class DashboardWindow: NSObject, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler, WKScriptMessageHandlerWithReply {
    private var window: NSWindow?
    private let remoteSettings: RemoteSettingsControls
    private var web: WKWebView?
    private var dashboardLoaded = false
    private var material: DashboardMaterial?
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
    var onEditionSwitch: ((String) async throws -> Any)?
    var canSetUpAgents = false
    var agentSetupState: [String: Any]?
    private var pageGeneration = 0

    private func desktopScript() -> WKUserScript {
        var state: [String: Any] = [
            "currentTarget": desktopTarget,
            "testBuild": AppIdentity.isTest,
            "canSetWindowAppearance": true,
            "canCollaborate": true, "canReportBug": true, "canUpdateApp": true,
            "canSwitchEdition": AppIdentity.profile?.isCanonicalFull == true,
            "canApprove": ApprovalSigner.available,
            "targets": [["id": "local", "name": "This Mac"]] + desktopHosts.map {
                ["id": $0.target, "name": "Remote — \($0.name)"]
            }
        ]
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
        config.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "windowAppearance")
        config.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "launchRequest")
        config.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "approval")
        config.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "runtimeSetup")
        config.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "appUpdate")
        config.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "editionSwitch")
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
        if message.name == "editionSwitch" {
            guard RuntimeSetupAccess.allows(expected: url, localPort: AppIdentity.localPort,
                  target: desktopTarget, enabled: AppIdentity.profile?.isCanonicalFull == true,
                  currentWebView: message.webView === web, mainFrame: message.frameInfo.isMainFrame,
                  scheme: origin.protocol, host: origin.host, port: origin.port),
                  NSApp.isActive, window?.isKeyWindow == true,
                  let body = message.body as? [String: Any], Set(body.keys) == ["id"],
                  let id = body["id"] as? String, ["code", "full"].contains(id),
                  let handler = onEditionSwitch else {
                replyHandler(nil, "Edition switching is available in the local Mac app."); return
            }
            Task { @MainActor in
                do { replyHandler(try await handler(id), nil) }
                catch { replyHandler(nil, error.localizedDescription) }
            }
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
        Task { @MainActor in
            do { replyHandler(try await handler(target, operation, params), nil) }
            catch { replyHandler(nil, error.localizedDescription) }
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
        window.contentView = material
        applyWindowAppearance()
    }

    private func applyWindowAppearance() {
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
        let script = desktopScript()
        web?.configuration.userContentController.removeAllUserScripts()
        web?.configuration.userContentController.addUserScript(script)
        web?.evaluateJavaScript(script.source + "; window.dispatchEvent(new Event('desktop-targets-changed'));", completionHandler: nil)
    }

    func dispatch(name: String, detail: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: ["name": name, "detail": detail]) else { return }
        evaluate("(() => { const e = \(String(decoding: data, as: UTF8.self)); window.dispatchEvent(new CustomEvent(e.name, {detail:e.detail})); })()")
    }

    func dispatchAndWait(name: String, detail: [String: Any]) async {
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
        let web = WKWebView(frame: NSRect(x: 0, y: 0, width: 1100, height: 760), configuration: config)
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
        win.delegate = self
        win.isReleasedWhenClosed = false
        window = win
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

    func windowWillClose(_ notification: Notification) {
        onClose?()
        window = nil  // rebuild fresh next open so it reloads the dashboard
        web = nil
    }

    func webView(
        _ webView: WKWebView, navigationAction: WKNavigationAction,
        didBecome download: WKDownload
    ) {
        download.delegate = artifactDownloads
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
