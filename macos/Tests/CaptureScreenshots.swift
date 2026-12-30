import Foundation
import AppKit
import SwiftUI

private struct WindowChromeFrame<Content: View>: View {
    let title: String?
    let cornerRadius: CGFloat
    let content: Content

    init(title: String? = nil, cornerRadius: CGFloat = 12, @ViewBuilder content: () -> Content) {
        self.title = title
        self.cornerRadius = cornerRadius
        self.content = content()
    }

    var body: some View {
        VStack(spacing: 0) {
            if let title = title {
                ZStack {
                    Text(title)
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundColor(.primary.opacity(0.9))
                    HStack(spacing: 7) {
                        Circle().fill(Color(red: 1.0, green: 0.37, blue: 0.34)).frame(width: 11.5, height: 11.5)
                        Circle().fill(Color(red: 1.0, green: 0.74, blue: 0.18)).frame(width: 11.5, height: 11.5)
                        Circle().fill(Color(red: 0.16, green: 0.79, blue: 0.25)).frame(width: 11.5, height: 11.5)
                        Spacer()
                    }
                    .padding(.leading, 13)
                }
                .frame(height: 30)
                .background(Color(nsColor: .windowBackgroundColor))
                Divider()
            }
            content
        }
        .background(Color(nsColor: .windowBackgroundColor))
        .clipShape(RoundedRectangle(cornerRadius: cornerRadius, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                .stroke(Color.white.opacity(0.14), lineWidth: 1)
        )
        .shadow(color: Color.black.opacity(0.45), radius: 14, x: 0, y: 8)
        .padding(20)
    }
}

private func renderToRetinaPNG<V: View>(_ view: V, to outputURL: URL, width: CGFloat? = nil, height: CGFloat? = nil) throws {
    let dark = NSAppearance(named: .darkAqua)!
    let styledView = view
        .environment(\.colorScheme, .dark)
        .environment(\.controlActiveState, .key)
    let hosting = NSHostingView(rootView: styledView)
    hosting.appearance = dark

    let targetWidth = width ?? hosting.fittingSize.width
    hosting.frame = NSRect(x: 0, y: 0, width: targetWidth, height: height ?? 1000)
    hosting.layoutSubtreeIfNeeded()
    let fitted = hosting.fittingSize
    let finalSize = NSSize(
        width: width ?? ceil(fitted.width),
        height: height ?? ceil(fitted.height)
    )
    hosting.frame = NSRect(origin: .zero, size: finalSize)

    let window = NSWindow(
        contentRect: NSRect(origin: NSPoint(x: -10000, y: -10000), size: finalSize),
        styleMask: [.borderless],
        backing: .buffered,
        defer: false
    )
    window.appearance = dark
    window.backgroundColor = .clear
    window.isOpaque = false
    window.contentView = hosting
    window.displayIfNeeded()
    hosting.layoutSubtreeIfNeeded()

    RunLoop.main.run(until: Date().addingTimeInterval(0.15))
    hosting.layoutSubtreeIfNeeded()
    window.displayIfNeeded()

    let scale: CGFloat = 2.0
    let pxW = Int(ceil(finalSize.width * scale))
    let pxH = Int(ceil(finalSize.height * scale))
    guard let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil,
        pixelsWide: pxW,
        pixelsHigh: pxH,
        bitsPerSample: 8,
        samplesPerPixel: 4,
        hasAlpha: true,
        isPlanar: false,
        colorSpaceName: .deviceRGB,
        bytesPerRow: 0,
        bitsPerPixel: 0
    ) else {
        throw NSError(domain: "CaptureScreenshots", code: 1, userInfo: [NSLocalizedDescriptionKey: "Could not allocate bitmap"])
    }
    rep.size = finalSize

    dark.performAsCurrentDrawingAppearance {
        hosting.cacheDisplay(in: hosting.bounds, to: rep)
    }

    guard let pngData = rep.representation(using: .png, properties: [:]) else {
        throw NSError(domain: "CaptureScreenshots", code: 2, userInfo: [NSLocalizedDescriptionKey: "Could not encode PNG"])
    }
    try pngData.write(to: outputURL, options: .atomic)
    window.orderOut(nil)
}

