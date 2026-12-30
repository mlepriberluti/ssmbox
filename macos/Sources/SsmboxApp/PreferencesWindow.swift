import Foundation
import AppKit
import SwiftUI
import Combine

public enum SettingsTab: String, CaseIterable, Identifiable {
    case general = "General"
    case terminal = "Terminal"
    case advanced = "CLI & About"

    public var id: String { rawValue }
}

public final class PreferencesViewModel: ObservableObject {
    @Published public var selectedTab: SettingsTab = .general
    @Published public var launchAtLoginError: String? = nil

    public init() {}
}

public struct PreferencesView: View {
    @ObservedObject private var config = ConfigManager.shared
    @ObservedObject private var backend = SsmboxBackend.shared
    @ObservedObject public var vm: PreferencesViewModel

    public let onChooseCLI: () -> Void

    public init(vm: PreferencesViewModel, onChooseCLI: @escaping () -> Void) {
        self.vm = vm
        self.onChooseCLI = onChooseCLI
    }

    public var body: some View {
        VStack(spacing: 0) {
            Picker("Section", selection: $vm.selectedTab) {
                ForEach(SettingsTab.allCases) { tab in
                    Text(tab.rawValue).tag(tab)
                }
            }
            .labelsHidden()
            .pickerStyle(.segmented)
            .padding(.horizontal, 16)
            .padding(.top, 12)
            .padding(.bottom, 8)

            Divider()

            Group {
                switch vm.selectedTab {
                case .general:
                    generalTab
                case .terminal:
                    terminalTab
                case .advanced:
                    advancedTab
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .frame(width: 550, height: 500)
    }

    private var generalTab: some View {
        Form {
            Section("Startup") {
                Toggle("Launch Ssmbox automatically at login", isOn: Binding(
                    get: { config.launchAtLogin },
                    set: { newValue in
                        vm.launchAtLoginError = nil
                        let result = config.setLaunchAtLogin(newValue)
                        if !result.success {
                            vm.launchAtLoginError = result.error ?? "Failed to update LaunchAgent."
                        }
                    }
                ))

                if let err = vm.launchAtLoginError {
                    Text(err).font(.caption).foregroundColor(.red)
                } else {
                    Text("Managed via LaunchAgent (\(ConfigManager.launchAgentLabel)).")
                        .font(.caption)
                        .foregroundColor(.secondary)
                }
            }

            Section("Menu Bar & Defaults") {
                Picker("Menu bar style", selection: $config.menuBarDisplayStyle) {
                    ForEach(MenuBarDisplayStyle.allCases) { style in
                        Text(style.displayName).tag(style)
                    }
                }

                Picker("Default single-host Grid panes", selection: $config.defaultGridPanes) {
                    Text("2 panes").tag(2)
                    Text("3 panes").tag(3)
                    Text("4 panes").tag(4)
                    Text("6 panes").tag(6)
                }

                Picker("Active AWS sessions auto-poll", selection: $config.sessionPollMinutes) {
                    Text("Manual only (recommended)").tag(0)
                    Text("Every 5 minutes").tag(5)
                    Text("Every 10 minutes").tag(10)
                    Text("Every 15 minutes").tag(15)
                }
            }
        }
        .formStyle(.grouped)
    }

    private var terminalTab: some View {
        let effective = TerminalLauncher.resolveEffectiveTerminal(config.terminalPreference)
        return Form {
            Section("Interactive Session Terminal") {
                Picker("Launch shells, RDP & SFTP in", selection: $config.terminalPreference) {
                    ForEach(TerminalAppPreference.allCases) { term in
                        Text(term.displayName).tag(term)
                    }
                }

                HStack(spacing: 6) {
                    Circle()
                        .fill(Color.green)
                        .frame(width: 7, height: 7)
                    Text("Effective terminal: \(effective.displayName)")
                        .font(.caption)
                        .foregroundColor(.secondary)
                }

                if config.terminalPreference == .custom {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("Custom command template")
                            .font(.system(size: 12, weight: .medium))
                        TextField("open -na Ghostty --args -e sh -lc {cmd}", text: $config.customTerminalTemplate)
                            .textFieldStyle(.roundedBorder)
                            .font(.system(size: 11.5, design: .monospaced))
                        Text("Use `{cmd}` as placeholder for the safely POSIX-quoted `ssmbox` command.")
                            .font(.caption)
                            .foregroundColor(.secondary)
                    }
                }
            }

            Section("Tiled Grid Notes") {
                Text("When iTerm2 is selected (or detected via Auto), tiled Grid sessions open directly in a new isolated iTerm2 split-pane window. Other terminals launch `ssmbox grid` inside the chosen terminal so tmux or Terminal.app layouts work cleanly.")
                    .font(.caption)
                    .foregroundColor(.secondary)
            }
        }
        .formStyle(.grouped)
    }

    private var advancedTab: some View {
        let resolvedCLI = config.resolveCLI()

        return Form {
            Section("CLI & Configuration") {
                HStack(alignment: .center, spacing: 8) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("ssmbox CLI executable")
                            .font(.system(size: 12.5, weight: .medium))
                        Text(resolvedCLI.map { ConfigManager.abbreviateHomePath($0.displayPath) }
                             ?? "Not found — install `ssmbox` or locate binary")
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundColor(resolvedCLI == nil ? .red : .secondary)
                            .lineLimit(1)
                            .truncationMode(.head)
                            .textSelection(.enabled)
                    }
                    Spacer()
                    if !config.customCLIPath.isEmpty {
                        Button("Auto") {
                            _ = config.setCustomCLIPath("")
                            backend.refreshState()
                        }
                        .controlSize(.small)
                    }
                    Button("Locate…") {
                        onChooseCLI()
                    }
                    .controlSize(.small)
                }

                HStack(spacing: 8) {
                    Button("Quick Setup…") {
                        SetupWizardWindowController.shared.showWizard()
                    }

                    Button("Open config.yaml") {
                        let path = config.configFilePath
                        if FileManager.default.fileExists(atPath: path) {
                            NSWorkspace.shared.open(URL(fileURLWithPath: path))
                        } else {
                            let parent = (path as NSString).deletingLastPathComponent
                            try? FileManager.default.createDirectory(atPath: parent, withIntermediateDirectories: true)
                            NSWorkspace.shared.open(URL(fileURLWithPath: parent))
                        }
                    }

                    Button("Run Doctor") {
                        DoctorWindowController.shared.showDoctorWindow()
                    }

                    Button("Logs") {
                        LogWindowController.shared.showLogWindow()
                    }
                }
            }

            Section("About") {
                LabeledContent("Version", value: config.appVersionString)
                LabeledContent("Config file", value: config.displayConfigFilePath)
                    .font(.system(size: 11))
                LabeledContent("State directory", value: ConfigManager.abbreviateHomePath(config.stateDirPath))
                    .font(.system(size: 11))
            }
        }
        .formStyle(.grouped)
    }
}

