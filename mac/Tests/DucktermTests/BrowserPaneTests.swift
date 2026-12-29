import AppKit
import XCTest
import WebKit
@testable import Duckterm

final class BrowserPaneTests: XCTestCase {
    func testOnlyWebAddressesAndBoundedBridgeRequests() {
        for value in ["javascript:alert(1)", "file:///tmp/test", "data:text/html,hi", "https://user:secret@example.com", "https://example.com\n", "http://", String(repeating: "a", count: 8193)] {
            XCTAssertNil(BrowserPanePolicy.webURL(value), value)
        }
        XCTAssertNotNil(BrowserPaneRequest(["operation":"open", "key":"agent-a", "label":"Agent A", "url":"http://localhost:3000/a"]))
        XCTAssertNil(BrowserPaneRequest(["operation":"open", "key":"agent-a", "label":"Agent A", "url":"file:///tmp/a"]))
        XCTAssertNil(BrowserPaneRequest(["operation":"select", "key":"../agent", "label":"A"]))
        XCTAssertNil(BrowserPaneRequest(["operation":"clear", "key":"", "label":"", "ownerToken":"secret"]))
        XCTAssertNil(BrowserPaneRequest(["operation":"select", "key":"agent", "label":"A", "url":"https://example.com"]))
    }
    func testDashboardAliasesAndPorts() {
        let dashboard = URL(string:"http://127.0.0.1:4366")!
        for value in ["http://localhost:4366/path", "https://127.0.0.1:4366/", "http://[::1]:4366/"] {
            XCTAssertTrue(BrowserPanePolicy.isDashboard(URL(string:value)!, dashboards:[dashboard]))
        }
        XCTAssertFalse(BrowserPanePolicy.isDashboard(URL(string:"http://localhost:3000")!, dashboards:[dashboard]))
        XCTAssertFalse(BrowserPanePolicy.isDashboard(URL(string:"https://example.com")!, dashboards:[dashboard]))
    }
    func testWebsitesCanReturnOnlyToTheDashboardSPA() {
        let base = URL(string: "http://127.0.0.1:4366")!
        XCTAssertEqual(BrowserPanePolicy.dashboardDestination(URL(string: "http://localhost:4366/#sessions")!, dashboard: base)?.absoluteString, "http://127.0.0.1:4366/#sessions")
        for raw in ["http://localhost:4366/login?token=foreign", "http://127.0.0.1:4366/api/action?command=foreign#payload", "http://localhost:4366/?token=foreign"] {
            XCTAssertEqual(BrowserPanePolicy.dashboardDestination(URL(string: raw)!, dashboard: base)?.absoluteString, "http://127.0.0.1:4366/")
        }
        XCTAssertNil(BrowserPanePolicy.dashboardDestination(URL(string: "https://example.com")!, dashboard: base))
    }
    func testDedupeBlankTabsCloseAndRestore() throws {
        var state = BrowserPaneState()
        let url = URL(string:"http://localhost:3000/#preview")!
        state.open(url); let first = state.selected
        state.open(url); XCTAssertEqual(state.tabs.count,1); XCTAssertEqual(first,state.selected)
        state.open(nil); state.open(nil); XCTAssertEqual(state.tabs.count,3)
        state.close(state.selected!); XCTAssertEqual(state.tabs.count,2)
        state.width = 530
        let restored = try JSONDecoder().decode(BrowserPaneState.self, from: JSONEncoder().encode(state))
        XCTAssertEqual(restored.tabs,state.tabs); XCTAssertEqual(restored.width,530)
        for _ in 0..<100 { state.open(nil) }; XCTAssertEqual(state.tabs.count,32)
    }
    @MainActor func testConfigurationHasNoDashboardScriptsHandlersOrSharedCookies() async throws {
        let profile = "browser-test-" + UUID().uuidString
        let config = BrowserPaneStorage.configuration(profile: profile)
        XCTAssertFalse(config.preferences.javaScriptCanOpenWindowsAutomatically)
        XCTAssertEqual(config.userContentController.userScripts.count,0)
        XCTAssertFalse(config.websiteDataStore === WKWebsiteDataStore.default())
        if #available(macOS 14.0, *) {
            XCTAssertEqual(config.websiteDataStore.identifier, BrowserPanePolicy.storeIdentifier(profile:profile))
            XCTAssertNotEqual(config.websiteDataStore.identifier, BrowserPanePolicy.storeIdentifier(profile:"test-code"))
            XCTAssertNotEqual(config.websiteDataStore.identifier, WKWebsiteDataStore.default().identifier)
        } else { XCTAssertFalse(config.websiteDataStore.isPersistent) }
        var web: WKWebView? = WKWebView(frame:.zero, configuration:config)
        // An empty WKWebView already has an isolated JS context; no network needed.
        let result = try await web!.evaluateJavaScript("JSON.stringify({handlers:Object.keys(window.webkit?.messageHandlers || {}), bridge:typeof window.__rubbertermDesktop, token:typeof window.__ducktermToken})") as? String
        XCTAssertEqual(result,"{\"handlers\":[],\"bridge\":\"undefined\",\"token\":\"undefined\"}")
        let cookie = HTTPCookie(properties:[.domain:"browser-pane-test.invalid",.path:"/",.name:"fixture",.value:"isolated"])!
        await config.websiteDataStore.httpCookieStore.setCookie(cookie)
        let browserCookies = await config.websiteDataStore.httpCookieStore.allCookies()
        let dashboardCookies = await WKWebsiteDataStore.default().httpCookieStore.allCookies()
        XCTAssertTrue(browserCookies.contains { $0.name == "fixture" && $0.domain == cookie.domain })
        XCTAssertFalse(dashboardCookies.contains { $0.name == "fixture" && $0.domain == cookie.domain })
        await config.websiteDataStore.removeData(ofTypes:WKWebsiteDataStore.allWebsiteDataTypes(),modifiedSince:.distantPast)
        web = nil
        if #available(macOS 14.0, *) { try? await WKWebsiteDataStore.remove(forIdentifier:BrowserPanePolicy.storeIdentifier(profile:profile)) }
    }
    @MainActor func testSessionRestorationAndClearAcrossWindows() async throws {
        _ = NSApplication.shared
        let profile = "browser-test-" + UUID().uuidString
        let defaults = UserDefaults(suiteName: profile)!
        defer { defaults.removePersistentDomain(forName: profile) }
        let dashboard = URL(string: "http://127.0.0.1:4366")!
        func controller() -> BrowserPaneController {
            BrowserPaneController(dashboard: NSView(frame: NSRect(x: 0, y: 0, width: 1200, height: 800)),
                profile: profile, scope: "test", defaults: defaults, dashboards: { [dashboard] },
                openDashboard: { _ in }, allowed: {})
        }
        var saved = BrowserPaneState(); saved.open(nil); saved.width = 520
        defaults.set(try JSONEncoder().encode(saved), forKey: "browserPane.v1.\(profile).test.")
        let first = controller()
        first.select(key: "", label: "Dashboard")
        first.toggle() // Starts from the restored visible state, so hides it.
        let restored = try JSONDecoder().decode(BrowserPaneState.self, from: XCTUnwrap(defaults.data(forKey: "browserPane.v1.\(profile).test.")))
        XCTAssertFalse(restored.visible); XCTAssertEqual(restored.tabs.count, 1)
        first.select(key: "agent-a", label: "A"); first.toggle()
        first.select(key: "agent-b", label: "B"); first.toggle()
        let second = controller(); second.select(key: "agent-a", label: "A")
        first.select(key: "agent-a", label: "A")
        first.disable(); first.select(key: "agent-a", label: "A")
        let cookie = HTTPCookie(properties: [.domain:"browser-clear-test.invalid", .path:"/", .name:"fixture", .value:"one"])!
        await BrowserPaneStorage.store(profile: profile).httpCookieStore.setCookie(cookie)
        await first.clearData()
        XCTAssertFalse(defaults.dictionaryRepresentation().keys.contains { $0.hasPrefix("browserPane.v1.\(profile).") })
        let cookies = await BrowserPaneStorage.store(profile: profile).httpCookieStore.allCookies()
        XCTAssertFalse(cookies.contains { $0.domain == cookie.domain })
        first.disable(); second.disable()
        if #available(macOS 14.0, *) { try? await WKWebsiteDataStore.remove(forIdentifier: BrowserPanePolicy.storeIdentifier(profile: profile)) }
    }

    @MainActor func testOnlyVisibleSelectedPagesCanReturnToDashboard() async throws {
        _ = NSApplication.shared
        let profile = "browser-routing-" + UUID().uuidString
        let defaults = UserDefaults(suiteName: profile)!
        let dashboardURL = URL(string: "http://127.0.0.1:4366/#sessions")!
        let preview = URL(string: "http://127.0.0.1:1/preview")!
        var routed: [URL] = []
        let dashboard = NSView(frame: NSRect(x: 0, y: 0, width: 1000, height: 700))
        let pane = BrowserPaneController(dashboard: dashboard, profile: profile, scope: "test", defaults: defaults,
            dashboards: { [dashboardURL] }, openDashboard: { routed.append($0) }, allowed: {})
        let window = NSWindow(contentRect: dashboard.frame, styleMask: [.titled, .closable, .resizable], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false; window.contentView = pane.root
        window.makeKeyAndOrderFront(nil)
        defer { pane.disable(); window.close(); defaults.removePersistentDomain(forName: profile) }
        func descendants(_ root: NSView) -> [NSView] { [root] + root.subviews.flatMap(descendants) }
        pane.open(preview, key: "agent-a", label: "Agent A")
        let page = try XCTUnwrap(descendants(pane.root).compactMap { $0 as? WKWebView }.first)
        page.stopLoading()
        let probe = BrowserNavigationProbe(pane: pane)
        page.navigationDelegate = probe
        let loaded = expectation(description: "local page loaded")
        probe.onFinish = { loaded.fulfill() }
        page.loadHTMLString("<html><body>Routing test</body></html>", baseURL: URL(string: "https://routing-test.invalid"))
        await fulfillment(of: [loaded], timeout: 10)
        probe.onFinish = nil

        for scenario in ["hidden", "other-tab", "other-session", "iframe", "visible", "pop-out"] {
            pane.select(key: "agent-a", label: "Agent A")
            let originalTab = try XCTUnwrap(descendants(pane.root).compactMap { $0 as? NSButton }.first {
                $0.tag == 0 && $0.toolTip?.hasPrefix("Agent A — ") == true
            })
            originalTab.performClick(nil)
            if !dashboard.isHidden { pane.toggle() }
            XCTAssertTrue(descendants(pane.root).contains { $0 === page })
            routed.removeAll()
            switch scenario {
            case "hidden": pane.returnToSession()
            case "other-tab": pane.open(URL(string: "http://127.0.0.1:1/other")!, key: "agent-a", label: "Agent A")
            case "other-session": pane.select(key: "agent-b", label: "Agent B")
            case "pop-out":
                let button = try XCTUnwrap(descendants(pane.root).compactMap { $0 as? NSButton }.first { $0.toolTip == "Pop out or dock browser" })
                button.performClick(nil)
                XCTAssertTrue(page.window?.isVisible == true)
                XCTAssertFalse(page.window === window)
            default: break
            }
            let wasHidden = dashboard.isHidden
            let decided = expectation(description: "dashboard navigation policy: " + scenario)
            probe.onDecision = { url, policy in
                guard url == dashboardURL else { return }
                XCTAssertEqual(policy, .cancel, "Dashboard URLs never load inside isolated pages")
                decided.fulfill()
            }
            let script = scenario == "iframe"
                ? "const frame = document.createElement('iframe'); frame.src = '\(dashboardURL.absoluteString)'; document.body.appendChild(frame); void 0"
                : "location.href = '\(dashboardURL.absoluteString)'; void 0"
            _ = try await page.evaluateJavaScript(script)
            await fulfillment(of: [decided], timeout: 10)
            probe.onDecision = nil
            if scenario == "visible" || scenario == "pop-out" {
                XCTAssertEqual(routed, [dashboardURL], scenario)
                XCTAssertFalse(dashboard.isHidden, scenario)
            } else {
                XCTAssertTrue(routed.isEmpty, scenario + " must not change the dashboard route")
                XCTAssertEqual(dashboard.isHidden, wasHidden, scenario + " must not change the active view")
            }
        }
        pane.disable()
        if #available(macOS 14.0, *) { try? await WKWebsiteDataStore.remove(forIdentifier: BrowserPanePolicy.storeIdentifier(profile: profile)) }
    }

    @MainActor func testNativePanelLayoutAndDashboardRouting() async throws {
        _ = NSApplication.shared
        let profile = "browser-layout-" + UUID().uuidString
        let defaults = UserDefaults(suiteName: profile)!
        defer { defaults.removePersistentDomain(forName: profile) }
        let dashboardURL = URL(string: "http://127.0.0.1:4366")!
        var routed: URL?
        let dashboard = NSView(frame: NSRect(x: 0, y: 0, width: 1200, height: 760))
        let pane = BrowserPaneController(dashboard: dashboard, profile: profile, scope: "test", defaults: defaults,
            dashboards: { [dashboardURL] }, openDashboard: { routed = $0 }, allowed: {})
        let window = NSWindow(contentRect: dashboard.frame, styleMask: [.titled, .closable, .resizable], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false; window.contentView = pane.root
        window.title = "Browser pane layout test"; window.center(); window.makeKeyAndOrderFront(nil)
        pane.applyTheme("dark")
        pane.open(URL(string: "http://127.0.0.1:1/preview")!, key: "ui-agent", label: "UI agent")
        func descendants(_ root: NSView) -> [NSView] { [root] + root.subviews.flatMap(descendants) }
        let page = try XCTUnwrap(descendants(pane.root).compactMap { $0 as? WKWebView }.first)
        page.loadHTMLString("<html><style>body{background:#141414;color:#eee;font:15px -apple-system;padding:24px}h1{font-size:24px}a{color:#93b8eb}</style><h1>Project preview</h1><p>This page fills the window; your session stays in place.</p><p><a href='https://example.com'>Example link</a></p></html>", baseURL: URL(string: "https://browser-test.invalid"))
        var loaded = false
        for _ in 0..<50 {
            if let body = try? await page.evaluateJavaScript("document.body?.innerText") as? String,
               body.contains("Project preview") { loaded = true; break }
            try await Task.sleep(nanoseconds: 100_000_000)
        }
        pane.root.layoutSubtreeIfNeeded()
        XCTAssertTrue(loaded, "Local HTML must finish rendering before layout assertions")
        // AppKit clamps a newly shown window to the CI display (1024px wide).
        // The browser must fill the actual content area, whatever that display permits.
        let initialSize = pane.root.bounds.size
        XCTAssertGreaterThan(initialSize.width, 800)
        XCTAssertEqual(page.frame.width, initialSize.width, accuracy: 2)
        XCTAssertEqual(dashboard.frame.width, initialSize.width, accuracy: 2)
        XCTAssertTrue(dashboard.isHidden)
        XCTAssertEqual(page.frame.height, initialSize.height - 122, accuracy: 2)
        let address = try XCTUnwrap(descendants(pane.root).compactMap { $0 as? NSTextField }.first { $0.placeholderString == "https://…" })
        XCTAssertGreaterThan(address.frame.width, 700)
        let addressBox = try XCTUnwrap(descendants(pane.root).compactMap { $0 as? NSBox }.first)
        XCTAssertEqual(addressBox.frame.height, 38, accuracy: 1)
        try await page.evaluateJavaScript("window.reviewDraft = 'keep my place'")
        let backToSession = try XCTUnwrap(descendants(pane.root).compactMap { $0 as? NSButton }.first { $0.title == "Back to session" })
        backToSession.performClick(nil)
        XCTAssertFalse(dashboard.isHidden)
        XCTAssertEqual(dashboard.frame.width, initialSize.width, accuracy: 2)
        let popupBlocked = try await page.evaluateJavaScript("window.open('https://browser-popup-test.invalid/') === null") as? Bool
        XCTAssertEqual(popupBlocked, true)
        XCTAssertFalse(dashboard.isHidden, "A hidden page must not reopen the browser over the session")
        pane.toggle()
        XCTAssertTrue(dashboard.isHidden)
        XCTAssertTrue(descendants(pane.root).contains { $0 === page })
        let draft = try await page.evaluateJavaScript("window.reviewDraft") as? String
        XCTAssertEqual(draft, "keep my place")
        window.setContentSize(NSSize(width: 900, height: 760)); pane.root.layoutSubtreeIfNeeded()
        XCTAssertEqual(dashboard.frame.width, 900, accuracy: 2)
        XCTAssertEqual(page.frame.width, 900, accuracy: 2)
        XCTAssertGreaterThan(address.frame.width, 400)
        window.setContentSize(NSSize(width: 1200, height: 760)); pane.root.layoutSubtreeIfNeeded()
        XCTAssertFalse(page.convert(page.bounds, to: pane.root).intersects(address.convert(address.bounds, to: pane.root)))
        let selectedTab = try XCTUnwrap(descendants(pane.root).compactMap { $0 as? NSButton }.first { $0.toolTip?.hasPrefix("UI agent — ") == true })
        pane.applyTheme("light")
        XCTAssertEqual(selectedTab.layer?.backgroundColor, NSColor(calibratedWhite: 0.88, alpha: 1).cgColor)
        XCTAssertTrue(descendants(pane.root).contains { $0 === page })
        pane.applyTheme("dark")
        XCTAssertEqual(selectedTab.layer?.backgroundColor, NSColor(calibratedWhite: 0.16, alpha: 1).cgColor)
        let alias = URL(string: "http://localhost:4366/#session=other")!
        pane.open(alias, key: "ui-agent", label: "UI agent")
        XCTAssertEqual(routed, alias)
        XCTAssertNotEqual(page.url?.port, 4366)
        XCTAssertFalse(dashboard.isHidden)
        pane.toggle(); pane.root.layoutSubtreeIfNeeded()
        if let path = ProcessInfo.processInfo.environment["DUCKTERM_BROWSER_CAPTURE"] {
            // AppKit caching omits WebKit's out-of-process layer. Composite its
            // own snapshot into the native view capture; no desktop capture.
            let captured: NSImage? = await withCheckedContinuation { continuation in
                page.takeSnapshot(with: nil) { image, _ in continuation.resume(returning: image) }
            }
            let snapshot = try XCTUnwrap(captured)
            let bitmap = try XCTUnwrap(pane.root.bitmapImageRepForCachingDisplay(in: pane.root.bounds))
            pane.root.cacheDisplay(in: pane.root.bounds, to: bitmap)
            let image = NSImage(size: pane.root.bounds.size)
            image.lockFocus()
            bitmap.draw(in: pane.root.bounds)
            var pageRect = page.convert(page.bounds, to: pane.root)
            if pane.root.isFlipped { pageRect.origin.y = pane.root.bounds.height - pageRect.maxY }
            snapshot.draw(in: pageRect)
            image.unlockFocus()
            let png = NSBitmapImageRep(data: try XCTUnwrap(image.tiffRepresentation))?.representation(using: .png, properties: [:])
            try png?.write(to: URL(fileURLWithPath: path))
        }
        let popOut = try XCTUnwrap(descendants(pane.root).compactMap { $0 as? NSButton }.first { $0.toolTip == "Pop out or dock browser" })
        popOut.performClick(nil)
        XCTAssertFalse(page.window === window)
        XCTAssertFalse(dashboard.isHidden)
        XCTAssertEqual(dashboard.frame.width, 1200, accuracy: 2)
        XCTAssertEqual(page.window?.tabbingMode, .disallowed)
        pane.select(key: "ui-agent", label: "Renamed agent")
        XCTAssertEqual(page.window?.title, "Browser — Renamed agent")
        popOut.performClick(nil)
        XCTAssertTrue(page.window === window)
        XCTAssertTrue(dashboard.isHidden)
        backToSession.performClick(nil)
        XCTAssertFalse(dashboard.isHidden)
        pane.disable(); window.close()
        if #available(macOS 14.0, *) { try? await WKWebsiteDataStore.remove(forIdentifier: BrowserPanePolicy.storeIdentifier(profile: profile)) }
    }

}

/// Observe real WebKit navigation after the production delegate has handled it.
@MainActor private final class BrowserNavigationProbe: NSObject, WKNavigationDelegate {
    let pane: BrowserPaneController
    var onDecision: ((URL?, WKNavigationActionPolicy) -> Void)?
    var onFinish: (() -> Void)?
    init(pane: BrowserPaneController) { self.pane = pane }
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        var result: WKNavigationActionPolicy?
        pane.webView(webView, decidePolicyFor: action) { policy in
            result = policy
            decisionHandler(policy)
        }
        if let result { onDecision?(action.request.url, result) }
    }
    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) { onFinish?() }
}

