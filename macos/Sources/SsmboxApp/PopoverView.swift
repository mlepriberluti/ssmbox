import Foundation
import AppKit
import SwiftUI
import Combine

public struct PopoverActions {
    public let onClose: () -> Void
    public let onOpenSessionsAndTunnels: (InstanceRecord?) -> Void
    public let onOpenParameterStore: () -> Void
    public let onOpenSetupWizard: () -> Void
    public let onOpenDoctor: () -> Void
    public let onOpenLogs: () -> Void
    public let onOpenPreferences: () -> Void
    public let onChooseCLI: () -> Void
    public let onQuit: () -> Void

    public init(
        onClose: @escaping () -> Void,
        onOpenSessionsAndTunnels: @escaping (InstanceRecord?) -> Void,
        onOpenParameterStore: @escaping () -> Void,
        onOpenSetupWizard: @escaping () -> Void,
        onOpenDoctor: @escaping () -> Void,
        onOpenLogs: @escaping () -> Void,
        onOpenPreferences: @escaping () -> Void,
        onChooseCLI: @escaping () -> Void,
        onQuit: @escaping () -> Void
    ) {
        self.onClose = onClose
        self.onOpenSessionsAndTunnels = onOpenSessionsAndTunnels
        self.onOpenParameterStore = onOpenParameterStore
        self.onOpenSetupWizard = onOpenSetupWizard
        self.onOpenDoctor = onOpenDoctor
        self.onOpenLogs = onOpenLogs
        self.onOpenPreferences = onOpenPreferences
        self.onChooseCLI = onChooseCLI
        self.onQuit = onQuit
    }
}

public final class PopoverViewModel: ObservableObject {
    @Published public var searchText: String = ""
    @Published public var selectedTab: PopoverTab = .all
    @Published public var selectedProfile: String = "__ALL__"
    @Published public var selectedPlatform: PlatformFilter = .all
    @Published public var gridSelectedIDs: [String] = []
    @Published public var singleHostPaneCount: Int = ConfigManager.shared.defaultGridPanes

    public init() {}

    public func toggleGridSelection(_ instanceId: String) {
        if let idx = gridSelectedIDs.firstIndex(of: instanceId) {
            gridSelectedIDs.remove(at: idx)
        } else if gridSelectedIDs.count < 12 {
            gridSelectedIDs.append(instanceId)
        }
    }

    public func clearGridSelection() {
        gridSelectedIDs.removeAll()
    }
}

public struct PopoverView: View {
    public static let popoverWidth: CGFloat = 480
    public static let browserHeight: CGFloat = 560
    public static let welcomeHeight: CGFloat = 230
    public static let maxVisibleRows: Int = 50

    @ObservedObject private var backend = SsmboxBackend.shared
    @ObservedObject private var tunnels = TunnelManager.shared
    @ObservedObject private var config = ConfigManager.shared
    @ObservedObject public var vm: PopoverViewModel

    public let actions: PopoverActions

    public init(vm: PopoverViewModel, actions: PopoverActions) {
        self.vm = vm
        self.actions = actions
    }

    private var sourceInstances: [InstanceRecord] {
        let snap = backend.snapshot
        switch vm.selectedTab {
        case .all, .grid:
            return snap.instances
        case .favorites:
            // Prefer freshest instance metadata from cache when present.
            let byId = Dictionary(uniqueKeysWithValues: snap.instances.map { ($0.id, $0) })
            return snap.favorites.map { entry in
                byId[entry.instance.id] ?? entry.resolvedInstance
            }
        case .recent:
            let byId = Dictionary(uniqueKeysWithValues: snap.instances.map { ($0.id, $0) })
            return snap.recent.map { entry in
                byId[entry.instance.id] ?? entry.resolvedInstance
            }
        }
    }

