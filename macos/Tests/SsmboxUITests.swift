import Foundation
import AppKit
import SwiftUI

private var failures = 0
private var checks = 0

private func expect(_ condition: @autoclosure () -> Bool, _ message: String, line: Int = #line) {
    checks += 1
    if !condition() {
        failures += 1
        fputs("FAIL [line \(line)]: \(message)\n", stderr)
    }
}

private func expectEqual<T: Equatable>(_ actual: T, _ expected: T, _ message: String = "", line: Int = #line) {
    checks += 1
    if actual != expected {
        failures += 1
        let suffix = message.isEmpty ? "" : " (\(message))"
        fputs("FAIL [line \(line)]: expected \(expected), got \(actual)\(suffix)\n", stderr)
    }
}

private func measureView<V: View>(_ view: V, proposedWidth: CGFloat? = nil) -> NSSize {
    let hosting = NSHostingView(rootView: view)
    if let w = proposedWidth {
        hosting.frame = NSRect(x: 0, y: 0, width: w, height: 1000)
    }
    hosting.layoutSubtreeIfNeeded()
    return hosting.fittingSize
}

private func noopPopoverActions() -> PopoverActions {
    PopoverActions(
        onClose: {},
        onOpenSessionsAndTunnels: { _ in },
        onOpenParameterStore: {},
        onOpenSetupWizard: {},
        onOpenDoctor: {},
        onOpenLogs: {},
        onOpenPreferences: {},
        onChooseCLI: {},
        onQuit: {}
    )
}

private func makeSyntheticSnapshot(
    instanceCount: Int,
    longNames: Bool = false,
    longProfiles: Bool = false,
    cacheExists: Bool = true
) -> AppStateSnapshot {
    let profiles = longProfiles
        ? [
            "aws-org-workload-production-cloudadministrator-eu",
            "aws-org-workload-staging-poweruser-eu",
            "aws-org-workload-development-developer-us",
            "aws-org-shared-services-readonly-global",
        ]
        : ["prod", "staging", "dev", "data-platform"]
    let regions = ["eu-west-1", "us-east-1", "eu-central-1"]
    var instances: [InstanceRecord] = []
    instances.reserveCapacity(instanceCount)

    for idx in 0..<instanceCount {
        let prof = profiles[idx % profiles.count]
        let reg = regions[idx % regions.count]
        let isWin = (idx % 3 == 0)
        let name: String
        if longNames {
            name = String(format: "AWS Application Migration Service Replication Server Long Name %04d", idx)
        } else {
            // Include duplicate ASG names to verify dedupe/rendering safety.
            name = (idx % 15 == 0)
                ? "\(prof)-asg-worker"
                : String(format: "%@-%@-%04d", prof, isWin ? "win-app" : "web", idx)
        }
        instances.append(
            InstanceRecord(
                id: String(format: "i-%017x", idx + 1),
                name: name,
                ip: "100.91.\((idx / 250) % 255).\((idx % 250) + 1)",
                instanceType: isWin ? "m6i.xlarge" : "m6i.large",
                state: idx % 12 == 0 ? "stopped" : "running",
                platform: isWin ? "Windows" : "Linux",
                azName: "\(reg)a",
                azId: "az1",
                profile: prof,
                region: reg,
                tags: ["Environment": idx % 2 == 0 ? "prod" : "staging", "Role": isWin ? "windows-app" : "web"]
            )
        )
    }

    let favorites: [StoredInstanceEntry] = instances.prefix(3).map { inst in
        StoredInstanceEntry(profile: inst.profile, region: inst.region, instance: inst)
    }
    let recent: [StoredInstanceEntry] = instances.prefix(4).map { inst in
        StoredInstanceEntry(profile: inst.profile, region: inst.region, instance: inst, timestamp: "2026-12-30T12:00:00Z")
    }
    let presets = [
        PortPreset(name: "Postgres", localPort: 5432, remotePort: 5432, remoteHost: "rds-primary.internal"),
        PortPreset(name: "Grafana", localPort: 3000, remotePort: 3000, remoteHost: nil),
    ]

    return AppStateSnapshot(
        version: "0.1.0",
        configExists: cacheExists,
        configPath: "~/.config/ssmbox/config.yaml",
        stateDir: "~/.ssmbox",
        profiles: profiles,
        availableAwsProfiles: profiles + ["sandbox"],
        regions: regions,
        defaultProfile: profiles[0],
        defaultRegion: "eu-west-1",
        cacheExpiryDays: 14,
        cache: CacheSummary(
            exists: cacheExists,
            path: "~/.ssmbox/instance_cache.json",
            count: instances.count,
            age: cacheExists ? "14m ago" : "never",
            valid: cacheExists,
            lastUpdated: cacheExists ? "2026-12-30T12:00:00Z" : nil
        ),
        favorites: favorites,
        recent: recent,
        presets: presets,
        lastGrid: instances.count >= 2 ? LastGridInfo(instances: Array(instances.prefix(2)), terminals: nil) : nil,
        instances: instances
    )
}

