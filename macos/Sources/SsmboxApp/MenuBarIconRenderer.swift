import AppKit

public enum MenuBarVisualState: Equatable {
    case normal
    case activeWork // active local tunnels or remote SSM sessions
    case refreshing
    case warning    // stale cache or CLI missing
    case error
}

public enum MenuBarIconRenderer {
    public static func renderIcon(state: MenuBarVisualState) -> NSImage {
        let symbolName: String
        switch state {
        case .normal:
            symbolName = "terminal.fill"
        case .activeWork:
            symbolName = "terminal.fill"
        case .refreshing:
            symbolName = "arrow.triangle.2.circlepath"
        case .warning:
            symbolName = "exclamationmark.triangle.fill"
        case .error:
            symbolName = "xmark.octagon.fill"
        }

        let base = NSImage(systemSymbolName: symbolName, accessibilityDescription: "Ssmbox")
            ?? NSImage(systemSymbolName: "terminal", accessibilityDescription: "Ssmbox")
            ?? NSImage(size: NSSize(width: 16, height: 16))

        let config = NSImage.SymbolConfiguration(pointSize: 13.5, weight: .medium)
        let configured = base.withSymbolConfiguration(config) ?? base

        switch state {
        case .normal, .refreshing:
            configured.isTemplate = true
            return configured
        case .activeWork:
            return tintedImage(configured, color: NSColor.systemGreen)
        case .warning:
            return tintedImage(configured, color: NSColor.systemOrange)
        case .error:
            return tintedImage(configured, color: NSColor.systemRed)
        }
    }

    private static func tintedImage(_ image: NSImage, color: NSColor) -> NSImage {
        let size = image.size
        let result = NSImage(size: size, flipped: false) { rect in
            image.draw(in: rect)
            color.set()
            rect.fill(using: .sourceAtop)
            return true
        }
        result.isTemplate = false
        return result
    }

    public static func formattedTitle(
        style: MenuBarDisplayStyle,
        activeTunnels: Int,
        activeSessions: Int,
        isRefreshing: Bool
    ) -> String {
        guard style == .iconAndCounts else { return "" }
        if isRefreshing && activeTunnels == 0 && activeSessions == 0 {
            return ""
        }
        if activeTunnels > 0 && activeSessions > 0 {
            return " \(activeTunnels)T·\(activeSessions)S"
        }
        if activeTunnels > 0 {
            return " \(activeTunnels)T"
        }
        if activeSessions > 0 {
            return " \(activeSessions)S"
        }
        return ""
    }
}
