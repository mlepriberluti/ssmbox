import Foundation
import AppKit
import Combine

public class AppDelegate: NSObject, NSApplicationDelegate {
    private var statusItem: NSStatusItem?
    private var popoverController: PopoverController?
    private var cancellables: Set<AnyCancellable> = []

    public func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)

        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        self.statusItem = item

        if let button = item.button {
            button.target = self
            button.action = #selector(statusItemClicked(_:))
            button.sendAction(on: [.leftMouseUp, .rightMouseUp])
        }

        let actions = PopoverActions(
            onClose: {},
            onOpenSessionsAndTunnels: { target in
                SessionsAndTunnelsWindowController.shared.showWindow(preselectedInstance: target)
            },
            onOpenParameterStore: {
                ParameterStoreWindowController.shared.showWindow()
            },
            onOpenSetupWizard: {
                SetupWizardWindowController.shared.showWizard()
            },
            onOpenDoctor: {
                DoctorWindowController.shared.showDoctorWindow()
            },
            onOpenLogs: {
                LogWindowController.shared.showLogWindow()
            },
            onOpenPreferences: {
                PreferencesWindowController.shared.showPreferences()
            },
            onChooseCLI: {
                PreferencesWindowController.shared.showPreferences()
            },
            onQuit: {
                NSApp.terminate(nil)
            }
        )
        self.popoverController = PopoverController(actions: actions)

        bindStatusItemUpdates()
        updateStatusItemAppearance()

        SsmboxBackend.shared.startLifecycleObservers()
        SsmboxBackend.shared.refreshState()
    }

    public func applicationWillTerminate(_ notification: Notification) {
        SsmboxBackend.shared.stopLifecycleObservers()
        TunnelManager.shared.stopAllTunnelsSynchronously()
        ProcessRunner.shared.terminateAllTrackedProcesses()
    }

    private func bindStatusItemUpdates() {
        let backend = SsmboxBackend.shared
        let tunnels = TunnelManager.shared
        let config = ConfigManager.shared

        Publishers.MergeMany(
            backend.$snapshot.map { _ in () }.eraseToAnyPublisher(),
            backend.$activeSessions.map { _ in () }.eraseToAnyPublisher(),
            backend.$activeOperation.map { _ in () }.eraseToAnyPublisher(),
            backend.$lastStateError.map { _ in () }.eraseToAnyPublisher(),
            tunnels.$tunnels.map { _ in () }.eraseToAnyPublisher(),
            config.$menuBarDisplayStyle.map { _ in () }.eraseToAnyPublisher(),
            config.$customCLIPath.map { _ in () }.eraseToAnyPublisher()
        )
        .receive(on: DispatchQueue.main)
        .sink { [weak self] _ in
            self?.updateStatusItemAppearance()
        }
        .store(in: &cancellables)
    }

    private func updateStatusItemAppearance() {
        guard let button = statusItem?.button else { return }
        let backend = SsmboxBackend.shared
        let visualState = backend.menuBarVisualState
        button.image = MenuBarIconRenderer.renderIcon(state: visualState)
        button.imagePosition = .imageLeading

        let title = MenuBarIconRenderer.formattedTitle(
            style: ConfigManager.shared.menuBarDisplayStyle,
            activeTunnels: TunnelManager.shared.activeTunnelCount,
            activeSessions: backend.activeSessions.count,
            isRefreshing: backend.activeOperation == .refreshingCache
        )
        button.title = title
        button.toolTip = buildTooltip()
    }

    private func buildTooltip() -> String {
        let backend = SsmboxBackend.shared
        let count = backend.snapshot.cache.count
        let tunnels = TunnelManager.shared.activeTunnelCount
        let sessions = backend.activeSessions.count
        var parts = ["Ssmbox (\(count) cached hosts)"]
        if tunnels > 0 { parts.append("\(tunnels) active tunnel\(tunnels == 1 ? "" : "s")") }
        if sessions > 0 { parts.append("\(sessions) active SSM session\(sessions == 1 ? "" : "s")") }
        return parts.joined(separator: " · ")
    }

    @objc private func statusItemClicked(_ sender: NSStatusBarButton) {
        guard let event = NSApp.currentEvent else {
            popoverController?.toggle(relativeTo: sender)
            return
        }
        if event.type == .rightMouseUp || event.modifierFlags.contains(.control) {
            popoverController?.close()
            showContextMenu(from: sender)
        } else {
            popoverController?.toggle(relativeTo: sender)
        }
    }

    private func showContextMenu(from button: NSStatusBarButton) {
        let menu = NSMenu()
        let backend = SsmboxBackend.shared
        let snap = backend.snapshot

        let header = NSMenuItem(
            title: "Ssmbox · \(snap.cache.count) cached host\(snap.cache.count == 1 ? "" : "s")",
            action: nil,
            keyEquivalent: ""
        )
        header.isEnabled = false
        menu.addItem(header)

        if !snap.favorites.isEmpty {
            menu.addItem(.separator())
            let favHeader = NSMenuItem(title: "Quick Connect — Favorites", action: nil, keyEquivalent: "")
            favHeader.isEnabled = false
            menu.addItem(favHeader)
            for entry in snap.favorites.prefix(6) {
                let inst = entry.resolvedInstance
                let item = NSMenuItem(
                    title: "★ \(inst.displayName) (\(inst.profile)/\(inst.region))",
                    action: #selector(quickConnectInstance(_:)),
                    keyEquivalent: ""
                )
                item.target = self
                item.representedObject = inst
                menu.addItem(item)
            }
        }

        if !snap.recent.isEmpty {
            menu.addItem(.separator())
            let recentHeader = NSMenuItem(title: "Recent Connections", action: nil, keyEquivalent: "")
            recentHeader.isEnabled = false
            menu.addItem(recentHeader)
            for entry in snap.recent.prefix(5) {
                let inst = entry.resolvedInstance
                let item = NSMenuItem(
                    title: "\(inst.displayName) (\(inst.id))",
                    action: #selector(quickConnectInstance(_:)),
                    keyEquivalent: ""
                )
                item.target = self
                item.representedObject = inst
                menu.addItem(item)
            }
        }

        let activeTunnels = TunnelManager.shared.activeTunnels
        if !activeTunnels.isEmpty {
            menu.addItem(.separator())
            let stopAll = NSMenuItem(
                title: "Stop All \(activeTunnels.count) Active Tunnel\(activeTunnels.count == 1 ? "" : "s")",
                action: #selector(stopAllTunnelsClicked),
                keyEquivalent: ""
            )
            stopAll.target = self
            menu.addItem(stopAll)
        }

        menu.addItem(.separator())

        let refreshItem = NSMenuItem(title: "Refresh Instance Cache", action: #selector(refreshCacheClicked), keyEquivalent: "r")
        refreshItem.target = self
        refreshItem.isEnabled = !backend.isRunningOperation
        menu.addItem(refreshItem)

        let tunnelsItem = NSMenuItem(title: "Sessions & Tunnels…", action: #selector(openSessionsAndTunnelsClicked), keyEquivalent: "")
        tunnelsItem.target = self
        menu.addItem(tunnelsItem)

        let paramsItem = NSMenuItem(title: "Parameter Store…", action: #selector(openParamsClicked), keyEquivalent: "")
        paramsItem.target = self
        menu.addItem(paramsItem)

        menu.addItem(.separator())

        let doctorItem = NSMenuItem(title: "Diagnostics (Doctor)…", action: #selector(openDoctorClicked), keyEquivalent: "")
        doctorItem.target = self
        menu.addItem(doctorItem)

        let logsItem = NSMenuItem(title: "Execution Logs…", action: #selector(openLogsClicked), keyEquivalent: "")
        logsItem.target = self
        menu.addItem(logsItem)

        let prefsItem = NSMenuItem(title: "Settings…", action: #selector(openPreferencesClicked), keyEquivalent: ",")
        prefsItem.target = self
        menu.addItem(prefsItem)

        menu.addItem(.separator())

        let quitItem = NSMenuItem(title: "Quit Ssmbox", action: #selector(quitClicked), keyEquivalent: "q")
        quitItem.target = self
        menu.addItem(quitItem)

        statusItem?.menu = menu
        button.performClick(nil)
        statusItem?.menu = nil
    }

    @objc private func quickConnectInstance(_ sender: NSMenuItem) {
        guard let inst = sender.representedObject as? InstanceRecord else { return }
        _ = TerminalLauncher.launchShell(instance: inst)
    }

    @objc private func stopAllTunnelsClicked() {
        for tunnel in TunnelManager.shared.activeTunnels {
            TunnelManager.shared.stopTunnel(id: tunnel.id)
        }
    }

    @objc private func refreshCacheClicked() {
        SsmboxBackend.shared.refreshCache()
    }

    @objc private func openSessionsAndTunnelsClicked() {
        SessionsAndTunnelsWindowController.shared.showWindow(preselectedInstance: nil)
    }

    @objc private func openParamsClicked() {
        ParameterStoreWindowController.shared.showWindow()
    }

    @objc private func openDoctorClicked() {
        DoctorWindowController.shared.showDoctorWindow()
    }

    @objc private func openLogsClicked() {
        LogWindowController.shared.showLogWindow()
    }

    @objc private func openPreferencesClicked() {
        PreferencesWindowController.shared.showPreferences()
    }

    @objc private func quitClicked() {
        NSApp.terminate(nil)
    }
}
