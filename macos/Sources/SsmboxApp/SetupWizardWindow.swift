import Foundation
import AppKit
import SwiftUI
import Combine

public final class SetupWizardViewModel: ObservableObject {
    @Published public var selectedProfiles: Set<String> = []
    @Published public var regionsText: String = "us-east-1"
    @Published public var defaultProfile: String = ""
    @Published public var errorMessage: String? = nil
    @Published public var isSaving: Bool = false

    public init() {}

    public func loadFromSnapshot(_ snap: AppStateSnapshot) {
        if !snap.profiles.isEmpty {
            selectedProfiles = Set(snap.profiles)
        } else if !snap.availableAwsProfiles.isEmpty {
            selectedProfiles = Set(snap.availableAwsProfiles.prefix(6))
        }
        if !snap.regions.isEmpty {
            regionsText = snap.regions.joined(separator: ", ")
        } else if !snap.defaultRegion.isEmpty {
            regionsText = snap.defaultRegion
        }
        defaultProfile = !snap.defaultProfile.isEmpty ? snap.defaultProfile : (selectedProfiles.sorted().first ?? "")
    }
}

public struct SetupWizardView: View {
    public static let commonRegions = [
        "us-east-1", "us-west-2", "eu-west-1", "eu-central-1", "eu-south-1", "ap-southeast-1"
    ]

    @ObservedObject private var backend = SsmboxBackend.shared
    @ObservedObject public var vm: SetupWizardViewModel
    public let onDismiss: () -> Void

    public init(vm: SetupWizardViewModel, onDismiss: @escaping () -> Void) {
        self.vm = vm
        self.onDismiss = onDismiss
    }

    private var availableProfiles: [String] {
        var list = backend.snapshot.availableAwsProfiles
        for p in backend.snapshot.profiles where !list.contains(p) {
            list.append(p)
        }
        return list.sorted()
    }

    private var parsedRegions: [String] {
        vm.regionsText
            .split(separator: ",")
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 4) {
                Text("Ssmbox Quick Setup")
                    .font(.system(size: 15, weight: .semibold))
                Text("Pick which AWS profiles and regions to index in your local EC2 cache.")
                    .font(.system(size: 11.5))
                    .foregroundColor(.secondary)
            }
            .padding(16)

            Divider()

            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    profilesSection
                    regionsSection
                    if let err = vm.errorMessage {
                        Text(err)
                            .font(.system(size: 11.5))
                            .foregroundColor(.red)
                    }
                }
                .padding(16)
            }

            Divider()

            HStack {
                Text(ConfigManager.shared.displayConfigFilePath)
                    .font(.system(size: 10.5, design: .monospaced))
                    .foregroundColor(.secondary)
                Spacer()
                Button("Cancel") { onDismiss() }
                    .buttonStyle(.bordered)
                Button("Save & Build Cache") {
                    saveAndRefresh()
                }
                .buttonStyle(.borderedProminent)
                .disabled(vm.isSaving || parsedRegions.isEmpty)
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 10)
        }
        .frame(width: 540, height: 470)
    }

    private var profilesSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("AWS Profiles (\(vm.selectedProfiles.count) selected)")
                    .font(.system(size: 12.5, weight: .semibold))
                Spacer()
                if !availableProfiles.isEmpty {
                    Button("Select All") { vm.selectedProfiles = Set(availableProfiles) }
                        .buttonStyle(.link)
                        .font(.system(size: 11))
                    Button("Clear") { vm.selectedProfiles.removeAll() }
                        .buttonStyle(.link)
                        .font(.system(size: 11))
                }
            }

            if availableProfiles.isEmpty {
                Text("No profiles found in ~/.aws/config yet. You can still save regions now and configure AWS profiles later.")
                    .font(.system(size: 11.5))
                    .foregroundColor(.secondary)
                    .padding(10)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(RoundedRectangle(cornerRadius: 6).fill(Color(nsColor: .controlBackgroundColor)))
            } else {
                VStack(alignment: .leading, spacing: 4) {
                    ForEach(availableProfiles, id: \.self) { profile in
                        Toggle(profile, isOn: Binding(
                            get: { vm.selectedProfiles.contains(profile) },
                            set: { checked in
                                if checked {
                                    vm.selectedProfiles.insert(profile)
                                    if vm.defaultProfile.isEmpty { vm.defaultProfile = profile }
                                } else {
                                    vm.selectedProfiles.remove(profile)
                                }
                            }
                        ))
                        .toggleStyle(.checkbox)
                        .font(.system(size: 12, design: .monospaced))
                    }
                }
                .padding(10)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: 6).fill(Color(nsColor: .controlBackgroundColor).opacity(0.55)))
                .overlay(RoundedRectangle(cornerRadius: 6).stroke(Color(nsColor: .separatorColor).opacity(0.5), lineWidth: 0.75))
            }
        }
    }

    private var regionsSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("AWS Regions (comma-separated)")
                .font(.system(size: 12.5, weight: .semibold))
            TextField("eu-west-1, us-east-1", text: $vm.regionsText)
                .textFieldStyle(.roundedBorder)
                .font(.system(size: 12, design: .monospaced))

            HStack(spacing: 6) {
                ForEach(Self.commonRegions, id: \.self) { reg in
                    let active = parsedRegions.contains(reg)
                    Button(reg) {
                        var current = parsedRegions
                        if active {
                            current.removeAll { $0 == reg }
                        } else {
                            current.append(reg)
                        }
                        vm.regionsText = current.joined(separator: ", ")
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.mini)
                    .tint(active ? .accentColor : .secondary)
                }
            }
        }
    }

    private func saveAndRefresh() {
        vm.errorMessage = nil
        vm.isSaving = true
        let profiles = vm.selectedProfiles.sorted()
        let regions = parsedRegions
        let defProf = (!vm.defaultProfile.isEmpty && profiles.contains(vm.defaultProfile))
            ? vm.defaultProfile
            : profiles.first

        backend.runInit(
            profiles: profiles,
            regions: regions,
            defaultProfile: defProf,
            defaultRegion: regions.first
        ) { result in
            vm.isSaving = false
            switch result {
            case .success:
                onDismiss()
                backend.refreshCache()
            case .failure(let err):
                vm.errorMessage = err.localizedDescription
            }
        }
    }
}

public class SetupWizardWindowController: NSWindowController {
    public static let shared = SetupWizardWindowController()
    private let viewModel = SetupWizardViewModel()

    private init() {
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 540, height: 470),
            styleMask: [.titled, .closable],
            backing: .buffered,
            defer: false
        )
        window.title = "Ssmbox Quick Setup"
        window.center()
        super.init(window: window)

        let hosting = NSHostingController(rootView: SetupWizardView(
            vm: viewModel,
            onDismiss: { [weak self] in self?.close() }
        ))
        window.contentViewController = hosting
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    public func showWizard() {
        viewModel.errorMessage = nil
        viewModel.loadFromSnapshot(SsmboxBackend.shared.snapshot)
        showWindow(nil)
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }
}
