import Foundation
import AppKit
import SwiftUI

public final class PopoverController: NSObject, NSPopoverDelegate {
    private let popover: NSPopover
    private let viewModel: PopoverViewModel
    private var globalMonitor: Any?

    public init(actions: PopoverActions) {
        self.popover = NSPopover()
        self.viewModel = PopoverViewModel()
        super.init()

        let wrappedActions = PopoverActions(
            onClose: { [weak self] in
                self?.close()
                actions.onClose()
            },
            onOpenSessionsAndTunnels: actions.onOpenSessionsAndTunnels,
            onOpenParameterStore: actions.onOpenParameterStore,
            onOpenSetupWizard: actions.onOpenSetupWizard,
            onOpenDoctor: actions.onOpenDoctor,
            onOpenLogs: actions.onOpenLogs,
            onOpenPreferences: actions.onOpenPreferences,
            onChooseCLI: actions.onChooseCLI,
            onQuit: actions.onQuit
        )

        let hosting = NSHostingController(rootView: PopoverView(vm: viewModel, actions: wrappedActions))
        popover.contentViewController = hosting
        popover.behavior = .transient
        popover.animates = true
        popover.delegate = self
    }

    public var isShown: Bool {
        popover.isShown
    }

    public func toggle(relativeTo button: NSStatusBarButton) {
        if popover.isShown {
            close()
        } else {
            show(relativeTo: button)
        }
    }

    public func show(relativeTo button: NSStatusBarButton) {
        NSApp.activate(ignoringOtherApps: true)
        popover.show(relativeTo: button.bounds, of: button, preferredEdge: .minY)
        popover.contentViewController?.view.window?.makeKey()
        startClickOutsideMonitor()
        SsmboxBackend.shared.refreshState()
    }

    public func close() {
        popover.performClose(nil)
        stopClickOutsideMonitor()
    }

    public func popoverDidClose(_ notification: Notification) {
        stopClickOutsideMonitor()
    }

    private func startClickOutsideMonitor() {
        stopClickOutsideMonitor()
        globalMonitor = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown]) { [weak self] _ in
            if self?.popover.isShown == true {
                self?.close()
            }
        }
    }

    private func stopClickOutsideMonitor() {
        if let monitor = globalMonitor {
            NSEvent.removeMonitor(monitor)
            globalMonitor = nil
        }
    }
}