@main
enum CaptureScreenshots {
    static func main() {
        guard CommandLine.arguments.count >= 2 else {
            fputs("Usage: CaptureScreenshots <output-dir>\n", stderr)
            exit(1)
        }
        let outDir = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
        try! FileManager.default.createDirectory(at: outDir, withIntermediateDirectories: true)

        let app = NSApplication.shared
        app.setActivationPolicy(.prohibited)
        app.appearance = NSAppearance(named: .darkAqua)

        let syntheticInstances: [InstanceRecord] = [
            InstanceRecord(
                id: "i-0a1b2c3d4e5f00001",
                name: "prod-api-01",
                ip: "10.10.1.14",
                instanceType: "m6i.large",
                state: "running",
                platform: "Linux",
                azName: "eu-west-1a",
                azId: "euw1-az1",
                profile: "prod",
                region: "eu-west-1",
                tags: ["Environment": "prod", "Role": "api"]
            ),
            InstanceRecord(
                id: "i-0a1b2c3d4e5f00002",
                name: "prod-db-bastion-01",
                ip: "10.10.4.22",
                instanceType: "t3.medium",
                state: "running",
                platform: "Linux",
                azName: "eu-west-1b",
                azId: "euw1-az2",
                profile: "prod",
                region: "eu-west-1",
                tags: ["Environment": "prod", "Role": "bastion"]
            ),
            InstanceRecord(
                id: "i-0a1b2c3d4e5f00003",
                name: "prod-win-erp-01",
                ip: "10.10.8.41",
                instanceType: "m6i.xlarge",
                state: "running",
                platform: "Windows",
                azName: "eu-west-1a",
                azId: "euw1-az1",
                profile: "prod",
                region: "eu-west-1",
                tags: ["Environment": "prod", "Role": "windows"]
            ),
            InstanceRecord(
                id: "i-0a1b2c3d4e5f00004",
                name: "staging-web-01",
                ip: "10.20.2.18",
                instanceType: "t3.large",
                state: "running",
                platform: "Linux",
                azName: "eu-west-1a",
                azId: "euw1-az1",
                profile: "staging",
                region: "eu-west-1",
                tags: ["Environment": "staging", "Role": "web"]
            ),
            InstanceRecord(
                id: "i-0a1b2c3d4e5f00005",
                name: "staging-win-jump-01",
                ip: "10.20.5.30",
                instanceType: "t3.large",
                state: "running",
                platform: "Windows",
                azName: "us-east-1a",
                azId: "use1-az1",
                profile: "staging",
                region: "us-east-1",
                tags: ["Environment": "staging", "Role": "jump"]
            ),
            InstanceRecord(
                id: "i-0a1b2c3d4e5f00006",
                name: "dev-worker-01",
                ip: "10.30.1.91",
                instanceType: "t3.medium",
                state: "running",
                platform: "Linux",
                azName: "eu-west-1c",
                azId: "euw1-az3",
                profile: "dev",
                region: "eu-west-1",
                tags: ["Environment": "dev", "Role": "worker"]
            ),
            InstanceRecord(
                id: "i-0a1b2c3d4e5f00007",
                name: "dev-analytics-02",
                ip: "10.30.3.44",
                instanceType: "r6i.large",
                state: "stopped",
                platform: "Linux",
                azName: "eu-central-1a",
                azId: "euc1-az1",
                profile: "dev",
                region: "eu-central-1",
                tags: ["Environment": "dev", "Role": "analytics"]
            ),
        ]

        let snapshot = AppStateSnapshot(
            version: "0.1.0",
            configExists: true,
            configPath: "~/.config/ssmbox/config.yaml",
            stateDir: "~/.ssmbox",
            profiles: ["prod", "staging", "dev"],
            availableAwsProfiles: ["prod", "staging", "dev", "sandbox"],
            regions: ["eu-west-1", "us-east-1", "eu-central-1"],
            defaultProfile: "dev",
            defaultRegion: "eu-west-1",
            cacheExpiryDays: 14,
            cache: CacheSummary(
                exists: true,
                path: "~/.ssmbox/instance_cache.json",
                count: 428,
                age: "18m ago",
                valid: true,
                lastUpdated: "2026-12-30T12:00:00Z"
            ),
            favorites: [
                StoredInstanceEntry(profile: "prod", region: "eu-west-1", instance: syntheticInstances[0]),
                StoredInstanceEntry(profile: "prod", region: "eu-west-1", instance: syntheticInstances[1]),
            ],
            recent: [
                StoredInstanceEntry(profile: "prod", region: "eu-west-1", instance: syntheticInstances[0], timestamp: "2026-12-30T11:55:00Z"),
                StoredInstanceEntry(profile: "staging", region: "eu-west-1", instance: syntheticInstances[3], timestamp: "2026-12-30T11:30:00Z"),
            ],
            presets: [
                PortPreset(name: "Postgres RDS", localPort: 5432, remotePort: 5432, remoteHost: "rds-primary.internal"),
                PortPreset(name: "Grafana UI", localPort: 3000, remotePort: 3000, remoteHost: nil),
                PortPreset(name: "Redis Cache", localPort: 6379, remotePort: 6379, remoteHost: "redis.internal"),
            ],
            lastGrid: LastGridInfo(instances: [syntheticInstances[0], syntheticInstances[3]], terminals: nil),
            instances: syntheticInstances
        )

        let activeSessions = [
            ActiveSessionRecord(
                sessionId: "alice-0a9b8c7d6e5f43210",
                target: "i-0a1b2c3d4e5f00001",
                targetName: "prod-api-01",
                profile: "prod",
                region: "eu-west-1",
                status: "Connected",
                owner: "arn:aws:sts::111111111111:assumed-role/PowerUser/alice@example.com",
                documentName: "Standard_Stream",
                startDate: "2026-12-30T11:48:00Z",
                details: nil
            ),
        ]

        TunnelManager.shared.applySyntheticTunnelsForTesting([
            ManagedTunnel(
                instanceId: "i-0a1b2c3d4e5f00002",
                instanceName: "prod-db-bastion-01",
                profile: "prod",
                region: "eu-west-1",
                localPort: 5432,
                remotePort: 5432,
                remoteHost: "rds-primary.internal",
                presetName: "Postgres RDS",
                status: .running
            ),
        ])

        SsmboxBackend.shared.applySyntheticStateForTesting(
            snapshot: snapshot,
            activeSessions: activeSessions
        )

        do {
            // 1. Menu-bar Popover
            let popVM = PopoverViewModel()
            let popActions = PopoverActions(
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
            let popoverFramed = WindowChromeFrame(title: nil, cornerRadius: 12) {
                PopoverView(vm: popVM, actions: popActions)
            }
            try renderToRetinaPNG(popoverFramed, to: outDir.appendingPathComponent("app-popover.png"))

            // 2. Sessions & Tunnels Window
            let stVM = SessionsAndTunnelsViewModel()
            stVM.selectedTab = .tunnels
            stVM.selectedInstanceId = syntheticInstances[1].id
            stVM.localPortText = "3000"
            stVM.remotePortText = "3000"
            let stFramed = WindowChromeFrame(title: "Ssmbox — Sessions & Tunnels", cornerRadius: 11) {
                SessionsAndTunnelsView(vm: stVM, onConfirmTerminateSession: { _ in })
                    .frame(width: 760, height: 550)
            }
            try renderToRetinaPNG(stFramed, to: outDir.appendingPathComponent("app-sessions-tunnels.png"))

            // 3. Parameter Store Window
            let paramVM = ParameterStoreViewModel()
            paramVM.selectedProfile = "prod"
            paramVM.selectedRegion = "eu-west-1"
            paramVM.pathPrefix = "/app/prod"
            paramVM.parameters = [
                ParameterRecord(
                    name: "/app/prod/database/password",
                    type: "SecureString",
                    value: "synthetic-demo-value-never-real",
                    version: 4,
                    arn: nil,
                    lastModifiedDate: "2026-12-28 09:14:22"
                ),
                ParameterRecord(
                    name: "/app/prod/database/host",
                    type: "String",
                    value: "rds-primary.internal",
                    version: 2,
                    arn: nil,
                    lastModifiedDate: "2026-12-15 16:40:10"
                ),
                ParameterRecord(
                    name: "/app/prod/api/rate_limit_rpm",
                    type: "String",
                    value: "1200",
                    version: 7,
                    arn: nil,
                    lastModifiedDate: "2026-12-22 11:05:00"
                ),
                ParameterRecord(
                    name: "/app/prod/api/signing_key",
                    type: "SecureString",
                    value: "synthetic-demo-signing-key",
                    version: 2,
                    arn: nil,
                    lastModifiedDate: "2026-12-01 08:30:00"
                ),
                ParameterRecord(
                    name: "/app/prod/feature_flags",
                    type: "StringList",
                    value: "dark-mode,batch-export,canary",
                    version: 9,
                    arn: nil,
                    lastModifiedDate: "2026-12-29 14:20:45"
                ),
            ]
            paramVM.selectedParamName = "/app/prod/database/password"
            let paramFramed = WindowChromeFrame(title: "Ssmbox — Parameter Store", cornerRadius: 11) {
                ParameterStoreView(vm: paramVM)
                    .frame(width: 740, height: 470)
            }
            try renderToRetinaPNG(paramFramed, to: outDir.appendingPathComponent("app-params.png"))

            print("Captured Ssmbox.app screenshots to \(outDir.path)")
        } catch {
            fputs("Screenshot capture failed: \(error)\n", stderr)
            exit(1)
        }
    }
}
