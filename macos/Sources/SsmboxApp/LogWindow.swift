import Foundation
import AppKit
import SwiftUI
import Combine

private final class LogViewerViewModel: ObservableObject {
    @Published var filterText: String = ""
    @Published var followOutput: Bool = true
    @Published var errorsOnly: Bool = false
    @Published var copiedFeedback: Bool = false
    @Published var scrollTrigger: Int = 0
}

private struct StickyLogTextView: NSViewRepresentable {
    let entries: [LogEntry]
    let followOutput: Bool
    let scrollTrigger: Int

    final class Coordinator {
        var lastRenderedSignature: String = ""
        var lastScrollTrigger: Int = 0
    }

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeNSView(context: Context) -> NSScrollView {
        let scrollView = NSScrollView()
        scrollView.hasVerticalScroller = true
        scrollView.hasHorizontalScroller = true
        scrollView.autohidesScrollers = true
        scrollView.borderType = .noBorder

        let textView = NSTextView()
        textView.isEditable = false
        textView.isSelectable = true
        textView.isRichText = true
        textView.usesFindBar = true
        textView.isVerticallyResizable = true
        textView.isHorizontallyResizable = true
        textView.autoresizingMask = [.width]
        textView.textContainer?.widthTracksTextView = false
        textView.textContainer?.containerSize = NSSize(width: CGFloat.greatestFiniteMagnitude, height: CGFloat.greatestFiniteMagnitude)
        textView.backgroundColor = NSColor.textBackgroundColor
        textView.textContainerInset = NSSize(width: 8, height: 8)

        scrollView.documentView = textView
        return scrollView
    }

    func updateNSView(_ scrollView: NSScrollView, context: Context) {
        guard let textView = scrollView.documentView as? NSTextView else { return }

        let signature = "\(entries.count):\(entries.last?.id.uuidString ?? "")"
        let forceScroll = (scrollTrigger != context.coordinator.lastScrollTrigger)
        context.coordinator.lastScrollTrigger = scrollTrigger

        let visibleRect = scrollView.contentView.documentVisibleRect
        let docHeight = textView.bounds.height
        let wasAtBottom = (docHeight <= visibleRect.height + 24)
            || (visibleRect.maxY >= docHeight - 28)

        if signature != context.coordinator.lastRenderedSignature {
            context.coordinator.lastRenderedSignature = signature

            let savedSelection = textView.selectedRanges
            let savedOrigin = scrollView.contentView.bounds.origin

            let attributed = buildAttributedLog(entries)
            textView.textStorage?.setAttributedString(attributed)

            if followOutput && wasAtBottom {
                textView.scrollToEndOfDocument(nil)
            } else {
                let maxLen = attributed.length
                let clampedSelection = savedSelection.compactMap { val -> NSValue? in
                    let r = val.rangeValue
                    guard r.location <= maxLen else { return nil }
                    let len = min(r.length, maxLen - r.location)
                    return NSValue(range: NSRange(location: r.location, length: len))
                }
                if !clampedSelection.isEmpty {
                    textView.selectedRanges = clampedSelection
                }
                scrollView.contentView.scroll(to: savedOrigin)
                scrollView.reflectScrolledClipView(scrollView.contentView)
            }
        } else if forceScroll {
            textView.scrollToEndOfDocument(nil)
        }
    }

    private func buildAttributedLog(_ entries: [LogEntry]) -> NSAttributedString {
        let result = NSMutableAttributedString()
        let font = NSFont.monospacedSystemFont(ofSize: 11.5, weight: .regular)
        let normalAttrs: [NSAttributedString.Key: Any] = [.font: font, .foregroundColor: NSColor.labelColor]
        let errorAttrs: [NSAttributedString.Key: Any] = [.font: font, .foregroundColor: NSColor.systemRed]
        let mutedAttrs: [NSAttributedString.Key: Any] = [.font: font, .foregroundColor: NSColor.secondaryLabelColor]
        let accentAttrs: [NSAttributedString.Key: Any] = [.font: font, .foregroundColor: NSColor.systemOrange]

        for entry in entries {
            let line = entry.formattedLine + "\n"
            let attrs: [NSAttributedString.Key: Any]
            if entry.isError {
                attrs = errorAttrs
            } else if line.contains("[Tunnel") || line.contains("[Lifecycle]") {
                attrs = accentAttrs
            } else if line.contains("] Running:") || line.contains("[Terminal:") {
                attrs = mutedAttrs
            } else {
                attrs = normalAttrs
            }
            result.append(NSAttributedString(string: line, attributes: attrs))
        }
        return result
    }
}

private struct LogViewerView: View {
    @ObservedObject private var runner = ProcessRunner.shared
    @ObservedObject var vm: LogViewerViewModel

    let onExport: (String) -> Void
    let onRevealAuditLog: () -> Void

    init(vm: LogViewerViewModel, onExport: @escaping (String) -> Void, onRevealAuditLog: @escaping () -> Void) {
        self.vm = vm
        self.onExport = onExport
        self.onRevealAuditLog = onRevealAuditLog
    }

    private var filteredEntries: [LogEntry] {
        let q = vm.filterText.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return runner.logEntries.filter { entry in
            if vm.errorsOnly && !entry.isError { return false }
            if q.isEmpty { return true }
            return entry.formattedLine.lowercased().contains(q)
        }
    }

    private var plainFilteredText: String {
        filteredEntries.map(\.formattedLine).joined(separator: "\n")
    }

