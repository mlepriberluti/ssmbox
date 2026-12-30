import Foundation
import AppKit
import SwiftUI
import Combine

public enum SessionsTunnelsTab: String, CaseIterable, Identifiable {
    case tunnels = "Local Tunnels & Presets"
    case sessions = "Active AWS SSM Sessions"

    public var id: String { rawValue }
}

public final class SessionsAndTunnelsViewModel: ObservableObject {
    @Published public var selectedTab: SessionsTunnelsTab = .tunnels
    @Published public var targetSearch: String = ""
    @Published public var selectedInstanceId: String = ""
    @Published public var localPortText: String = "5432"
    @Published public var remoteHostText: String = ""
    @Published public var remotePortText: String = "5432"
    @Published public var newPresetName: String = ""
    @Published public var formError: String? = nil
    @Published public var sessionProfileFilter: String = "__ALL__"
    @Published public var sessionRegionFilter: String = "__ALL__"
    @Published public var copiedEndpointId: UUID? = nil

    public init() {}

    public func preselect(_ instance: InstanceRecord?) {
        guard let inst = instance else { return }
        selectedTab = .tunnels
        selectedInstanceId = inst.id
        targetSearch = inst.displayName
    }

    public func applyPreset(_ preset: PortPreset) {
        localPortText = "\(preset.localPort)"
        remotePortText = "\(preset.remotePort)"
        remoteHostText = preset.remoteHost ?? ""
    }
}

public struct SessionsAndTunnelsView: View {
    @ObservedObject private var backend = SsmboxBackend.shared
    @ObservedObject private var tunnelManager = TunnelManager.shared
    @ObservedObject public var vm: SessionsAndTunnelsViewModel

    public let onConfirmTerminateSession: (ActiveSessionRecord) -> Void

    public init(
        vm: SessionsAndTunnelsViewModel,
        onConfirmTerminateSession: @escaping (ActiveSessionRecord) -> Void
    ) {
        self.vm = vm
        self.onConfirmTerminateSession = onConfirmTerminateSession
    }

    private var matchingTargetInstances: [InstanceRecord] {
        InstanceFilterEngine.filter(
            instances: backend.snapshot.instances,
            query: vm.targetSearch,
            profileFilter: nil,
            platformFilter: .all,
            favoriteIDs: backend.snapshot.favoriteIDs,
            maxVisible: 25
        ).visible
    }

    private var resolvedSelectedInstance: InstanceRecord? {
        if let exact = backend.snapshot.instances.first(where: { $0.id == vm.selectedInstanceId }) {
            return exact
        }
        return matchingTargetInstances.first
    }

    public var body: some View {
        VStack(spacing: 0) {
            headerBar
            Divider()
            if vm.selectedTab == .tunnels {
                tunnelsTabBody
            } else {
                sessionsTabBody
            }
        }
        .frame(minWidth: 700, minHeight: 500)
    }

    private var headerBar: some View {
        HStack(spacing: 12) {
            Picker("", selection: $vm.selectedTab) {
                Text("Local Tunnels (\(tunnelManager.activeTunnelCount))").tag(SessionsTunnelsTab.tunnels)
                Text("Active AWS Sessions (\(backend.activeSessions.count))").tag(SessionsTunnelsTab.sessions)
            }
            .labelsHidden()
            .pickerStyle(.segmented)
            .frame(maxWidth: 420)

            Spacer()

            if vm.selectedTab == .sessions {
                Button {
                    backend.refreshSessions(
                        profile: vm.sessionProfileFilter == "__ALL__" ? nil : vm.sessionProfileFilter,
                        region: vm.sessionRegionFilter == "__ALL__" ? nil : vm.sessionRegionFilter
                    )
                } label: {
                    if backend.activeOperation == .refreshingSessions {
                        ProgressView().controlSize(.small)
                    } else {
                        Label("Refresh Sessions", systemImage: "arrow.clockwise")
                    }
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.small)
                .disabled(backend.isRunningOperation)
            } else if tunnelManager.tunnels.contains(where: { !$0.status.isActive }) {
                Button("Clear Stopped") {
                    tunnelManager.clearInactiveTunnels()
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .background(Color(nsColor: .windowBackgroundColor))
    }

    // MARK: - Local Tunnels & Presets Tab

    private var tunnelsTabBody: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                startTunnelCard
                managedTunnelsCard
                savedPresetsCard
            }
            .padding(14)
        }
    }