    private var filterResult: InstanceFilterResult {
        InstanceFilterEngine.filter(
            instances: sourceInstances,
            query: vm.searchText,
            profileFilter: vm.selectedProfile == "__ALL__" ? nil : vm.selectedProfile,
            platformFilter: vm.selectedPlatform,
            favoriteIDs: backend.snapshot.favoriteIDs,
            maxVisible: Self.maxVisibleRows
        )
    }

    private var selectedGridInstances: [InstanceRecord] {
        let byId = Dictionary(uniqueKeysWithValues: backend.snapshot.instances.map { ($0.id, $0) })
        return vm.gridSelectedIDs.compactMap { byId[$0] }
    }

    private var showWelcomeState: Bool {
        if !backend.isStateLoaded && config.needsCLIPath { return true }
        if backend.isStateLoaded && !backend.snapshot.cache.exists && backend.snapshot.instances.isEmpty {
            return true
        }
        return false
    }

    public var body: some View {
        VStack(spacing: 0) {
            headerSection
            Divider()

            if let msg = backend.bannerMessage {
                bannerStrip(msg, isError: backend.bannerIsError)
                Divider()
            }

            if !tunnels.activeTunnels.isEmpty {
                activeTunnelsStrip
                Divider()
            }

            if showWelcomeState {
                welcomeSection
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            } else {
                searchAndFilterBar
                Divider()

                if vm.selectedTab == .grid {
                    gridControlsBar
                    Divider()
                }

                instanceListSection
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }

            Divider()
            footerSection
        }
        .frame(
            width: Self.popoverWidth,
            height: showWelcomeState ? Self.welcomeHeight : Self.browserHeight
        )
        .clipped()
        .background(Color(nsColor: .windowBackgroundColor))
    }

    // MARK: - Header

    private var headerSection: some View {
        HStack(spacing: 8) {
            Image(systemName: "terminal.fill")
                .font(.system(size: 16, weight: .semibold))
                .foregroundColor(.accentColor)

            VStack(alignment: .leading, spacing: 1) {
                HStack(spacing: 6) {
                    Text("Ssmbox")
                        .font(.system(size: 13.5, weight: .semibold))
                    if !backend.snapshot.version.isEmpty {
                        Text("v\(backend.snapshot.version)")
                            .font(.system(size: 10, design: .monospaced))
                            .foregroundColor(.secondary)
                    }
                }
                cacheSubtitleView
            }

            Spacer()

            if tunnels.activeTunnelCount > 0 || !backend.activeSessions.isEmpty {
                Button {
                    actions.onClose()
                    actions.onOpenSessionsAndTunnels(nil)
                } label: {
                    HStack(spacing: 4) {
                        Circle().fill(Color.green).frame(width: 6, height: 6)
                        Text(activeActivityBadgeText)
                            .font(.system(size: 10.5, weight: .medium, design: .monospaced))
                    }
                    .padding(.horizontal, 6)
                    .padding(.vertical, 3)
                    .background(Capsule().fill(Color.green.opacity(0.15)))
                }
                .buttonStyle(.plain)
                .help("Open Sessions & Tunnels")
            }

            Button {
                backend.refreshCache()
            } label: {
                if backend.activeOperation == .refreshingCache {
                    ProgressView().controlSize(.small)
                } else {
                    Image(systemName: "arrow.clockwise")
                        .font(.system(size: 12.5, weight: .medium))
                }
            }
            .buttonStyle(.bordered)
            .controlSize(.small)
            .disabled(backend.isRunningOperation || config.needsCLIPath)
            .help("Refresh EC2 instance cache")
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 9)
    }

