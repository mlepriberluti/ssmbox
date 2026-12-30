import Foundation
import AppKit
import SwiftUI
import Combine

public final class ParameterStoreViewModel: ObservableObject {
    @Published public var selectedProfile: String = ""
    @Published public var selectedRegion: String = ""
    @Published public var pathPrefix: String = "/"
    @Published public var recursive: Bool = true
    @Published public var filterText: String = ""
    @Published public var parameters: [ParameterRecord] = []
    @Published public var selectedParamName: String? = nil
    @Published public var revealedParamNames: Set<String> = []
    @Published public var isLoading: Bool = false
    @Published public var errorMessage: String? = nil
    @Published public var copiedParamName: String? = nil

    public init() {}

    public func syncDefaultsIfEmpty(from snapshot: AppStateSnapshot) {
        if selectedProfile.isEmpty {
            selectedProfile = !snapshot.defaultProfile.isEmpty
                ? snapshot.defaultProfile
                : (snapshot.allKnownProfiles.first ?? snapshot.availableAwsProfiles.first ?? "")
        }
        if selectedRegion.isEmpty {
            selectedRegion = !snapshot.defaultRegion.isEmpty
                ? snapshot.defaultRegion
                : (snapshot.regions.first ?? "us-east-1")
        }
    }
}

public struct ParameterStoreView: View {
    @ObservedObject private var backend = SsmboxBackend.shared
    @ObservedObject public var vm: ParameterStoreViewModel

    public init(vm: ParameterStoreViewModel) {
        self.vm = vm
    }

    private var availableProfiles: [String] {
        var list = backend.snapshot.allKnownProfiles
        for p in backend.snapshot.availableAwsProfiles where !list.contains(p) {
            list.append(p)
        }
        if !vm.selectedProfile.isEmpty && !list.contains(vm.selectedProfile) {
            list.insert(vm.selectedProfile, at: 0)
        }
        return list
    }

    private var availableRegions: [String] {
        var list = backend.snapshot.regions
        if !vm.selectedRegion.isEmpty && !list.contains(vm.selectedRegion) {
            list.insert(vm.selectedRegion, at: 0)
        }
        if list.isEmpty { list = ["us-east-1", "us-west-2", "eu-west-1", "eu-central-1"] }
        return list
    }

    private var filteredParameters: [ParameterRecord] {
        let q = vm.filterText.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if q.isEmpty { return vm.parameters }
        return vm.parameters.filter { $0.name.lowercased().contains(q) || $0.type.lowercased().contains(q) }
    }

    private var selectedParameter: ParameterRecord? {
        guard let name = vm.selectedParamName else { return filteredParameters.first }
        return filteredParameters.first(where: { $0.name == name }) ?? filteredParameters.first
    }

    public var body: some View {
        VStack(spacing: 0) {
            queryToolbar
            Divider()

            if let err = vm.errorMessage {
                HStack(spacing: 6) {
                    Image(systemName: "exclamationmark.triangle.fill").foregroundColor(.red)
                    Text(err).font(.system(size: 11.5)).foregroundColor(.red).lineLimit(2)
                    Spacer()
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 7)
                .background(Color.red.opacity(0.08))
                Divider()
            }

            HSplitView {
                parameterListPane
                    .frame(minWidth: 280, idealWidth: 340)
                parameterDetailPane
                    .frame(minWidth: 300, maxWidth: .infinity)
            }
        }
        .frame(minWidth: 680, minHeight: 460)
        .onAppear {
            vm.syncDefaultsIfEmpty(from: backend.snapshot)
        }
    }