    private var startTunnelCard: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Label("Start Local Port Forward", systemImage: "arrow.left.arrow.right.circle.fill")
                    .font(.system(size: 13, weight: .semibold))
                Spacer()
                if !backend.snapshot.presets.isEmpty {
                    Menu("Fill from Preset…") {
                        ForEach(backend.snapshot.presets) { preset in
                            Button("\(preset.name) — \(preset.summary)") {
                                vm.applyPreset(preset)
                            }
                        }
                    }
                    .controlSize(.small)
                }
            }

            HStack(spacing: 8) {
                VStack(alignment: .leading, spacing: 3) {
                    Text("Filter target host")
                        .font(.system(size: 10.5))
                        .foregroundColor(.secondary)
                    TextField("Search name, ID, IP…", text: $vm.targetSearch)
                        .textFieldStyle(.roundedBorder)
                        .controlSize(.small)
                }
                .frame(width: 210)

                VStack(alignment: .leading, spacing: 3) {
                    Text("Target EC2 instance")
                        .font(.system(size: 10.5))
                        .foregroundColor(.secondary)
                    Picker("", selection: Binding(
                        get: { resolvedSelectedInstance?.id ?? "" },
                        set: { vm.selectedInstanceId = $0 }
                    )) {
                        if matchingTargetInstances.isEmpty {
                            Text("No matching cached hosts").tag("")
                        } else {
                            ForEach(matchingTargetInstances) { inst in
                                Text("\(inst.displayName) (\(inst.id) · \(inst.profile))").tag(inst.id)
                            }
                        }
                    }
                    .labelsHidden()
                    .controlSize(.small)
                }
            }

            HStack(spacing: 8) {
                VStack(alignment: .leading, spacing: 3) {
                    Text("Local port")
                        .font(.system(size: 10.5))
                        .foregroundColor(.secondary)
                    TextField("5432", text: $vm.localPortText)
                        .textFieldStyle(.roundedBorder)
                        .controlSize(.small)
                }
                .frame(width: 90)

                VStack(alignment: .leading, spacing: 3) {
                    Text("Remote host (optional — for RDS/ALB)")
                        .font(.system(size: 10.5))
                        .foregroundColor(.secondary)
                    TextField("Leave blank for instance localhost", text: $vm.remoteHostText)
                        .textFieldStyle(.roundedBorder)
                        .controlSize(.small)
                }

                VStack(alignment: .leading, spacing: 3) {
                    Text("Remote port")
                        .font(.system(size: 10.5))
                        .foregroundColor(.secondary)
                    TextField("5432", text: $vm.remotePortText)
                        .textFieldStyle(.roundedBorder)
                        .controlSize(.small)
                }
                .frame(width: 90)
            }

            if let err = vm.formError {
                Text(err)
                    .font(.system(size: 11))
                    .foregroundColor(.red)
            }

            HStack(spacing: 8) {
                Button {
                    startTunnelFromForm()
                } label: {
                    Label("Start Tunnel", systemImage: "play.fill")
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.small)
                .disabled(resolvedSelectedInstance == nil)

                Divider().frame(height: 18)

                TextField("Preset name (e.g. Postgres)", text: $vm.newPresetName)
                    .textFieldStyle(.roundedBorder)
                    .controlSize(.small)
                    .frame(width: 190)

                Button("Save Preset") {
                    savePresetFromForm()
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
                .disabled(vm.newPresetName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || backend.isRunningOperation)

                Spacer()
            }
        }
        .padding(12)
        .background(RoundedRectangle(cornerRadius: 8).fill(Color(nsColor: .controlBackgroundColor).opacity(0.6)))
        .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color(nsColor: .separatorColor).opacity(0.55), lineWidth: 0.75))
    }

    private var managedTunnelsCard: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Managed Local Tunnels")
                .font(.system(size: 12.5, weight: .semibold))

            if tunnelManager.tunnels.isEmpty {
                Text("No managed port-forwarding tunnels running. Start one above or via a host's ••• menu in the popover. Active tunnels are automatically stopped when you quit Ssmbox.")
                    .font(.system(size: 11.5))
                    .foregroundColor(.secondary)
                    .padding(.vertical, 6)
            } else {
                ForEach(tunnelManager.tunnels) { tunnel in
                    tunnelRow(tunnel)
                }
            }
        }
        .padding(12)
        .background(RoundedRectangle(cornerRadius: 8).fill(Color(nsColor: .controlBackgroundColor).opacity(0.45)))
        .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color(nsColor: .separatorColor).opacity(0.5), lineWidth: 0.75))
    }

    private func tunnelRow(_ tunnel: ManagedTunnel) -> some View {
        let dotColor: Color = {
            switch tunnel.status {
            case .running: return .green
            case .starting: return .orange
            case .stopped: return .gray
            case .failed: return .red
            }
        }()

        return HStack(spacing: 10) {
            Circle().fill(dotColor).frame(width: 8, height: 8)

            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(tunnel.localEndpoint)
                        .font(.system(size: 12, weight: .semibold, design: .monospaced))
                    Image(systemName: "arrow.right")
                        .font(.system(size: 10))
                        .foregroundColor(.secondary)
                    Text(tunnel.remoteEndpoint)
                        .font(.system(size: 11.5, design: .monospaced))
                        .lineLimit(1)
                        .truncationMode(.middle)
                    if let preset = tunnel.presetName {
                        Text(preset)
                            .font(.system(size: 9.5, weight: .semibold))
                            .padding(.horizontal, 5)
                            .padding(.vertical, 1)
                            .background(Capsule().fill(Color.accentColor.opacity(0.15)))
                    }
                }
                HStack(spacing: 6) {
                    Text("\(tunnel.instanceName) (\(tunnel.instanceId)) · \(tunnel.profile)/\(tunnel.region)")
                    Text("·")
                    Text(tunnel.status.label)
                        .foregroundColor(dotColor)
                }
                .font(.system(size: 10.5))
                .foregroundColor(.secondary)
                .lineLimit(1)
            }

            Spacer()

            Button {
                let pb = NSPasteboard.general
                pb.clearContents()
                pb.setString(tunnel.localEndpoint, forType: .string)
                vm.copiedEndpointId = tunnel.id
                DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) {
                    if vm.copiedEndpointId == tunnel.id { vm.copiedEndpointId = nil }
                }
            } label: {
                Label(vm.copiedEndpointId == tunnel.id ? "Copied" : "Copy", systemImage: vm.copiedEndpointId == tunnel.id ? "checkmark" : "doc.on.doc")
            }
            .buttonStyle(.bordered)
            .controlSize(.small)

            if tunnel.status.isActive {
                Button("Stop", role: .destructive) {
                    tunnelManager.stopTunnel(id: tunnel.id)
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
            }
        }
        .padding(8)
        .background(RoundedRectangle(cornerRadius: 6).fill(Color(nsColor: .windowBackgroundColor).opacity(0.7)))
    }

    private var savedPresetsCard: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Saved Port Presets (\(backend.snapshot.presets.count))")
                .font(.system(size: 12.5, weight: .semibold))

            if backend.snapshot.presets.isEmpty {
                Text("No saved presets yet. Enter ports above and click Save Preset to reuse them in both the app and `ssmbox forward --preset`.")
                    .font(.system(size: 11.5))
                    .foregroundColor(.secondary)
            } else {
                ForEach(backend.snapshot.presets) { preset in
                    HStack {
                        VStack(alignment: .leading, spacing: 1) {
                            Text(preset.name)
                                .font(.system(size: 12, weight: .medium))
                            Text(preset.summary)
                                .font(.system(size: 11, design: .monospaced))
                                .foregroundColor(.secondary)
                        }
                        Spacer()
                        Button("Use") {
                            vm.applyPreset(preset)
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.small)

                        Button(role: .destructive) {
                            backend.removePreset(name: preset.name)
                        } label: {
                            Image(systemName: "trash")
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                        .disabled(backend.isRunningOperation)
                    }
                    .padding(.vertical, 3)
                }
            }
        }
        .padding(12)
        .background(RoundedRectangle(cornerRadius: 8).fill(Color(nsColor: .controlBackgroundColor).opacity(0.45)))
        .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color(nsColor: .separatorColor).opacity(0.5), lineWidth: 0.75))
    }

    // MARK: - Active AWS SSM Sessions Tab

    private var sessionsTabBody: some View {
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                Picker("Profile", selection: $vm.sessionProfileFilter) {
                    Text("All configured profiles").tag("__ALL__")
                    ForEach(backend.snapshot.allKnownProfiles, id: \.self) { p in
                        Text(p).tag(p)
                    }
                }
                .controlSize(.small)
                .frame(maxWidth: 230)

                Picker("Region", selection: $vm.sessionRegionFilter) {
                    Text("All configured regions").tag("__ALL__")
                    ForEach(backend.snapshot.regions, id: \.self) { r in
                        Text(r).tag(r)
                    }
                }
                .controlSize(.small)
                .frame(maxWidth: 200)

                Spacer()

                if let loadedAt = backend.sessionsLoadedAt {
                    let fmt: DateFormatter = {
                        let f = DateFormatter()
                        f.timeStyle = .medium
                        return f
                    }()
                    Text("Updated \(fmt.string(from: loadedAt))")
                        .font(.system(size: 11))
                        .foregroundColor(.secondary)
                }
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 8)
            .background(Color(nsColor: .controlBackgroundColor).opacity(0.4))

            Divider()

            if let err = backend.sessionsError {
                HStack(spacing: 6) {
                    Image(systemName: "exclamationmark.triangle.fill").foregroundColor(.orange)
                    Text(err)
                        .font(.system(size: 11))
                        .foregroundColor(.secondary)
                        .lineLimit(2)
                    Spacer()
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 6)
                .background(Color.orange.opacity(0.08))
                Divider()
            }

            if backend.activeSessions.isEmpty {
                VStack(spacing: 8) {
                    Spacer()
                    Image(systemName: "antenna.radiowaves.left.and.right")
                        .font(.system(size: 24))
                        .foregroundColor(.secondary)
                    Text(backend.sessionsLoadedAt == nil
                         ? "Click Refresh Sessions to inspect live AWS SSM sessions."
                         : "No active AWS SSM sessions found.")
                        .font(.system(size: 12.5))
                        .foregroundColor(.secondary)
                    Spacer()
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollView {
                    LazyVStack(spacing: 6) {
                        ForEach(backend.activeSessions) { session in
                            sessionRow(session)
                        }
                    }
                    .padding(14)
                }
            }
        }
    }

    private func sessionRow(_ session: ActiveSessionRecord) -> some View {
        HStack(spacing: 10) {
            Circle().fill(Color.green).frame(width: 8, height: 8)
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(session.displayTarget)
                        .font(.system(size: 12.5, weight: .semibold))
                        .lineLimit(1)
                    Text(session.documentName)
                        .font(.system(size: 10, design: .monospaced))
                        .foregroundColor(.secondary)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1)
                        .background(Capsule().fill(Color.secondary.opacity(0.14)))
                }
                HStack(spacing: 6) {
                    Text(session.sessionId)
                    Text("·")
                    Text("\(session.profile)/\(session.region)")
                    if !session.shortOwner.isEmpty {
                        Text("·")
                        Text(session.shortOwner)
                    }
                }
                .font(.system(size: 10.5, design: .monospaced))
                .foregroundColor(.secondary)
                .lineLimit(1)
                .truncationMode(.middle)
            }
            Spacer()
            Button("Terminate", role: .destructive) {
                onConfirmTerminateSession(session)
            }
            .buttonStyle(.bordered)
            .controlSize(.small)
            .disabled(backend.isRunningOperation)
        }
        .padding(9)
        .background(RoundedRectangle(cornerRadius: 7).fill(Color(nsColor: .controlBackgroundColor).opacity(0.55)))
        .overlay(RoundedRectangle(cornerRadius: 7).stroke(Color(nsColor: .separatorColor).opacity(0.5), lineWidth: 0.75))
    }

    // MARK: - Form Actions

    private func startTunnelFromForm() {
        vm.formError = nil
        guard let inst = resolvedSelectedInstance else {
            vm.formError = "Choose a target EC2 instance first."
            return
        }
        guard let lp = Int(vm.localPortText.trimmingCharacters(in: .whitespacesAndNewlines)),
              let rp = Int(vm.remotePortText.trimmingCharacters(in: .whitespacesAndNewlines)),
              (1...65535).contains(lp), (1...65535).contains(rp) else {
            vm.formError = "Local and remote ports must be integers between 1 and 65535."
            return
        }
        let host = vm.remoteHostText.trimmingCharacters(in: .whitespacesAndNewlines)
        let res = tunnelManager.startTunnel(
            instance: inst,
            localPort: lp,
            remotePort: rp,
            remoteHost: host.isEmpty ? nil : host,
            presetName: nil
        )
        if case .failure(let err) = res {
            vm.formError = err.localizedDescription
        }
    }

    private func savePresetFromForm() {
        vm.formError = nil
        let name = vm.newPresetName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty else {
            vm.formError = "Enter a preset name."
            return
        }
        guard let lp = Int(vm.localPortText.trimmingCharacters(in: .whitespacesAndNewlines)),
              let rp = Int(vm.remotePortText.trimmingCharacters(in: .whitespacesAndNewlines)),
              (1...65535).contains(lp), (1...65535).contains(rp) else {
            vm.formError = "Local and remote ports must be integers between 1 and 65535."
            return
        }
        let host = vm.remoteHostText.trimmingCharacters(in: .whitespacesAndNewlines)
        let remoteSpec = host.isEmpty ? "\(rp)" : "\(host):\(rp)"
        backend.addPreset(name: name, localPort: lp, remoteSpec: remoteSpec) { ok in
            if ok { vm.newPresetName = "" }
        }
    }
}