extension BrowserPaneTests {
    @MainActor func testEmbeddedDeskBrowserKeepsDashboardVisibleAndChangesAgent() throws {
        _ = NSApplication.shared
        let profile = "desk-browser-test-" + UUID().uuidString
        let defaults = UserDefaults(suiteName: profile)!
        defer { defaults.removePersistentDomain(forName: profile) }
        let dashboard = NSView(frame: NSRect(x: 0, y: 0, width: 1200, height: 800))
        let pane = BrowserPaneController(dashboard: dashboard, profile: profile, scope: "desk-test", defaults: defaults,
            dashboards: { [] }, openDashboard: { _ in }, allowed: {})
        defer { pane.disable() }
        pane.embed(rect: CGRect(x: 800, y: 100, width: 400, height: 650), key: "a", label: "A")
        XCTAssertFalse(dashboard.isHidden)
        let browser = try XCTUnwrap(pane.root.subviews.first { $0 !== dashboard })
        XCTAssertFalse(browser.isHidden)
        XCTAssertEqual(browser.frame, CGRect(x: 800, y: 50, width: 400, height: 650))
        pane.embed(rect: CGRect(x: 700, y: 100, width: 500, height: 650), key: "b", label: "B")
        XCTAssertFalse(browser.isHidden)
        XCTAssertFalse(dashboard.isHidden)
        XCTAssertEqual(browser.frame.width, 500)
        pane.unembed()
        XCTAssertTrue(browser.isHidden)
        XCTAssertFalse(dashboard.isHidden)
    }
}