    private var queryToolbar: some View {
        VStack(spacing: 8) {
            HStack(spacing: 8) {
                Picker("Profile", selection: $vm.selectedProfile) {
                    ForEach(availableProfiles, id: \.self) { p in
                        Text(p).tag(p)
                    }
                }
                .controlSize(.small)
                .frame(maxWidth: 200)

                Picker("Region", selection: $vm.selectedRegion) {
                    ForEach(availableRegions, id: \.self) { r in
                        Text(r).tag(r)
                    }
                }
                .controlSize(.small)
                .frame(maxWidth: 160)

                TextField("Path prefix (e.g. /app/prod)", text: $vm.pathPrefix)
                    .textFieldStyle(.roundedBorder)
                    .controlSize(.small)
                    .onSubmit { fetchParameters() }

                Toggle("Recursive", isOn: $vm.recursive)
                    .toggleStyle(.checkbox)
                    .controlSize(.small)

                Button {
                    fetchParameters()
                } label: {
                    if vm.isLoading {
                        ProgressView().controlSize(.small)
                    } else {
                        Label("Fetch", systemImage: "magnifyingglass")
                    }
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.small)
                .disabled(vm.isLoading || vm.selectedProfile.isEmpty || vm.pathPrefix.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }

            HStack(spacing: 8) {
                Image(systemName: "line.3.horizontal.decrease.circle")
                    .font(.system(size: 11.5))
                    .foregroundColor(.secondary)
                TextField("Filter fetched parameters…", text: $vm.filterText)
                    .textFieldStyle(.plain)
                    .font(.system(size: 11.5))
                Spacer()
                Text("\(filteredParameters.count) parameter\(filteredParameters.count == 1 ? "" : "s")")
                    .font(.system(size: 10.5))
                    .foregroundColor(.secondary)
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 4)
            .background(RoundedRectangle(cornerRadius: 6).fill(Color(nsColor: .textBackgroundColor)))
            .overlay(RoundedRectangle(cornerRadius: 6).stroke(Color(nsColor: .separatorColor), lineWidth: 0.75))
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .background(Color(nsColor: .windowBackgroundColor))
    }

    private var parameterListPane: some View {
        Group {
            if filteredParameters.isEmpty {
                VStack(spacing: 8) {
                    Spacer()
                    Image(systemName: "key.horizontal")
                        .font(.system(size: 22))
                        .foregroundColor(.secondary)
                    Text(vm.parameters.isEmpty
                         ? "Enter a path prefix (e.g. /app) and click Fetch."
                         : "No parameters match your filter.")
                        .font(.system(size: 12))
                        .foregroundColor(.secondary)
                        .multilineTextAlignment(.center)
                        .padding(.horizontal, 16)
                    Spacer()
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollView {
                    LazyVStack(spacing: 4) {
                        ForEach(filteredParameters) { param in
                            let isSelected = (selectedParameter?.name == param.name)
                            HStack(spacing: 6) {
                                Image(systemName: param.isSecret ? "lock.fill" : "doc.plaintext")
                                    .font(.system(size: 11))
                                    .foregroundColor(param.isSecret ? .orange : .accentColor)
                                VStack(alignment: .leading, spacing: 1) {
                                    Text(param.name)
                                        .font(.system(size: 11.5, weight: isSelected ? .semibold : .regular, design: .monospaced))
                                        .lineLimit(1)
                                        .truncationMode(.head)
                                    Text("\(param.type) · v\(param.version)")
                                        .font(.system(size: 10))
                                        .foregroundColor(.secondary)
                                }
                                Spacer()
                            }
                            .padding(.horizontal, 8)
                            .padding(.vertical, 6)
                            .background(
                                RoundedRectangle(cornerRadius: 6)
                                    .fill(isSelected ? Color.accentColor.opacity(0.16) : Color.clear)
                            )
                            .contentShape(Rectangle())
                            .onTapGesture {
                                vm.selectedParamName = param.name
                            }
                        }
                    }
                    .padding(8)
                }
            }
        }
    }

    private var parameterDetailPane: some View {
        Group {
            if let param = selectedParameter {
                let isRevealed = !param.isSecret || vm.revealedParamNames.contains(param.name)
                VStack(alignment: .leading, spacing: 12) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(param.name)
                            .font(.system(size: 13, weight: .semibold, design: .monospaced))
                            .textSelection(.enabled)
                        HStack(spacing: 8) {
                            Text(param.type)
                                .font(.system(size: 10, weight: .bold))
                                .foregroundColor(param.isSecret ? .orange : .accentColor)
                                .padding(.horizontal, 6)
                                .padding(.vertical, 2)
                                .background(Capsule().fill((param.isSecret ? Color.orange : Color.accentColor).opacity(0.14)))
                            Text("Version \(param.version)")
                                .font(.system(size: 11))
                                .foregroundColor(.secondary)
                            if let mod = param.lastModifiedDate, !mod.isEmpty {
                                Text("· \(mod)")
                                    .font(.system(size: 11))
                                    .foregroundColor(.secondary)
                            }
                        }
                    }

                    Divider()

                    HStack {
                        Text("Value")
                            .font(.system(size: 11.5, weight: .semibold))
                        Spacer()
                        if param.isSecret {
                            Button(isRevealed ? "Hide" : "Reveal") {
                                if isRevealed {
                                    vm.revealedParamNames.remove(param.name)
                                } else {
                                    vm.revealedParamNames.insert(param.name)
                                }
                            }
                            .buttonStyle(.bordered)
                            .controlSize(.small)
                        }
                        Button {
                            let pb = NSPasteboard.general
                            pb.clearContents()
                            pb.setString(param.value, forType: .string)
                            vm.copiedParamName = param.name
                            DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) {
                                if vm.copiedParamName == param.name { vm.copiedParamName = nil }
                            }
                        } label: {
                            Label(vm.copiedParamName == param.name ? "Copied" : "Copy Value", systemImage: vm.copiedParamName == param.name ? "checkmark" : "doc.on.doc")
                        }
                        .buttonStyle(.borderedProminent)
                        .controlSize(.small)
                    }

                    ScrollView {
                        Text(isRevealed ? param.value : String(repeating: "•", count: min(max(param.value.count, 12), 32)))
                            .font(.system(size: 12, design: .monospaced))
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .textSelection(.enabled)
                            .padding(10)
                    }
                    .background(RoundedRectangle(cornerRadius: 7).fill(Color(nsColor: .textBackgroundColor)))
                    .overlay(RoundedRectangle(cornerRadius: 7).stroke(Color(nsColor: .separatorColor), lineWidth: 0.75))

                    if param.isSecret {
                        Text("SecureString values stay masked until revealed and are never written to Ssmbox diagnostic logs.")
                            .font(.system(size: 10.5))
                            .foregroundColor(.secondary)
                    }

                    Spacer()
                }
                .padding(14)
            } else {
                VStack {
                    Spacer()
                    Text("Select a parameter to inspect or copy its value.")
                        .font(.system(size: 12))
                        .foregroundColor(.secondary)
                    Spacer()
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
    }

    private func fetchParameters() {
        let prefix = vm.pathPrefix.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !prefix.isEmpty, !vm.selectedProfile.isEmpty else { return }
        vm.isLoading = true
        vm.errorMessage = nil
        vm.revealedParamNames.removeAll()

        backend.listParameters(
            profile: vm.selectedProfile,
            region: vm.selectedRegion,
            path: prefix,
            recursive: vm.recursive
        ) { result in
            vm.isLoading = false
            switch result {
            case .success(let list):
                vm.parameters = list
                vm.selectedParamName = list.first?.name
            case .failure(let err):
                vm.errorMessage = err.localizedDescription
            }
        }
    }
}

public class ParameterStoreWindowController: NSWindowController {
    public static let shared = ParameterStoreWindowController()
    private let viewModel = ParameterStoreViewModel()

    private init() {
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 760, height: 500),
            styleMask: [.titled, .closable, .resizable, .miniaturizable],
            backing: .buffered,
            defer: false
        )
        window.title = "Ssmbox — Parameter Store"
        window.center()
        super.init(window: window)

        let hosting = NSHostingController(rootView: ParameterStoreView(vm: viewModel))
        window.contentViewController = hosting
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    public func showWindow() {
        viewModel.syncDefaultsIfEmpty(from: SsmboxBackend.shared.snapshot)
        showWindow(nil)
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }
}
