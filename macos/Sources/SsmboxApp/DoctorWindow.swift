import Foundation
import AppKit
import SwiftUI
import Combine

public final class DoctorViewModel: ObservableObject {
    @Published public var copiedReport: Bool = false
    public init() {}
}

public struct DoctorView: View {
    @ObservedObject private var backend = SsmboxBackend.shared
    @ObservedObject private var config = ConfigManager.shared
    @ObservedObject public var vm: DoctorViewModel

    public let onChooseCLI: () -> Void
    public let onOpenLogs: () -> Void

    public init(vm: DoctorViewModel, onChooseCLI: @escaping () -> Void, onOpenLogs: @escaping () -> Void) {
        self.vm = vm
        self.onChooseCLI = onChooseCLI
        self.onOpenLogs = onOpenLogs
    }

    private var isDiagnosing: Bool {
        backend.activeOperation == .runningDoctor
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            headerBar
            Divider()
            contentArea
        }
        .frame(minWidth: 560, minHeight: 380)
    }

    private var headerBar: some View {
        HStack(spacing: 10) {
            summaryIcon

            VStack(alignment: .leading, spacing: 2) {
                Text(summaryTitle)
                    .font(.system(size: 13.5, weight: .semibold))
                Text(summarySubtitle)
                    .font(.system(size: 11))
                    .foregroundColor(.secondary)
            }

            Spacer()

            Button {
                copyReport()
            } label: {
                Label(vm.copiedReport ? "Copied" : "Copy Report", systemImage: vm.copiedReport ? "checkmark" : "doc.on.doc")
            }
            .buttonStyle(.bordered)
            .controlSize(.small)
            .disabled(backend.lastDoctorReport == nil && backend.lastDoctorError == nil)

            Button {
                onOpenLogs()
            } label: {
                Label("Logs", systemImage: "doc.text")
            }
            .buttonStyle(.bordered)
            .controlSize(.small)

            Button {
                backend.runDoctor()
            } label: {
                if isDiagnosing {
                    ProgressView().controlSize(.small)
                } else {
                    Label("Re-run", systemImage: "arrow.clockwise")
                }
            }
            .buttonStyle(.borderedProminent)
            .controlSize(.small)
            .disabled(backend.isRunningOperation)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .background(Color(nsColor: .windowBackgroundColor))
    }

    @ViewBuilder
    private var summaryIcon: some View {
        if isDiagnosing {
            ProgressView().controlSize(.small).frame(width: 24, height: 24)
        } else if let report = backend.lastDoctorReport {
            let warnCount = report.checks.filter { !$0.ok && !$0.fatal }.count
            let color: Color = !report.ok ? .red : (warnCount > 0 ? .orange : .green)
            let symbol = !report.ok ? "xmark.octagon.fill" : (warnCount > 0 ? "exclamationmark.triangle.fill" : "checkmark.seal.fill")
            Image(systemName: symbol).font(.system(size: 20)).foregroundColor(color)
        } else if backend.lastDoctorError != nil {
            Image(systemName: "exclamationmark.octagon.fill").font(.system(size: 20)).foregroundColor(.red)
        } else {
            Image(systemName: "stethoscope").font(.system(size: 20)).foregroundColor(.accentColor)
        }
    }

    private var summaryTitle: String {
        if isDiagnosing { return "Running environment diagnostics…" }
        if let report = backend.lastDoctorReport {
            let failCount = report.checks.filter { !$0.ok && $0.fatal }.count
            let warnCount = report.checks.filter { !$0.ok && !$0.fatal }.count
            if failCount > 0 { return "\(failCount) fatal check\(failCount == 1 ? "" : "s") failed" }
            if warnCount > 0 { return "Checks passed with \(warnCount) advisory warning\(warnCount == 1 ? "" : "s")" }
            return "All \(report.checks.count) checks passed"
        }
        if backend.lastDoctorError != nil { return "Diagnostics could not complete" }
        return "Environment Diagnostics"
    }

    private var summarySubtitle: String {
        if let ranAt = backend.lastDoctorRunAt {
            let fmt = DateFormatter()
            fmt.timeStyle = .medium
            fmt.dateStyle = .none
            return "Last checked at \(fmt.string(from: ranAt)) · App \(config.appVersionString)"
        }
        return "Inspects Python, session-manager-plugin, AWS CLI, config.yaml, permissions, and TLS trust"
    }

    @ViewBuilder
    private var contentArea: some View {
        if let report = backend.lastDoctorReport {
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 6) {
                    ForEach(report.checks) { check in
                        checkRow(check)
                    }
                }
                .padding(14)
            }
        } else if let err = backend.lastDoctorError {
            VStack(alignment: .leading, spacing: 12) {
                HStack(alignment: .top, spacing: 8) {
                    Image(systemName: "exclamationmark.triangle.fill").foregroundColor(.red)
                    VStack(alignment: .leading, spacing: 6) {
                        Text("Could not run ssmbox doctor")
                            .font(.system(size: 13, weight: .semibold))
                        Text(err)
                            .font(.system(size: 12, design: .monospaced))
                            .foregroundColor(.secondary)
                            .textSelection(.enabled)
                    }
                }
                .padding(12)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: 8).fill(Color.red.opacity(0.09)))
                .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.red.opacity(0.35), lineWidth: 0.75))

                Text("Make sure the `ssmbox` CLI is installed (e.g. `uv tool install ssmbox` or `pipx install ssmbox`) or set its path in Settings.")
                    .font(.system(size: 11.5))
                    .foregroundColor(.secondary)

                HStack(spacing: 8) {
                    Button("Locate ssmbox CLI…") { onChooseCLI() }
                        .buttonStyle(.borderedProminent)
                    Button("Open Logs") { onOpenLogs() }
                        .buttonStyle(.bordered)
                }

                Spacer()
            }
            .padding(16)
        } else {
            VStack(spacing: 10) {
                Spacer()
                if isDiagnosing {
                    ProgressView()
                    Text("Running ssmbox doctor -o json…")
                        .font(.subheadline)
                        .foregroundColor(.secondary)
                } else {
                    Text("Click Re-run to check your environment.")
                        .font(.subheadline)
                        .foregroundColor(.secondary)
                }
                Spacer()
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    private func checkRow(_ check: DoctorCheck) -> some View {
        let icon: String
        let color: Color
        let badge: String
        if check.ok {
            icon = "checkmark.circle.fill"
            color = .green
            badge = "OK"
        } else if check.fatal {
            icon = "xmark.octagon.fill"
            color = .red
            badge = "FAIL"
        } else {
            icon = "exclamationmark.triangle.fill"
            color = .orange
            badge = "WARN"
        }

        return HStack(alignment: .top, spacing: 10) {
            Image(systemName: icon)
                .font(.system(size: 14))
                .foregroundColor(color)
                .padding(.top, 1)

            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(check.name).font(.system(size: 12.5, weight: .semibold))
                    Text(badge)
                        .font(.system(size: 9.5, weight: .bold))
                        .foregroundColor(color)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1)
                        .background(Capsule().fill(color.opacity(0.14)))
                }
                Text(check.detail)
                    .font(.system(size: 11.5, design: .monospaced))
                    .foregroundColor(.secondary)
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer()
        }
        .padding(9)
        .background(
            RoundedRectangle(cornerRadius: 8)
                .fill(Color(nsColor: .controlBackgroundColor).opacity(0.55))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 8)
                .stroke(
                    check.ok ? Color(nsColor: .separatorColor).opacity(0.5) : color.opacity(0.45),
                    lineWidth: 0.75
                )
        )
    }

    private func copyReport() {
        var lines: [String] = [
            "Ssmbox Diagnostics (\(config.appVersionString))",
            "CLI: \(config.resolveCLI()?.displayPath ?? "(not found)")",
            "Config: \(config.displayConfigFilePath)",
            ""
        ]
        if let report = backend.lastDoctorReport {
            for check in report.checks {
                let mark = check.ok ? "OK  " : (check.fatal ? "FAIL" : "WARN")
                lines.append("[\(mark)] \(check.name): \(check.detail)")
            }
        } else if let err = backend.lastDoctorError {
            lines.append("[FAIL] Doctor error: \(err)")
        }
        let redacted = LogRedactor.redact(lines.joined(separator: "\n"))
        let pb = NSPasteboard.general
        pb.clearContents()
        pb.setString(redacted, forType: .string)

        vm.copiedReport = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) {
            vm.copiedReport = false
        }
    }
}

