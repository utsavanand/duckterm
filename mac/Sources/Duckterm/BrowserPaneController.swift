import AppKit
import WebKit

/// Clicking anywhere in the enlarged address field starts editing the URL.
@MainActor private final class BrowserAddressBox: NSBox {
    weak var address: NSTextField?
    override func mouseDown(with event: NSEvent) { address?.selectText(nil) }
}

/// A full-window native browser, independent of the authenticated dashboard.
@MainActor final class BrowserPaneController: NSObject, NSTextFieldDelegate, WKNavigationDelegate, WKUIDelegate, NSWindowDelegate {
    let root = NSView()
    private let dashboard: NSView
    private let source = NSTextField(labelWithString: "")
    private let panel = NSView()
    private var dark = true
    private let tabs = NSStackView()
    private let content = NSView()
    private let address = NSTextField()
    private let status = NSTextField(labelWithString: "")
    private let local = NSTextField(labelWithString: "")
    private var embeddedRect: CGRect?
    private let returnButton = NSButton()
    private let back = NSButton(), forward = NSButton(), reload = NSButton()
    private let blank = NSTextField(labelWithString: "Enter a web address")
    private let profile: String
    private let defaults: UserDefaults
    private let dashboards: () -> [URL]
    private let openDashboard: (URL) -> Void
    private let allowed: () async throws -> Void
    private var state = BrowserPaneState()
    private var key = "", label = "Dashboard", scope: String
    private var views: [String: WKWebView] = [:]
    private var observations: [String: [NSKeyValueObservation]] = [:]
    private var popup: NSWindow?
    private var monitor: Any?
    private var enabled = true
    private var didSelect = false
    private weak var dashboardResponder: NSResponder?
    private static let controllers = NSHashTable<BrowserPaneController>.weakObjects()
    private var storageKey: String { "browserPane.v1.\(profile).\(scope).\(key)" }
    static var handlesEditMenu: Bool {
        guard let window = NSApp.keyWindow, let responder = window.firstResponder else { return false }
        return controllers.allObjects.contains { pane in
            guard pane.enabled, pane.panel.window === window else { return false }
            return pane.address.currentEditor() === responder || (responder as? NSView)?.isDescendant(of: pane.panel) == true
        }
    }
    private var current: WKWebView? { state.selected.flatMap { views[$0] } }
    private func isVisibleCurrentPage(_ page: WKWebView) -> Bool {
        enabled && !panel.isHidden && (state.visible || popup?.isVisible == true) && page === current
    }

