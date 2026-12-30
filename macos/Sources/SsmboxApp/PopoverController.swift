import Foundation
import AppKit
import SwiftUI

public final class PopoverController: NSObject, NSPopoverDelegate {
    public let popover: NSPopover
    public let viewModel: PopoverViewModel
    private let hostingController: NSHostingController<PopoverView>
    private var globalMonitor: Any?

    public init(actions: PopoverActions) {
        let pop = NSPopover()
        pop.behavior = .transient
        pop.animates = true

        let vm = PopoverViewModel()
        self.popover = pop
        self.viewModel = vm

        var controllerRef: PopoverController?
        let wrappedActions = PopoverActions(
            onClose: {
                controllerRef?.close()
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

        let hosting = NSHostingController(rootView: PopoverView(vm: vm, actions: wrappedActions))
        hosting.sizingOptions = .preferredContentSize
        pop.contentViewController = hosting
        pop.contentSize = NSSize(width: PopoverView.popoverWidth, height: PopoverView.browserHeight)
        self.hostingController = hosting

        super.init()
        controllerRef = self
        pop.delegate = self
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
        syncContentSize()
        NSApp.activate(ignoringOtherApps: true)
        popover.show(relativeTo: button.bounds, of: button, preferredEdge: .minY)
        popover.contentViewController?.view.window?.makeKey()
        startClickOutsideMonitor()
        if !SsmboxBackend.shared.isRunningOperation {
            SsmboxBackend.shared.refreshState()
        }
    }

    public func syncContentSize() {
        hostingController.view.layoutSubtreeIfNeeded()
        let fitted = hostingController.view.fittingSize
        let width = fitted.width > 0 ? fitted.width : PopoverView.popoverWidth
        let height = fitted.height > 0 ? fitted.height : PopoverView.browserHeight
        popover.contentSize = NSSize(width: ceil(width), height: ceil(height))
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