public class DoctorWindowController: NSWindowController {
    public static let shared = DoctorWindowController()
    private let viewModel = DoctorViewModel()

    private init() {
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 640, height: 480),
            styleMask: [.titled, .closable, .resizable, .miniaturizable],
            backing: .buffered,
            defer: false
        )
        window.title = "Ssmbox Diagnostics (Doctor)"
        window.center()
        super.init(window: window)

        let hosting = NSHostingController(rootView: DoctorView(
            vm: viewModel,
            onChooseCLI: { [weak self] in self?.chooseCLI() },
            onOpenLogs: { LogWindowController.shared.showLogWindow() }
        ))
        window.contentViewController = hosting
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    public func showDoctorWindow() {
        showWindow(nil)
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        if !SsmboxBackend.shared.isRunningOperation {
            SsmboxBackend.shared.runDoctor()
        }
    }

    private func chooseCLI() {
        guard let window = self.window else { return }
        let panel = NSOpenPanel()
        panel.title = "Locate the `ssmbox` CLI executable"
        panel.canChooseDirectories = false
        panel.canChooseFiles = true
        panel.allowsMultipleSelection = false
        panel.beginSheetModal(for: window) { response in
            guard response == .OK, let url = panel.url else { return }
            if ConfigManager.shared.setCustomCLIPath(url.path) {
                SsmboxBackend.shared.refreshState()
                SsmboxBackend.shared.runDoctor()
            }
        }
    }
}