    @ViewBuilder
    private var cacheSubtitleView: some View {
        if config.needsCLIPath {
            Text("CLI not found — locate ssmbox binary")
                .font(.system(size: 10.5))
                .foregroundColor(.orange)
        } else if backend.activeOperation == .refreshingCache {
            Text("Refreshing instance cache across profiles…")
                .font(.system(size: 10.5))
                .foregroundColor(.accentColor)
        } else if let err = backend.lastStateError, !backend.isStateLoaded {
            Text(err)
                .font(.system(size: 10.5))
                .foregroundColor(.red)
                .lineLimit(1)
        } else if backend.isStateLoaded {
            let cache = backend.snapshot.cache
            HStack(spacing: 4) {
                Circle()
                    .fill(cache.exists ? (cache.valid ? Color.green : Color.orange) : Color.secondary)
                    .frame(width: 6, height: 6)
                Text(cache.exists
                     ? "\(cache.count) hosts · updated \(cache.age)"
                     : "No cache yet")
                    .font(.system(size: 10.5))
                    .foregroundColor(.secondary)
                    .lineLimit(1)
            }
        } else {
            Text("Loading cached fleet…")
                .font(.system(size: 10.5))
                .foregroundColor(.secondary)
        }
    }

    private var activeActivityBadgeText: String {
        let t = tunnels.activeTunnelCount
        let s = backend.activeSessions.count
        if t > 0 && s > 0 { return "\(t)T · \(s)S" }
        if t > 0 { return "\(t) tunnel\(t == 1 ? "" : "s")" }
        return "\(s) session\(s == 1 ? "" : "s")"
    }

    // MARK: - Banner & Active Tunnels Strip

    private func bannerStrip(_ message: String, isError: Bool) -> some View {
        HStack(spacing: 6) {
            Image(systemName: isError ? "exclamationmark.triangle.fill" : "checkmark.circle.fill")
                .font(.system(size: 11))
                .foregroundColor(isError ? .red : .green)
            Text(message)
                .font(.system(size: 11))
                .foregroundColor(isError ? .red : .primary)
                .lineLimit(2)
            Spacer()
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 6)
        .background((isError ? Color.red : Color.green).opacity(0.09))
    }

