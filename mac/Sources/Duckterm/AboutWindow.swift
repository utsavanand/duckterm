import AppKit

/// Branding never determines the installation filename or workspace profile.
@MainActor
final class AboutWindowController {
    private var panel: NSPanel?

    static func content(edition: String?, version: String, isTest: Bool, icon: NSImage?) -> NSView {
        let root = AboutContentView(frame: NSRect(x: 0, y: 0, width: 320, height: 300))
        let stack = NSStackView()
        stack.orientation = .vertical
        stack.alignment = .centerX
        stack.spacing = 12
        stack.translatesAutoresizingMaskIntoConstraints = false
        let image = NSImageView()
        image.image = icon
        image.imageScaling = .scaleProportionallyUpOrDown
        image.setAccessibilityLabel("Fjord")
        image.widthAnchor.constraint(equalToConstant: 64).isActive = true
        image.heightAnchor.constraint(equalToConstant: 64).isActive = true
        stack.addArrangedSubview(image)
        let title = NSTextField(labelWithString: isTest ? "Fjord Test" : "Fjord")
        title.font = .systemFont(ofSize: 30, weight: .medium)
        stack.addArrangedSubview(title)
        if let edition, ["lite", "code", "full"].contains(edition) {
            let label = NSTextField(labelWithString: "")
            let color = NSColor(name: nil) { appearance in
                appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
                    ? NSColor(srgbRed: 121/255, green: 180/255, blue: 214/255, alpha: 1)
                    : NSColor(srgbRed: 50/255, green: 103/255, blue: 133/255, alpha: 1)
            }
            label.attributedStringValue = NSAttributedString(
                string: edition == "full" ? "WORKS" : "TEAMS",
                attributes: [.font: NSFont.monospacedSystemFont(ofSize: 10, weight: .medium),
                             .kern: 1.4, .foregroundColor: color])
            stack.addArrangedSubview(label)
        }
        let versionLabel = NSTextField(labelWithString: "Version \(version)")
        versionLabel.font = .systemFont(ofSize: 12)
        versionLabel.textColor = .secondaryLabelColor
        stack.addArrangedSubview(versionLabel)
        root.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.centerXAnchor.constraint(equalTo: root.centerXAnchor),
            stack.centerYAnchor.constraint(equalTo: root.centerYAnchor),
            stack.leadingAnchor.constraint(greaterThanOrEqualTo: root.leadingAnchor, constant: 24),
            stack.trailingAnchor.constraint(lessThanOrEqualTo: root.trailingAnchor, constant: -24),
        ])
        return root
    }

    func show() {
        if panel == nil {
            let window = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 320, height: 300),
                                 styleMask: [.titled, .closable], backing: .buffered, defer: false)
            window.title = "About \(AppIdentity.name)"
            window.isReleasedWhenClosed = false
            window.contentView = Self.content(
                edition: AppIdentity.edition,
                version: Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "Unknown",
                isTest: AppIdentity.isTest, icon: NSApplication.shared.applicationIconImage)
            window.center()
            panel = window
        }
        panel?.makeKeyAndOrderFront(nil)
    }
}

@MainActor
private final class AboutContentView: NSView {
    override func draw(_ dirtyRect: NSRect) {
        NSColor.windowBackgroundColor.setFill()
        dirtyRect.fill()
        super.draw(dirtyRect)
    }
}