    var body: some View {
        VStack(spacing: 0) {
            toolbar
            Divider()
            StickyLogTextView(
                entries: filteredEntries,
                followOutput: vm.followOutput,
                scrollTrigger: vm.scrollTrigger
            )
            Divider()
            footerBar
        }
        .frame(minWidth: 640, minHeight: 380)
    }

    private var toolbar: some View {
        HStack(spacing: 8) {
            HStack(spacing: 6) {
                Image(systemName: "magnifyingglass")
                    .foregroundColor(.secondary)
                    .font(.system(size: 11.5))
                TextField("Filter logs…", text: $vm.filterText)
                    .textFieldStyle(.plain)
                    .font(.system(size: 12))
                if !vm.filterText.isEmpty {
                    Button { vm.filterText = "" } label: {
                        Image(systemName: "xmark.circle.fill")
                            .foregroundColor(.secondary)
                            .font(.system(size: 11))
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 4)
            .background(RoundedRectangle(cornerRadius: 6).fill(Color(nsColor: .textBackgroundColor)))
            .overlay(RoundedRectangle(cornerRadius: 6).stroke(Color(nsColor: .separatorColor), lineWidth: 0.75))
            .frame(maxWidth: 220)

            Toggle("Errors only", isOn: $vm.errorsOnly)
                .toggleStyle(.checkbox)
                .controlSize(.small)

            Toggle("Follow", isOn: Binding(
                get: { vm.followOutput },
                set: { newVal in
                    vm.followOutput = newVal
                    if newVal { vm.scrollTrigger &+= 1 }
                }
            ))
            .toggleStyle(.checkbox)
            .controlSize(.small)

            Spacer()

            Button {
                let pb = NSPasteboard.general
                pb.clearContents()
                pb.setString(plainFilteredText, forType: .string)
                vm.copiedFeedback = true
                DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) { vm.copiedFeedback = false }
            } label: {
                Label(vm.copiedFeedback ? "Copied" : "Copy All", systemImage: vm.copiedFeedback ? "checkmark" : "doc.on.doc")
            }
            .buttonStyle(.bordered)
            .controlSize(.small)
            .disabled(filteredEntries.isEmpty)

            Button {
                onExport(plainFilteredText)
            } label: {
                Label("Export…", systemImage: "square.and.arrow.up")
            }
            .buttonStyle(.bordered)
            .controlSize(.small)
            .disabled(filteredEntries.isEmpty)

            Button {
                onRevealAuditLog()
            } label: {
                Label("Audit CSV", systemImage: "folder")
            }
            .buttonStyle(.bordered)
            .controlSize(.small)
            .help("Reveal \(ConfigManager.abbreviateHomePath(ConfigManager.shared.auditLogFilePath)) in Finder")

            Button {
                runner.clearLogs()
            } label: {
                Label("Clear", systemImage: "trash")
            }
            .buttonStyle(.bordered)
            .controlSize(.small)
            .disabled(runner.logEntries.isEmpty)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .background(Color(nsColor: .windowBackgroundColor))
    }

    private var footerBar: some View {
        HStack {
            Text("Showing \(filteredEntries.count) of \(runner.logEntries.count) lines (credentials automatically redacted)")
                .font(.system(size: 11))
                .foregroundColor(.secondary)
            Spacer()
            Text("Audit CSV: \(ConfigManager.abbreviateHomePath(ConfigManager.shared.auditLogFilePath))")
                .font(.system(size: 10.5, design: .monospaced))
                .foregroundColor(Color(nsColor: .tertiaryLabelColor))
                .lineLimit(1)
                .truncationMode(.middle)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 6)
        .background(Color(nsColor: .windowBackgroundColor))
    }
}

public class LogWindowController: NSWindowController {
    public static let shared = LogWindowController()
    private let viewModel = LogViewerViewModel()

    private init() {
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 780, height: 480),
            styleMask: [.titled, .closable, .resizable, .miniaturizable],
            backing: .buffered,
            defer: false
        )
        window.title = "Ssmbox Execution Logs"
        window.center()
        super.init(window: window)

        let hosting = NSHostingController(rootView: LogViewerView(
            vm: viewModel,
            onExport: { [weak self] text in self?.exportLogs(text) },
            onRevealAuditLog: { [weak self] in self?.revealAuditLog() }
        ))
        window.contentViewController = hosting
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    public func showLogWindow() {
        showWindow(nil)
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    private func exportLogs(_ text: String) {
        guard let window = self.window else { return }
        let panel = NSSavePanel()
        panel.title = "Export Ssmbox Logs"
        panel.nameFieldStringValue = "ssmbox-app.log"
        panel.beginSheetModal(for: window) { response in
            guard response == .OK, let url = panel.url else { return }
            try? text.write(to: url, atomically: true, encoding: .utf8)
        }
    }

    private func revealAuditLog() {
        let logPath = ConfigManager.shared.auditLogFilePath
        let fm = FileManager.default
        if fm.fileExists(atPath: logPath) {
            NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: logPath)])
        } else {
            let parent = (logPath as NSString).deletingLastPathComponent
            if fm.fileExists(atPath: parent) {
                NSWorkspace.shared.open(URL(fileURLWithPath: parent))
            } else if let window = self.window {
                let alert = NSAlert()
                alert.messageText = "Connection audit log not found yet"
                alert.informativeText = "Expected path: \(ConfigManager.abbreviateHomePath(logPath))\n\nIt will be created after your first SSM session."
                alert.alertStyle = .informational
                alert.beginSheetModal(for: window, completionHandler: nil)
            }
        }
    }
}