    private var activeTunnelsStrip: some View {
        VStack(alignment: .leading, spacing: 4) {
            ForEach(tunnels.activeTunnels.prefix(3)) { tunnel in
                HStack(spacing: 6) {
                    Circle()
                        .fill(tunnel.status == .running ? Color.green : Color.orange)
                        .frame(width: 6, height: 6)
                    Text(tunnel.localEndpoint)
                        .font(.system(size: 11, weight: .semibold, design: .monospaced))
                    Image(systemName: "arrow.right")
                        .font(.system(size: 9))
                        .foregroundColor(.secondary)
                    Text(tunnel.remoteEndpoint)
                        .font(.system(size: 10.5, design: .monospaced))
                        .foregroundColor(.secondary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                    Spacer()
                    Button {
                        copyToClipboard(tunnel.localEndpoint, label: tunnel.localEndpoint)
                    } label: {
                        Image(systemName: "doc.on.doc").font(.system(size: 10.5))
                    }
                    .buttonStyle(.plain)
                    .help("Copy \(tunnel.localEndpoint)")

                    Button {
                        tunnels.stopTunnel(id: tunnel.id)
                    } label: {
                        Image(systemName: "stop.circle.fill")
                            .font(.system(size: 12))
                            .foregroundColor(.red)
                    }
                    .buttonStyle(.plain)
                    .help("Stop tunnel")
                }
            }
            if tunnels.activeTunnels.count > 3 {
                Button("View all \(tunnels.activeTunnels.count) active tunnels…") {
                    actions.onClose()
                    actions.onOpenSessionsAndTunnels(nil)
                }
                .font(.system(size: 10.5))
                .buttonStyle(.link)
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 6)
        .background(Color.green.opacity(0.06))
    }

    // MARK: - Welcome / First-Run State

    private var welcomeSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            if config.needsCLIPath {
                HStack(alignment: .top, spacing: 8) {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .foregroundColor(.orange)
                        .font(.system(size: 16))
                    VStack(alignment: .leading, spacing: 4) {
                        Text("ssmbox CLI not found")
                            .font(.system(size: 13, weight: .semibold))
                        Text("Install the CLI with `uv tool install ssmbox` (or `pipx install ssmbox`), or locate an existing binary.")
                            .font(.system(size: 11.5))
                            .foregroundColor(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                HStack(spacing: 8) {
                    Button("Locate ssmbox CLI…") {
                        actions.onClose()
                        actions.onChooseCLI()
                    }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.small)

                    Button("Run Doctor") {
                        actions.onClose()
                        actions.onOpenDoctor()
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                }
            } else {
                VStack(alignment: .leading, spacing: 4) {
                    Text("Welcome to Ssmbox")
                        .font(.system(size: 13.5, weight: .semibold))
                    Text("Select AWS profiles and regions to index your EC2 fleet, or build the instance cache using your existing ~/.aws profiles.")
                        .font(.system(size: 11.5))
                        .foregroundColor(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                HStack(spacing: 8) {
                    Button("Quick Setup…") {
                        actions.onClose()
                        actions.onOpenSetupWizard()
                    }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.small)

                    Button("Build Cache Now") {
                        backend.refreshCache()
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .disabled(backend.isRunningOperation)
                }
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    // MARK: - Search & Filter Bar

    private var searchAndFilterBar: some View {
        VStack(spacing: 7) {
            HStack(spacing: 6) {
                Image(systemName: "magnifyingglass")
                    .font(.system(size: 11.5))
                    .foregroundColor(.secondary)
                TextField(
                    "Search \(backend.snapshot.cache.count) hosts (name, ID, IP, tag)…",
                    text: $vm.searchText
                )
                .textFieldStyle(.plain)
                .font(.system(size: 12))
                if !vm.searchText.isEmpty {
                    Button { vm.searchText = "" } label: {
                        Image(systemName: "xmark.circle.fill")
                            .font(.system(size: 11))
                            .foregroundColor(.secondary)
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 5)
            .background(RoundedRectangle(cornerRadius: 6).fill(Color(nsColor: .textBackgroundColor)))
            .overlay(RoundedRectangle(cornerRadius: 6).stroke(Color(nsColor: .separatorColor), lineWidth: 0.75))

            HStack(spacing: 6) {
                Picker("", selection: $vm.selectedTab) {
                    Text("All").tag(PopoverTab.all)
                    Text("★ Favs (\(backend.snapshot.favorites.count))").tag(PopoverTab.favorites)
                    Text("Recent").tag(PopoverTab.recent)
                    Text("Grid").tag(PopoverTab.grid)
                }
                .labelsHidden()
                .pickerStyle(.segmented)
                .controlSize(.small)

                Spacer(minLength: 4)

                Menu {
                    Button("All profiles") { vm.selectedProfile = "__ALL__" }
                    Divider()
                    ForEach(backend.snapshot.allKnownProfiles, id: \.self) { prof in
                        Button {
                            vm.selectedProfile = prof
                        } label: {
                            if vm.selectedProfile == prof {
                                Label(prof, systemImage: "checkmark")
                            } else {
                                Text(prof)
                            }
                        }
                    }
                } label: {
                    HStack(spacing: 3) {
                        Image(systemName: "person.crop.rectangle")
                            .font(.system(size: 10))
                        Text(vm.selectedProfile == "__ALL__" ? "Profile" : vm.selectedProfile)
                            .font(.system(size: 10.5))
                            .lineLimit(1)
                            .truncationMode(.tail)
                            .frame(maxWidth: 74, alignment: .leading)
                    }
                }
                .menuStyle(.borderedButton)
                .controlSize(.small)
                .fixedSize()

                Menu {
                    ForEach(PlatformFilter.allCases) { plat in
                        Button {
                            vm.selectedPlatform = plat
                        } label: {
                            if vm.selectedPlatform == plat {
                                Label(plat.rawValue, systemImage: "checkmark")
                            } else {
                                Text(plat.rawValue)
                            }
                        }
                    }
                } label: {
                    Text(vm.selectedPlatform == .all ? "OS" : vm.selectedPlatform.rawValue)
                        .font(.system(size: 10.5))
                }
                .menuStyle(.borderedButton)
                .controlSize(.small)
                .fixedSize()
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
    }

    // MARK: - Grid Mode Bar

    private var gridControlsBar: some View {
        HStack(spacing: 8) {
            let count = vm.gridSelectedIDs.count
            Text(count == 0 ? "Select 1+ hosts to tile" : "\(count) host\(count == 1 ? "" : "s") selected")
                .font(.system(size: 11, weight: .medium))
                .foregroundColor(count == 0 ? .secondary : .primary)

            if count == 1 {
                Picker("Panes", selection: $vm.singleHostPaneCount) {
                    Text("2×").tag(2)
                    Text("3×").tag(3)
                    Text("4×").tag(4)
                    Text("6×").tag(6)
                }
                .labelsHidden()
                .pickerStyle(.segmented)
                .controlSize(.small)
                .frame(width: 116)
            }

            Spacer()

            if count == 0, let prev = backend.snapshot.lastGrid, !prev.instances.isEmpty {
                Button("Last Grid") {
                    launchResult(TerminalLauncher.launchGrid(instances: prev.instances, paneCount: prev.terminals))
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
            }

            if count > 0 {
                Button("Clear") {
                    vm.clearGridSelection()
                }
                .buttonStyle(.bordered)
                .controlSize(.small)

                Button("Open Grid") {
                    let chosen = selectedGridInstances
                    let panes = chosen.count == 1 ? vm.singleHostPaneCount : nil
                    launchResult(TerminalLauncher.launchGrid(instances: chosen, paneCount: panes))
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.small)
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 6)
        .background(Color.accentColor.opacity(0.06))
    }

    // MARK: - Instance List

    private var instanceListSection: some View {
        let res = filterResult

        return Group {
            if !backend.isStateLoaded && backend.snapshot.instances.isEmpty {
                VStack(spacing: 8) {
                    Spacer()
                    ProgressView().controlSize(.small)
                    Text("Loading cached EC2 fleet…")
                        .font(.system(size: 12))
                        .foregroundColor(.secondary)
                    Spacer()
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if res.visible.isEmpty {
                VStack(spacing: 6) {
                    Spacer()
                    Image(systemName: vm.selectedTab == .favorites ? "star" : "magnifyingglass")
                        .font(.system(size: 18))
                        .foregroundColor(.secondary)
                    Text(emptyStateText)
                        .font(.system(size: 12))
                        .foregroundColor(.secondary)
                        .multilineTextAlignment(.center)
                    Spacer()
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .padding(.horizontal, 16)
            } else {
                ScrollView {
                    LazyVStack(spacing: 4) {
                        ForEach(res.visible) { inst in
                            serverRow(inst)
                        }
                        if res.truncated {
                            Text("Showing \(res.visible.count) of \(res.totalMatches) matching hosts — type to filter further")
                                .font(.system(size: 10.5))
                                .foregroundColor(.secondary)
                                .padding(.vertical, 6)
                                .frame(maxWidth: .infinity)
                        }
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 6)
                }
            }
        }
    }

    private var emptyStateText: String {
        if !vm.searchText.isEmpty {
            return "No instances match \"\(vm.searchText)\""
        }
        switch vm.selectedTab {
        case .favorites: return "No favorites yet — click ★ on any host to pin it."
        case .recent: return "No recent connections yet."
        case .all, .grid: return "No cached instances match the active filters."
        }
    }

    private func serverRow(_ inst: InstanceRecord) -> some View {
        let isFav = backend.snapshot.favoriteIDs.contains(inst.id)
        let isGridSelected = vm.gridSelectedIDs.contains(inst.id)

        return HStack(spacing: 8) {
            if vm.selectedTab == .grid {
                Button {
                    vm.toggleGridSelection(inst.id)
                } label: {
                    Image(systemName: isGridSelected ? "checkmark.square.fill" : "square")
                        .font(.system(size: 14))
                        .foregroundColor(isGridSelected ? .accentColor : .secondary)
                }
                .buttonStyle(.plain)
            } else {
                ZStack(alignment: .bottomTrailing) {
                    Image(systemName: inst.isWindows ? "desktopcomputer" : "terminal")
                        .font(.system(size: 13.5))
                        .foregroundColor(inst.isWindows ? .blue : .secondary)
                        .frame(width: 20, height: 20)
                    Circle()
                        .fill(inst.isRunning ? Color.green : Color.gray)
                        .frame(width: 6, height: 6)
                }
            }

            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 5) {
                    Text(inst.displayName)
                        .font(.system(size: 12, weight: .semibold))
                        .lineLimit(1)
                        .truncationMode(.middle)
                    if let badge = inst.environmentBadge {
                        envPill(badge)
                            .fixedSize()
                    }
                }
                Text("\(inst.id) · \(inst.ip)")
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundColor(.secondary)
                    .lineLimit(1)
                    .truncationMode(.tail)
                if !inst.profile.isEmpty || !inst.region.isEmpty {
                    let metaParts = [inst.profile, inst.region, inst.instanceType == "N/A" ? "" : inst.instanceType]
                        .filter { !$0.isEmpty }
                    Text(metaParts.joined(separator: " · "))
                        .font(.system(size: 9.5, design: .monospaced))
                        .foregroundColor(Color(nsColor: .tertiaryLabelColor))
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .help("\(inst.displayName)\nID: \(inst.id)\nIP: \(inst.ip)\nProfile: \(inst.profile)\nRegion: \(inst.region)\nType: \(inst.instanceType)")
            .contentShape(Rectangle())
            .onTapGesture {
                if vm.selectedTab == .grid {
                    vm.toggleGridSelection(inst.id)
                }
            }

            Button {
                backend.toggleFavorite(inst)
            } label: {
                Image(systemName: isFav ? "star.fill" : "star")
                    .font(.system(size: 11.5))
                    .foregroundColor(isFav ? .yellow : Color(nsColor: .tertiaryLabelColor))
            }
            .buttonStyle(.plain)
            .help(isFav ? "Remove from favorites" : "Pin to favorites")

            Button("Shell") {
                launchResult(TerminalLauncher.launchShell(instance: inst))
            }
            .buttonStyle(.bordered)
            .controlSize(.small)
            .help("Open SSM shell in terminal")

            Menu {
                Button("Open SSM Shell") {
                    launchResult(TerminalLauncher.launchShell(instance: inst))
                }
                if inst.isWindows {
                    Button("Quick RDP (Windows)") {
                        launchResult(TerminalLauncher.launchRDP(instance: inst))
                    }
                } else {
                    Button("Quick SFTP (Linux)") {
                        launchResult(TerminalLauncher.launchSFTP(instance: inst))
                    }
                }
                Menu("Open Tiled Grid") {
                    Button("2× panes") { launchResult(TerminalLauncher.launchGrid(instances: [inst], paneCount: 2)) }
                    Button("4× panes") { launchResult(TerminalLauncher.launchGrid(instances: [inst], paneCount: 4)) }
                    Button("6× panes") { launchResult(TerminalLauncher.launchGrid(instances: [inst], paneCount: 6)) }
                }

                Divider()

                Button("Port Forward…") {
                    actions.onClose()
                    actions.onOpenSessionsAndTunnels(inst)
                }
                if !backend.snapshot.presets.isEmpty {
                    Menu("Start Saved Preset") {
                        ForEach(backend.snapshot.presets) { preset in
                            Button("\(preset.name) (\(preset.summary))") {
                                startPresetTunnel(preset, on: inst)
                            }
                        }
                    }
                }

                Divider()

                Button("Copy Private IP (\(inst.ip))") {
                    copyToClipboard(inst.ip, label: inst.ip)
                }
                Button("Copy Instance ID (\(inst.id))") {
                    copyToClipboard(inst.id, label: inst.id)
                }
                Button("Copy AWS SSM Command") {
                    copyToClipboard(inst.ssmCommand, label: "SSM command")
                }

                Divider()

                Button(isFav ? "Remove from Favorites" : "Pin to Favorites") {
                    backend.toggleFavorite(inst)
                }
            } label: {
                Image(systemName: "ellipsis.circle")
                    .font(.system(size: 13))
                    .foregroundColor(.secondary)
            }
            .menuStyle(.borderlessButton)
            .menuIndicator(.hidden)
            .fixedSize()
            .help("More actions")
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 5)
        .background(
            RoundedRectangle(cornerRadius: 7)
                .fill(isGridSelected
                      ? Color.accentColor.opacity(0.12)
                      : Color(nsColor: .controlBackgroundColor).opacity(0.55))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 7)
                .stroke(
                    isGridSelected ? Color.accentColor.opacity(0.55) : Color(nsColor: .separatorColor).opacity(0.45),
                    lineWidth: 0.75
                )
        )
    }

    private func envPill(_ badge: String) -> some View {
        let color: Color = {
            switch badge {
            case "PROD": return .red
            case "STG": return .orange
            case "UAT", "QA": return .purple
            case "DEV": return .green
            default: return .blue
            }
        }()
        return Text(badge)
            .font(.system(size: 8.5, weight: .bold))
            .foregroundColor(color)
            .padding(.horizontal, 4.5)
            .padding(.vertical, 1)
            .background(Capsule().fill(color.opacity(0.14)))
    }

    // MARK: - Footer

    private var footerSection: some View {
        HStack(spacing: 4) {
            footerButton("Tunnels", systemImage: "network") {
                actions.onClose()
                actions.onOpenSessionsAndTunnels(nil)
            }
            footerButton("Params", systemImage: "key.horizontal") {
                actions.onClose()
                actions.onOpenParameterStore()
            }
            footerButton("Doctor", systemImage: "stethoscope") {
                actions.onClose()
                actions.onOpenDoctor()
            }
            footerButton("Logs", systemImage: "doc.text") {
                actions.onClose()
                actions.onOpenLogs()
            }

            Spacer()

            footerButton("", systemImage: "gearshape") {
                actions.onClose()
                actions.onOpenPreferences()
            }
            .help("Settings")

            footerButton("", systemImage: "power") {
                actions.onQuit()
            }
            .help("Quit Ssmbox")
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 7)
    }

    private func footerButton(_ title: String, systemImage: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 3) {
                Image(systemName: systemImage)
                    .font(.system(size: 11))
                if !title.isEmpty {
                    Text(title)
                        .font(.system(size: 11))
                }
            }
            .padding(.horizontal, 5)
            .padding(.vertical, 3)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .foregroundColor(.secondary)
    }

    // MARK: - Helpers

    private func launchResult(_ result: Result<Void, Error>) {
        switch result {
        case .success:
            actions.onClose()
            // Refresh state shortly after launch so Recent list stays current even after STS/SSO checks.
            DispatchQueue.main.asyncAfter(deadline: .now() + 2.0) {
                backend.refreshState()
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 6.0) {
                backend.refreshState()
            }
        case .failure(let err):
            backend.showBanner(err.localizedDescription, isError: true)
        }
    }

    private func startPresetTunnel(_ preset: PortPreset, on inst: InstanceRecord) {
        let res = tunnels.startTunnel(
            instance: inst,
            localPort: preset.localPort,
            remotePort: preset.remotePort,
            remoteHost: preset.remoteHost,
            presetName: preset.name
        )
        switch res {
        case .success:
            backend.showBanner("Started \(preset.name) on localhost:\(preset.localPort)")
        case .failure(let err):
            backend.showBanner(err.localizedDescription, isError: true)
        }
    }

    private func copyToClipboard(_ value: String, label: String) {
        let pb = NSPasteboard.general
        pb.clearContents()
        pb.setString(value, forType: .string)
        backend.showBanner("Copied \(label)", isError: false, duration: 2.0)
    }
}