public class SessionsAndTunnelsWindowController: NSWindowController {
    public static let shared = SessionsAndTunnelsWindowController()
    private let viewModel = SessionsAndTunnelsViewModel()

    private init() {
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 760, height: 560),
            styleMask: [.titled, .closable, .resizable, .miniaturizable],
            backing: .buffered,
            defer: false
        )
        window.title = "Ssmbox — Sessions & Tunnels"
        window.center()
        super.init(window: window)

        let hosting = NSHostingController(rootView: SessionsAndTunnelsView(
            vm: viewModel,
            onConfirmTerminateSession: { [weak self] session in
                self?.confirmTerminate(session)
            }
        ))
        window.contentViewController = hosting
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    public func showWindow(preselectedInstance: InstanceRecord? = nil) {
        if let inst = preselectedInstance {
            viewModel.preselect(inst)
        }
        showWindow(nil)
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    private func confirmTerminate(_ session: ActiveSessionRecord) {
        guard let window = self.window else { return }
        let alert = NSAlert()
        alert.messageText = "Terminate AWS SSM Session?"
        alert.informativeText = "Terminate session \(session.sessionId) on \(session.displayTarget) (\(session.profile)/\(session.region))?"
        alert.addButton(withTitle: "Terminate")
        alert.addButton(withTitle: "Cancel")
        alert.alertStyle = .warning
        alert.beginSheetModal(for: window) { response in
            if response == .alertFirstButtonReturn {
                SsmboxBackend.shared.terminateSession(session)
            }
        }
    }
}