    init(dashboard: NSView, profile: String, scope: String, defaults: UserDefaults = .standard,
         dashboards: @escaping () -> [URL], openDashboard: @escaping (URL) -> Void,
         allowed: @escaping () async throws -> Void) {
        self.dashboard = dashboard
        self.profile = profile; self.scope = scope; self.defaults = defaults
        self.dashboards = dashboards; self.openDashboard = openDashboard; self.allowed = allowed
        super.init()
        Self.controllers.add(self)
        root.frame = dashboard.frame; root.autoresizingMask = [.width, .height]
        dashboard.frame = root.bounds; dashboard.autoresizingMask = [.width, .height]
        panel.frame = root.bounds; panel.autoresizingMask = [.width, .height]
        root.addSubview(dashboard); root.addSubview(panel)
        buildPanel(); panel.isHidden = true
        monitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
            guard let self, self.enabled, event.window === self.root.window || event.window === self.popup,
                  event.modifierFlags.contains(.command) else { return event }
            let char = event.charactersIgnoringModifiers?.lowercased()
            if char == "b", event.modifierFlags.contains(.shift) { self.authorize { self.toggle() }; return nil }
            guard self.state.visible || self.popup != nil else { return event }
            if self.embeddedRect != nil && !Self.handlesEditMenu { return event }
            switch char {
            case "t": self.authorize { self.newTab() }; return nil
            case "w": self.closeSelected(); return nil
            case "l": self.address.window?.makeFirstResponder(self.address); return nil
            case "r": self.current?.reload(); return nil
            case "\r": self.external(); return nil
            default: return event
            }
        }
    }
    deinit { if let monitor { NSEvent.removeMonitor(monitor) } }

    private func icon(_ symbol: String, _ title: String, _ action: Selector) -> NSButton {
        let b = NSButton(image: NSImage(systemSymbolName: symbol, accessibilityDescription: title) ?? NSImage(), target: self, action: action)
        b.isBordered = false; b.toolTip = title; b.setAccessibilityLabel(title)
        b.widthAnchor.constraint(equalToConstant: 28).isActive = true
        b.heightAnchor.constraint(equalToConstant: 28).isActive = true
        return b
    }
    private func buildPanel() {
        tabs.orientation = .horizontal; tabs.spacing = 2; tabs.edgeInsets = NSEdgeInsets(top: 2, left: 4, bottom: 2, right: 4)
        let scroller = NSScrollView(); scroller.documentView = tabs
        scroller.hasHorizontalScroller = true; scroller.autohidesScrollers = true; scroller.drawsBackground = false
        tabs.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([tabs.leadingAnchor.constraint(equalTo: scroller.contentView.leadingAnchor), tabs.topAnchor.constraint(equalTo: scroller.contentView.topAnchor), tabs.heightAnchor.constraint(equalToConstant: 32)])
        source.font = .systemFont(ofSize: 12); source.textColor = .secondaryLabelColor
        source.lineBreakMode = .byTruncatingTail
        source.setContentHuggingPriority(.required, for: .horizontal)
        let tabRow = NSStackView(views: [scroller, source]); tabRow.orientation = .horizontal
        tabRow.spacing = 12; tabRow.edgeInsets = NSEdgeInsets(top: 0, left: 8, bottom: 0, right: 16)
        source.widthAnchor.constraint(lessThanOrEqualToConstant: 160).isActive = true
        let bar = NSStackView(); bar.orientation = .horizontal; bar.spacing = 6
        bar.edgeInsets = NSEdgeInsets(top: 10, left: 12, bottom: 10, right: 12)
        returnButton.title = "Back to session"; returnButton.target = self; returnButton.action = #selector(returnToSession)
        returnButton.image = NSImage(systemSymbolName: "arrow.left", accessibilityDescription: nil)
        returnButton.imagePosition = .imageLeading; returnButton.isBordered = false
        returnButton.font = .systemFont(ofSize: 12); returnButton.toolTip = "Back to session (⌘⇧B)"
        returnButton.setAccessibilityLabel("Back to session")
        returnButton.heightAnchor.constraint(equalToConstant: 36).isActive = true
        bar.addArrangedSubview(returnButton)
        for (b, symbol, title, action) in [(back,"chevron.left","Back",#selector(goBack)),(forward,"chevron.right","Forward",#selector(goForward)),(reload,"arrow.clockwise","Reload",#selector(refresh))] {
            b.image = NSImage(systemSymbolName: symbol, accessibilityDescription: title); b.isBordered = false
            b.target = self; b.action = action; b.toolTip = title; b.setAccessibilityLabel(title)
            b.widthAnchor.constraint(equalToConstant: 24).isActive = true; bar.addArrangedSubview(b)
        }
        local.font = .monospacedSystemFont(ofSize: 9, weight: .medium); local.textColor = .secondaryLabelColor
        local.setContentHuggingPriority(.required, for: .horizontal)
        address.isBezeled = false; address.drawsBackground = false
        address.textColor = .labelColor; address.focusRingType = .none
        address.font = .monospacedSystemFont(ofSize: 13, weight: .regular); address.placeholderString = "https://…"
        address.delegate = self; address.target = self; address.action = #selector(navigateAddress)
        address.setAccessibilityLabel("Browser address"); address.setContentHuggingPriority(.defaultLow, for: .horizontal)
        address.lineBreakMode = .byTruncatingMiddle
        let field = BrowserAddressBox(); field.address = address; field.boxType = .custom; field.borderWidth = 1
        field.borderColor = .separatorColor; field.fillColor = .controlBackgroundColor
        field.contentViewMargins = NSSize(width: 10, height: 0)
        let fieldContent = NSStackView(views: [local, address]); fieldContent.orientation = .horizontal; fieldContent.spacing = 8
        field.contentView?.addSubview(fieldContent); fieldContent.translatesAutoresizingMaskIntoConstraints = false
        if let interior = field.contentView {
            NSLayoutConstraint.activate([fieldContent.leadingAnchor.constraint(equalTo: interior.leadingAnchor),
                fieldContent.trailingAnchor.constraint(equalTo: interior.trailingAnchor), fieldContent.centerYAnchor.constraint(equalTo: interior.centerYAnchor)])
        }
        field.heightAnchor.constraint(equalToConstant: 38).isActive = true
        field.setContentHuggingPriority(.defaultLow, for: .horizontal)
        bar.addArrangedSubview(field)
        bar.addArrangedSubview(icon("arrow.up.forward.square", "Open in default browser (⌘Return)", #selector(external)))
        bar.addArrangedSubview(icon("macwindow.on.rectangle", "Pop out or dock browser", #selector(popOut)))
        blank.font = .systemFont(ofSize: 13); blank.textColor = .secondaryLabelColor
        content.addSubview(blank); blank.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([blank.centerXAnchor.constraint(equalTo: content.centerXAnchor), blank.centerYAnchor.constraint(equalTo: content.centerYAnchor)])
        status.font = .systemFont(ofSize: 11); status.textColor = .secondaryLabelColor; status.lineBreakMode = .byTruncatingTail
        let stack = NSStackView(views: [bar, tabRow, content, status]); stack.orientation = .vertical; stack.spacing = 0; stack.alignment = .width
        panel.addSubview(stack); stack.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([stack.leadingAnchor.constraint(equalTo: panel.leadingAnchor),stack.trailingAnchor.constraint(equalTo: panel.trailingAnchor),stack.topAnchor.constraint(equalTo: panel.topAnchor),stack.bottomAnchor.constraint(equalTo: panel.bottomAnchor),tabRow.heightAnchor.constraint(equalToConstant: 42),bar.heightAnchor.constraint(equalToConstant: 58),status.heightAnchor.constraint(equalToConstant: 22)])
    }
    func applyTheme(_ theme: String) {
        dark = theme == "dark"
        panel.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
        panel.wantsLayer = true
        panel.layer?.backgroundColor = NSColor(calibratedWhite: dark ? 0.065 : 0.97, alpha: 1).cgColor
        popup?.appearance = panel.appearance
        // Changing the dashboard theme must also refresh retained browser tabs,
        // without detaching their page or disturbing the address editor.
        for (index, tab) in state.tabs.enumerated() {
            guard let button = tabs.arrangedSubviews.dropFirst(index * 2).first as? NSButton else { continue }
            button.layer?.backgroundColor = tab.id == state.selected ? NSColor(calibratedWhite: dark ? 0.16 : 0.88, alpha: 1).cgColor : NSColor.clear.cgColor
        }
    }
    func select(key: String, label: String) {
        let wasEnabled = enabled; enabled = true
        guard !didSelect || self.key != key else {
            let renamed = self.label != label
            self.label = label.isEmpty ? "Dashboard" : label
            if !wasEnabled || renamed { render() }; return
        }
        save(); didSelect = true; self.key = key; self.label = label.isEmpty ? "Dashboard" : label
        state = defaults.data(forKey: storageKey).flatMap { try? JSONDecoder().decode(BrowserPaneState.self, from: $0) } ?? BrowserPaneState()
        state.tabs = Array(state.tabs.filter { $0.url == nil || BrowserPanePolicy.webURL($0.url!) != nil }.prefix(32))
        if !state.tabs.contains(where: { $0.id == state.selected }) { state.selected = state.tabs.first?.id }
        if !state.width.isFinite { state.width = 480 }
        render()
    }
    func embed(rect: CGRect, key: String, label: String) {
        let entering = embeddedRect == nil
        embeddedRect = rect
        select(key: key, label: label)
        state.visible = true
        if state.tabs.isEmpty { state.open(nil) }
        if entering || panel.isHidden { render() } else { layoutPanel() }
    }
    func unembed() {
        guard embeddedRect != nil else { return }
        embeddedRect = nil; state.visible = false; render()
    }
    private func layoutPanel() {
        guard popup == nil else { return }
        if let rect = embeddedRect {
            panel.autoresizingMask = []
            panel.frame = NSRect(x: rect.minX, y: max(0, root.bounds.height - rect.maxY), width: rect.width, height: rect.height).intersection(root.bounds)
        } else { panel.autoresizingMask = [.width, .height]; panel.frame = root.bounds }
    }
    func open(_ url: URL, key: String, label: String) {
        select(key: key, label: label)
        if BrowserPanePolicy.isDashboard(url, dashboards: dashboards()) { returnToSession(); openDashboard(url); return }
        state.open(url); render(); save()
    }
    func toggle() {
        if embeddedRect != nil { address.window?.makeFirstResponder(address); return }
        if state.visible || popup != nil { returnToSession(); return }
        enabled = true; state.visible = true
        if state.tabs.isEmpty { state.open(nil) }; render(); save()
    }
    func disable() {
        enabled = false; popup?.close(); popup = nil; panel.isHidden = true
        views.values.forEach { $0.stopLoading(); $0.removeFromSuperview() }; views.removeAll(); observations.removeAll()
        dashboard.isHidden = false
    }
    func clearData() async {
        // Stop all pages first so a running page cannot immediately recreate cookies.
        let keys = defaults.dictionaryRepresentation().keys.filter { $0.hasPrefix("browserPane.v1.\(profile).") }
        let peers = Self.controllers.allObjects.filter { $0.profile == profile }
        peers.forEach { $0.disable(); $0.state = BrowserPaneState() }
        keys.forEach { defaults.removeObject(forKey: $0) }
        let store = BrowserPaneStorage.store(profile: profile)
        await store.removeData(ofTypes: WKWebsiteDataStore.allWebsiteDataTypes(), modifiedSince: .distantPast)
        peers.forEach { $0.enabled = true; $0.render() }
    }
    private func save() { if didSelect, let data = try? JSONEncoder().encode(state) { defaults.set(data, forKey: storageKey) } }
    private func authorize(_ action: @escaping () -> Void) {
        Task { @MainActor [weak self] in
            guard let self else { return }
            do { try await self.allowed(); action() }
            catch { self.disable() }
        }
    }
    private func render() {
        popup?.title = "Browser — \(label)"
        source.stringValue = label; source.toolTip = "Tabs opened by " + label
        let showingBrowser = enabled && state.visible && popup == nil
        if showingBrowser && !dashboard.isHidden { dashboardResponder = root.window?.firstResponder }
        dashboard.isHidden = showingBrowser && embeddedRect == nil
        panel.isHidden = popup == nil && (!enabled || !state.visible)
        returnButton.isHidden = embeddedRect != nil
        layoutPanel()
        tabs.arrangedSubviews.forEach { tabs.removeArrangedSubview($0); $0.removeFromSuperview() }
        for (index, tab) in state.tabs.enumerated() {
            let button = NSButton(title: String(tab.title.prefix(40)), target: self, action: #selector(selectTab(_:)))
            button.tag = index; button.isBordered = false; button.font = .systemFont(ofSize: 12)
            button.cell?.lineBreakMode = .byTruncatingTail
            NSLayoutConstraint.activate([button.heightAnchor.constraint(equalToConstant: 32),
                button.widthAnchor.constraint(greaterThanOrEqualToConstant: 140), button.widthAnchor.constraint(lessThanOrEqualToConstant: 260)])
            button.contentTintColor = tab.id == state.selected ? .labelColor : .secondaryLabelColor
            button.wantsLayer = true
            button.layer?.backgroundColor = tab.id == state.selected ? NSColor(calibratedWhite: dark ? 0.16 : 0.88, alpha: 1).cgColor : NSColor.clear.cgColor
            button.toolTip = "\(label) — \(tab.url ?? "New tab")"; tabs.addArrangedSubview(button)
            let close = icon("xmark", "Close \(tab.title)", #selector(closeTab(_:))); close.tag = index; tabs.addArrangedSubview(close)
        }
        tabs.addArrangedSubview(icon("plus", "New tab (⌘T)", #selector(newTab)))
        for view in views.values { view.removeFromSuperview() }
        guard let selected = state.tabs.first(where: { $0.id == state.selected }) else { blank.isHidden = false; updateBar(); return }
        if selected.url == nil && views[selected.id] == nil { blank.isHidden = false; updateBar(); address.window?.makeFirstResponder(address); return }
        blank.isHidden = true
        let view: WKWebView
        if let existing = views[selected.id] { view = existing }
        else {
            if views.count >= 64, let evict = views.keys.first(where: { id in !state.tabs.contains(where: { $0.id == id }) }) { views[evict]?.stopLoading(); views.removeValue(forKey: evict); observations.removeValue(forKey: evict) }
            view = WKWebView(frame: content.bounds, configuration: BrowserPaneStorage.configuration(profile: profile))
            view.navigationDelegate = self; view.uiDelegate = self; views[selected.id] = view
            observe(view, id: selected.id)
            if let raw = selected.url, let url = BrowserPanePolicy.webURL(raw) {
                if BrowserPanePolicy.isDashboard(url, dashboards: dashboards()) { status.stringValue = "Open this address in the dashboard" }
                else { view.load(URLRequest(url: url)) }
            }
        }
        view.frame = content.bounds; view.autoresizingMask = [.width, .height]; content.addSubview(view); updateBar()
    }
    private func observe(_ view: WKWebView, id: String) {
        observations[id] = [
            view.observe(\.title) { [weak self] _, _ in Task { @MainActor in self?.updateCurrent() } },
            view.observe(\.url) { [weak self] _, _ in Task { @MainActor in self?.updateCurrent() } },
            view.observe(\.canGoBack) { [weak self] _, _ in Task { @MainActor in self?.updateBar() } },
            view.observe(\.canGoForward) { [weak self] _, _ in Task { @MainActor in self?.updateBar() } }
        ]
    }
    private func updateCurrent() {
        guard let view = current, let index = state.tabs.firstIndex(where: { $0.id == state.selected }) else { return }
        if let url = view.url, BrowserPanePolicy.webURL(url.absoluteString) != nil, !BrowserPanePolicy.isDashboard(url, dashboards: dashboards()) { state.tabs[index].url = url.absoluteString }
        if let title = view.title, !title.isEmpty { state.tabs[index].title = String(title.prefix(200)) }
        // Update only labels; reattaching a page here would steal focus during navigation.
        if let button = tabs.arrangedSubviews.dropFirst(index * 2).first as? NSButton { button.title = String(state.tabs[index].title.prefix(40)) }
        updateBar(); save()
    }
    private func updateBar() {
        back.isEnabled = current?.canGoBack ?? false; forward.isEnabled = current?.canGoForward ?? false
        if address.currentEditor() == nil { address.stringValue = current?.url?.absoluteString ?? state.tabs.first(where: { $0.id == state.selected })?.url ?? "" }
        local.stringValue = "LOCAL"
        local.isHidden = !["localhost", "127.0.0.1", "::1", "[::1]"].contains(current?.url?.host ?? "")
        status.stringValue = ""
        if #unavailable(macOS 14.0) { status.stringValue = "Sign-ins last until this app quits on macOS 13" }
    }
    @objc private func selectTab(_ sender: NSButton) { guard state.tabs.indices.contains(sender.tag) else { return }; state.selected = state.tabs[sender.tag].id; render(); save() }
    @objc private func closeTab(_ sender: NSButton) { guard state.tabs.indices.contains(sender.tag) else { return }; close(state.tabs[sender.tag].id) }
    private func closeSelected() { if let id = state.selected { close(id) } }
    private func close(_ id: String) { views[id]?.stopLoading(); views.removeValue(forKey: id); observations.removeValue(forKey: id); state.close(id); render(); save() }
    @objc private func newTab() { state.open(nil); render(); save() }
    @objc func returnToSession() {
        popup?.close(); state.visible = false; render(); save()
        root.window?.makeKeyAndOrderFront(nil)
        root.window?.makeFirstResponder(dashboardResponder ?? dashboard)
    }
    @objc private func goBack() { current?.goBack() }
    @objc private func goForward() { current?.goForward() }
    @objc private func refresh() { current?.reload() }
    @objc private func external() { if let raw = current?.url?.absoluteString ?? state.tabs.first(where: { $0.id == state.selected })?.url, let url = BrowserPanePolicy.webURL(raw) { NSWorkspace.shared.open(url) } }
    @objc private func navigateAddress() {
        let raw = address.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let url = BrowserPanePolicy.webURL(raw.contains("://") ? raw : "https://" + raw) else { status.stringValue = "Enter an http or https address"; return }
        if BrowserPanePolicy.isDashboard(url, dashboards: dashboards()) { returnToSession(); openDashboard(url); return }
        authorize { [self] in
            if let existing = state.tabs.first(where: { $0.url == url.absoluteString }) { state.selected = existing.id; render() }
            else if let index = state.tabs.firstIndex(where: { $0.id == state.selected }) {
                state.tabs[index].url = url.absoluteString
                if let current { current.load(URLRequest(url: url)) } else { render() }
            } else { state.open(url); render() }
            save()
        }
    }
    @objc private func popOut() {
        if let popup { popup.close(); return }
        panel.removeFromSuperview()
        let win = NSWindow(contentRect: NSRect(x: 0, y: 0, width: max(720, state.width), height: 700), styleMask: [.titled,.closable,.miniaturizable,.resizable], backing: .buffered, defer: false)
        win.appearance = panel.appearance
        win.title = "Browser — \(label)"; win.tabbingMode = .disallowed; win.isReleasedWhenClosed = false
        win.minSize = NSSize(width: 640, height: 300); win.delegate = self; win.contentView = panel
        panel.isHidden = false; popup = win; dashboard.isHidden = false; win.center(); win.makeKeyAndOrderFront(nil)
    }
    func windowWillClose(_ notification: Notification) {
        guard notification.object as? NSWindow === popup else { return }
        popup?.contentView = nil; popup = nil; root.addSubview(panel); panel.autoresizingMask = [.width, .height]; state.visible = enabled; render(); save()
    }
    func windowDidResize(_ notification: Notification) {
        if notification.object as? NSWindow === popup { state.width = Double(panel.frame.width); save() }
    }
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard enabled, let url = action.request.url else { decisionHandler(.cancel); return }
        if url.absoluteString == "about:blank" { decisionHandler(.allow); return }
        guard BrowserPanePolicy.webURL(url.absoluteString) != nil else { decisionHandler(.cancel); return }
        if BrowserPanePolicy.isDashboard(url, dashboards: dashboards()) {
            decisionHandler(.cancel)
            // Retained tabs keep running after Back to session or a tab/session
            // switch. Only the page the user is viewing may change app navigation.
            if isVisibleCurrentPage(webView), action.targetFrame?.isMainFrame != false {
                returnToSession(); openDashboard(url)
            }
            return
        }
        if action.modifierFlags.contains(.command), action.navigationType == .linkActivated { NSWorkspace.shared.open(url); decisionHandler(.cancel); return }
        decisionHandler(action.shouldPerformDownload ? .download : .allow)
    }
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        guard isVisibleCurrentPage(webView), state.tabs.count < 32,
              let url = action.request.url, url.absoluteString == "about:blank" || BrowserPanePolicy.webURL(url.absoluteString) != nil else { return nil }
        if BrowserPanePolicy.isDashboard(url, dashboards: dashboards()) { returnToSession(); openDashboard(url); return nil }
        // WebKit's configuration preserves window.opener for sign-in flows. The
        // source is one of our isolated pages; never copy a dashboard config.
        configuration.userContentController = WKUserContentController()
        configuration.websiteDataStore = BrowserPaneStorage.store(profile: profile)
        configuration.preferences.javaScriptCanOpenWindowsAutomatically = false
        let page = WKWebView(frame: content.bounds, configuration: configuration)
        page.navigationDelegate = self; page.uiDelegate = self
        let tab = BrowserPaneTab(url: url.absoluteString == "about:blank" ? nil : url.absoluteString, title: url.host ?? "New tab")
        state.tabs.append(tab); state.selected = tab.id; state.visible = true
        views[tab.id] = page; observe(page, id: tab.id); render(); save()
        return page
    }
    func webViewDidClose(_ webView: WKWebView) {
        if let id = views.first(where: { $0.value === webView })?.key { close(id) }
    }
    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        guard webView === current, (error as NSError).code != NSURLErrorCancelled else { return }
        status.stringValue = "Page could not load. Check the address or open it in your browser."
    }
}