@main
enum SsmboxUITests {
    static func main() {
        let app = NSApplication.shared
        app.setActivationPolicy(.prohibited)

        let backend = SsmboxBackend.shared
        let tunnels = TunnelManager.shared
        let expectedW = Int(PopoverView.popoverWidth)
        let expectedBrowserH = Int(PopoverView.browserHeight)
        let expectedWelcomeH = Int(PopoverView.welcomeHeight)

        // 1. First-run welcome / empty cache state
        do {
            tunnels.applySyntheticTunnelsForTesting([])
            backend.applySyntheticStateForTesting(
                snapshot: makeSyntheticSnapshot(instanceCount: 0, cacheExists: false)
            )
            let vm = PopoverViewModel()
            let size = measureView(PopoverView(vm: vm, actions: noopPopoverActions()))
            expectEqual(Int(round(size.width)), expectedW, "Welcome popover width stays \(expectedW)pt")
            expectEqual(Int(round(size.height)), expectedWelcomeH, "Welcome popover height stays \(expectedWelcomeH)pt")
        }

        // 2. Typical 8-host state + active managed tunnels strip
        do {
            let snap = makeSyntheticSnapshot(instanceCount: 8)
            tunnels.applySyntheticTunnelsForTesting([
                ManagedTunnel(
                    instanceId: snap.instances[0].id,
                    instanceName: snap.instances[0].name,
                    profile: snap.instances[0].profile,
                    region: snap.instances[0].region,
                    localPort: 5432,
                    remotePort: 5432,
                    remoteHost: "rds-primary.internal",
                    presetName: "Postgres",
                    status: .running
                ),
            ])
            backend.applySyntheticStateForTesting(snapshot: snap)
            let vm = PopoverViewModel()
            let size = measureView(PopoverView(vm: vm, actions: noopPopoverActions()))
            expectEqual(Int(round(size.width)), expectedW, "8-host popover width stays \(expectedW)pt")
            expectEqual(Int(round(size.height)), expectedBrowserH, "8-host popover height stays \(expectedBrowserH)pt")
        }

        // 3. Scale stress test: 2,500 EC2 instances with 48-char enterprise SSO profiles & long names
        do {
            let snap2500 = makeSyntheticSnapshot(instanceCount: 2500, longNames: true, longProfiles: true)
            let jsonData = try! JSONEncoder().encode(snap2500)
            let t0 = CFAbsoluteTimeGetCurrent()
            let decoded = try! JSONDecoder().decode(AppStateSnapshot.self, from: jsonData)
            let decodeTime = CFAbsoluteTimeGetCurrent() - t0
            expectEqual(decoded.instances.count, 2500, "all 2,500 instances round-trip via Codable")
            expect(decodeTime < 1.0, "2,500-instance JSON decode < 1.0s (took \(decodeTime)s)")

            tunnels.applySyntheticTunnelsForTesting([])
            backend.applySyntheticStateForTesting(snapshot: decoded)

            let vm = PopoverViewModel()
            let tLayout = CFAbsoluteTimeGetCurrent()
            let fullSize = measureView(PopoverView(vm: vm, actions: noopPopoverActions()))
            let layoutTime = CFAbsoluteTimeGetCurrent() - tLayout
            expectEqual(Int(round(fullSize.width)), expectedW, "2,500-host popover width stays \(expectedW)pt")
            expectEqual(Int(round(fullSize.height)), expectedBrowserH, "2,500-host popover height stays fixed \(expectedBrowserH)pt")
            expect(layoutTime < 1.5, "2,500-host popover layout stays snappy (took \(layoutTime)s)")

            // Inline search narrowing 2,500 hosts -> 1 match -> 0 matches keeps popover height stable (no vertical jitter)
            vm.searchText = decoded.instances[1777].id
            let oneMatch = measureView(PopoverView(vm: vm, actions: noopPopoverActions()))
            expectEqual(Int(round(oneMatch.width)), expectedW, "1-match popover width stays \(expectedW)pt")
            expectEqual(Int(round(oneMatch.height)), expectedBrowserH, "1-match popover height stays stable \(expectedBrowserH)pt")

            vm.searchText = "definitely-not-a-host-zzzz"
            let zeroMatch = measureView(PopoverView(vm: vm, actions: noopPopoverActions()))
            expectEqual(Int(round(zeroMatch.width)), expectedW, "0-match popover width stays \(expectedW)pt")
            expectEqual(Int(round(zeroMatch.height)), expectedBrowserH, "0-match popover height stays stable \(expectedBrowserH)pt")

            // Profile filter selected with a 48-char SSO profile name never widens popover
            vm.searchText = ""
            vm.selectedProfile = decoded.profiles[0]
            let profFiltered = measureView(PopoverView(vm: vm, actions: noopPopoverActions()))
            expectEqual(Int(round(profFiltered.width)), expectedW, "48-char profile filter keeps width \(expectedW)pt")

            // Grid selection mode
            vm.selectedProfile = "__ALL__"
            vm.selectedTab = .grid
            vm.toggleGridSelection(decoded.instances[0].id)
            vm.toggleGridSelection(decoded.instances[1].id)
            let gridSize = measureView(PopoverView(vm: vm, actions: noopPopoverActions()))
            expectEqual(Int(round(gridSize.width)), expectedW, "Grid mode popover width stays \(expectedW)pt")
            expectEqual(Int(round(gridSize.height)), expectedBrowserH, "Grid mode popover height stays \(expectedBrowserH)pt")
        }

        // 4. Real PopoverController + NSPopover sizingOptions & contentSize sync regression check
        do {
            backend.applySyntheticStateForTesting(
                snapshot: makeSyntheticSnapshot(instanceCount: 0, cacheExists: false)
            )
            let ctrl = PopoverController(actions: noopPopoverActions())
            if let hosting = ctrl.popover.contentViewController as? NSHostingController<PopoverView> {
                expect(
                    hosting.sizingOptions.contains(.preferredContentSize),
                    "NSHostingController MUST enable .preferredContentSize so NSPopover never overflows above menu bar"
                )
            } else {
                expect(false, "PopoverController contentViewController must be NSHostingController<PopoverView>")
            }

            ctrl.syncContentSize()
            expectEqual(Int(round(ctrl.popover.contentSize.width)), expectedW, "PopoverController welcome width synced")
            expectEqual(Int(round(ctrl.popover.contentSize.height)), expectedWelcomeH, "PopoverController welcome height synced")

            backend.applySyntheticStateForTesting(
                snapshot: makeSyntheticSnapshot(instanceCount: 2500, longNames: true, longProfiles: true)
            )
            RunLoop.main.run(until: Date().addingTimeInterval(0.05))
            ctrl.syncContentSize()
            expectEqual(Int(round(ctrl.popover.contentSize.width)), expectedW, "PopoverController 2,500-host width synced")
            expectEqual(Int(round(ctrl.popover.contentSize.height)), expectedBrowserH, "PopoverController 2,500-host height synced")
        }

        // 5. Sessions & Tunnels window (both tabs, long enterprise profile names)
        do {
            let snap = makeSyntheticSnapshot(instanceCount: 20, longNames: true, longProfiles: true)
            let sessions = (0..<25).map { idx in
                ActiveSessionRecord(
                    sessionId: "user-00000000000\(idx)",
                    target: snap.instances[idx % snap.instances.count].id,
                    targetName: snap.instances[idx % snap.instances.count].name,
                    profile: snap.profiles[0],
                    region: "eu-west-1",
                    status: "Connected",
                    owner: "arn:aws:sts::111111111111:assumed-role/Ops/alice@example.com",
                    documentName: idx % 2 == 0 ? "Standard_Stream" : "AWS-StartPortForwardingSession",
                    startDate: "2026-12-30T11:40:00Z",
                    details: nil
                )
            }
            backend.applySyntheticStateForTesting(snapshot: snap, activeSessions: sessions)
            let vm = SessionsAndTunnelsViewModel()
            for tab in SessionsTunnelsTab.allCases {
                vm.selectedTab = tab
                let size = measureView(
                    SessionsAndTunnelsView(vm: vm, onConfirmTerminateSession: { _ in }),
                    proposedWidth: 760
                )
                expect(size.width >= 700, "SessionsAndTunnelsView (\(tab.rawValue)) respects minWidth 700 (got \(size.width))")
                expect(size.height >= 500, "SessionsAndTunnelsView (\(tab.rawValue)) respects minHeight 500 (got \(size.height))")
            }
        }

        // 6. Parameter Store window
        do {
            let vm = ParameterStoreViewModel()
            vm.selectedProfile = "aws-org-workload-production-cloudadministrator-eu"
            vm.selectedRegion = "eu-west-1"
            vm.pathPrefix = "/app/prod"
            vm.parameters = (0..<40).map { idx in
                ParameterRecord(
                    name: "/app/prod/service-\(idx)/\(idx % 2 == 0 ? "secret_key" : "endpoint")",
                    type: idx % 2 == 0 ? "SecureString" : "String",
                    value: idx % 2 == 0 ? "super-secret-value-\(idx)" : "https://svc-\(idx).internal",
                    version: idx + 1,
                    arn: nil,
                    lastModifiedDate: "2026-12-30 11:00:00"
                )
            }
            vm.selectedParamName = vm.parameters[0].name
            let size = measureView(ParameterStoreView(vm: vm), proposedWidth: 760)
            expect(size.width >= 680, "ParameterStoreView respects minWidth 680 (got \(size.width))")
            expect(size.height >= 460, "ParameterStoreView respects minHeight 460 (got \(size.height))")
        }

        // 7. Doctor window
        do {
            let report = DoctorReport(
                ok: true,
                checks: [
                    DoctorCheck(name: "Python", ok: true, fatal: true, detail: "3.12.9 (/usr/bin/python3)"),
                    DoctorCheck(name: "session-manager-plugin", ok: true, fatal: false, detail: "found at /usr/local/bin/session-manager-plugin"),
                    DoctorCheck(name: "TLS fail-closed", ok: true, fatal: true, detail: "unverified requests raise instead of warning"),
                ]
            )
            backend.applySyntheticStateForTesting(snapshot: makeSyntheticSnapshot(instanceCount: 4), doctorReport: report)
            let size = measureView(
                DoctorView(vm: DoctorViewModel(), onChooseCLI: {}, onOpenLogs: {}),
                proposedWidth: 640
            )
            expect(size.width >= 560, "DoctorView respects minWidth 560 (got \(size.width))")
            expect(size.height >= 380, "DoctorView respects minHeight 380 (got \(size.height))")
        }

        // 8. PreferencesView all 3 tabs + SetupWizardView
        do {
            let vm = PreferencesViewModel()
            for tab in SettingsTab.allCases {
                vm.selectedTab = tab
                let size = measureView(PreferencesView(vm: vm, onChooseCLI: {}))
                expectEqual(Int(round(size.width)), 550, "Settings \(tab.rawValue) width is 550pt")
                expectEqual(Int(round(size.height)), 500, "Settings \(tab.rawValue) height is 500pt")
            }

            let wizVM = SetupWizardViewModel()
            wizVM.loadFromSnapshot(makeSyntheticSnapshot(instanceCount: 4, longProfiles: true))
            let wizSize = measureView(SetupWizardView(vm: wizVM, onDismiss: {}))
            expectEqual(Int(round(wizSize.width)), 540, "SetupWizard width is 540pt")
            expectEqual(Int(round(wizSize.height)), 470, "SetupWizard height is 470pt")
        }

        if failures > 0 {
            fputs("\n\(failures) of \(checks) SsmboxApp UI & scale checks FAILED.\n", stderr)
            exit(1)
        }
        print("All \(checks) SsmboxApp UI & scale checks passed.")
    }
}