public class PreferencesWindowController: NSWindowController {
    public static let shared = PreferencesWindowController()
    private let viewModel = PreferencesViewModel()

    private init() {
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 550, height: 500),
            styleMask: [.titled, .closable],
            backing: .buffered,
            defer: false
        )
        window.title = "Ssmbox Settings"
        window.center()
        super.init(window: window)

        let hosting = NSHostingController(rootView: PreferencesView(
            vm: viewModel,
            onChooseCLI: { [weak self] in self?.chooseCLIClicked() }
        ))
        window.contentViewController = hosting
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    public func showPreferences() {
        ConfigManager.shared.reloadExternalState()
        viewModel.launchAtLoginError = nil
        showWindow(nil)
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    private func chooseCLIClicked() {
        guard let window = self.window else { return }
        let panel = NSOpenPanel()
        panel.title = "Locate the `ssmbox` CLI executable"
        panel.message = "Select the executable `ssmbox` binary."
        panel.canChooseDirectories = false
        panel.canChooseFiles = true
        panel.allowsMultipleSelection = false

        panel.beginSheetModal(for: window) { response in
            guard response == .OK, let url = panel.url else { return }
            if ConfigManager.shared.setCustomCLIPath(url.path) {
                SsmboxBackend.shared.refreshState()
            } else {
                let alert = NSAlert()
                alert.messageText = "Not an executable file"
                alert.informativeText = "Choose an executable `ssmbox` binary."
                alert.alertStyle = .warning
                alert.beginSheetModal(for: window, completionHandler: nil)
            }
        }
    }
}
