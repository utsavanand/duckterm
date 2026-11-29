import AppKit
import WebKit

/// Native behind-window blur. Web content stays fully opaque unless it opts in
/// to the matching glass CSS; dialogs and terminal palettes remain readable.
final class DashboardMaterial: NSView {
    private let effect = NSVisualEffectView()
    let webView: WKWebView
    private(set) var glassEnabled = false

    init(webView: WKWebView) {
        self.webView = webView
        super.init(frame: webView.frame)
        effect.frame = bounds
        effect.autoresizingMask = [.width, .height]
        effect.blendingMode = .behindWindow
        effect.material = .hudWindow
        effect.state = .active
        effect.isHidden = true
        addSubview(effect)
        webView.frame = bounds
        webView.autoresizingMask = [.width, .height]
        addSubview(webView)
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }

    func apply(enabled: Bool, theme: String, reduceTransparency: Bool, translucency: Double = 35) {
        glassEnabled = enabled && !reduceTransparency
        effect.isHidden = !glassEnabled
        // Material itself has a substantial opaque tint. Fade that backing too,
        // otherwise lowering only the HTML fills never reveals the desktop.
        effect.alphaValue = 1 - max(0, min(80, translucency)) / 100
        appearance = enabled ? NSAppearance(named: theme == "dark" ? .darkAqua : .aqua) : nil
        window?.appearance = appearance
        window?.isOpaque = !glassEnabled
        window?.backgroundColor = glassEnabled ? .clear : .windowBackgroundColor
        // WKWebView on macOS exposes background drawing through KVC. Clearing
        // underPageBackgroundColor alone only changes the overscroll backdrop.
        webView.setValue(!glassEnabled, forKey: "drawsBackground")
        webView.underPageBackgroundColor = glassEnabled ? .clear : .windowBackgroundColor
    }
}

struct DashboardAppearanceRequest {
    let enabled: Bool
    let theme: String
    let translucency: Double

    init?(_ body: Any) {
        guard let data = body as? [String: Any], Set(data.keys).isSubset(of: ["enabled", "theme", "translucency"]),
              let enabled = data["enabled"] as? NSNumber,
              CFGetTypeID(enabled) == CFBooleanGetTypeID(),
              let theme = data["theme"] as? String, ["light", "dark"].contains(theme) else { return nil }
        if let value = data["translucency"] {
            guard let number = value as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID(),
                  number.doubleValue.isFinite, (0...80).contains(number.doubleValue) else { return nil }
            translucency = number.doubleValue
        } else { translucency = 35 }
        self.enabled = enabled.boolValue
        self.theme = theme
    }
}
