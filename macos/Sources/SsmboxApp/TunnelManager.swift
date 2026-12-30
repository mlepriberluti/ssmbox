import Foundation
import Combine

/// Owns background `ssmbox forward` local port-forwarding processes and guarantees clean shutdown.
public class TunnelManager: ObservableObject {
    public static let shared = TunnelManager()

    @Published public private(set) var tunnels: [ManagedTunnel] = []

    private let lock = NSLock()
    private var processes: [UUID: Process] = [:]
    private var userStopped: Set<UUID> = []

    private init() {}

    public var activeTunnels: [ManagedTunnel] {
        tunnels.filter { $0.status.isActive }
    }

    public var activeTunnelCount: Int {
        activeTunnels.count
    }

    /// Start a managed local port-forwarding tunnel via `ssmbox --non-interactive forward`.
    @discardableResult
    public func startTunnel(
        instance: InstanceRecord,
        localPort: Int,
        remotePort: Int,
        remoteHost: String? = nil,
        presetName: String? = nil
    ) -> Result<ManagedTunnel, Error> {
        guard (1...65535).contains(localPort), (1...65535).contains(remotePort) else {
            return .failure(NSError(
                domain: "SsmboxTunnel",
                code: 2,
                userInfo: [NSLocalizedDescriptionKey: "Port numbers must be between 1 and 65535."]
            ))
        }

        if let conflict = activeTunnels.first(where: { $0.localPort == localPort }) {
            return .failure(NSError(
                domain: "SsmboxTunnel",
                code: 3,
                userInfo: [NSLocalizedDescriptionKey: "Local port \(localPort) is already forwarded to \(conflict.instanceName)."]
            ))
        }

        guard let cli = ConfigManager.shared.resolveCLI() else {
            return .failure(TerminalLaunchError.cliNotFound)
        }

        let trimmedHost = remoteHost?.trimmingCharacters(in: .whitespacesAndNewlines)
        let remoteSpec = (trimmedHost != nil && !trimmedHost!.isEmpty)
            ? "\(trimmedHost!):\(remotePort)"
            : "\(remotePort)"

        var args = cli.prefixArgs + ["--non-interactive", "forward", instance.id]
        if !instance.profile.isEmpty { args += ["--profile", instance.profile] }
        if !instance.region.isEmpty { args += ["--region", instance.region] }
        args += ["--local", "\(localPort)", "--remote", remoteSpec]

        let tunnelId = UUID()
        var tunnel = ManagedTunnel(
            id: tunnelId,
            instanceId: instance.id,
            instanceName: instance.displayName,
            profile: instance.profile,
            region: instance.region,
            localPort: localPort,
            remotePort: remotePort,
            remoteHost: (trimmedHost?.isEmpty == false) ? trimmedHost : nil,
            presetName: presetName,
            startedAt: Date(),
            pid: nil,
            status: .starting
        )

        let process = Process()
        process.executableURL = URL(fileURLWithPath: cli.executablePath)
        process.arguments = args
        process.environment = ProcessRunner.augmentedEnvironment()
        if let cwd = cli.workingDirectory {
            process.currentDirectoryURL = URL(fileURLWithPath: cwd)
        }

        let outPipe = Pipe()
        let errPipe = Pipe()
        process.standardOutput = outPipe
        process.standardError = errPipe

        let stderrLock = NSLock()
        var lastErrorLine = ""

        outPipe.fileHandleForReading.readabilityHandler = { handle in
            let chunk = handle.availableData
            guard !chunk.isEmpty, let text = String(data: chunk, encoding: .utf8) else { return }
            ProcessRunner.shared.appendLog("[Tunnel:\(localPort)] \(text)", isError: false)
        }
        errPipe.fileHandleForReading.readabilityHandler = { handle in
            let chunk = handle.availableData
            guard !chunk.isEmpty, let text = String(data: chunk, encoding: .utf8) else { return }
            let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmed.isEmpty {
                let lastLine = trimmed.split(separator: "\n").last.map(String.init) ?? trimmed
                stderrLock.lock()
                lastErrorLine = LogRedactor.redact(lastLine)
                stderrLock.unlock()
            }
            ProcessRunner.shared.appendLog("[Tunnel:\(localPort)] \(text)", isError: true)
        }

        process.terminationHandler = { [weak self] proc in
            outPipe.fileHandleForReading.readabilityHandler = nil
            errPipe.fileHandleForReading.readabilityHandler = nil
            guard let self = self else { return }

            self.lock.lock()
            self.processes.removeValue(forKey: tunnelId)
            let wasStopped = self.userStopped.remove(tunnelId) != nil
            self.lock.unlock()

            stderrLock.lock()
            let errDetail = lastErrorLine
            stderrLock.unlock()

            let exitCode = proc.terminationStatus
            let finalStatus: TunnelStatus
            if wasStopped || exitCode == 0 {
                finalStatus = .stopped
            } else {
                let msg = errDetail.isEmpty ? "Exited with code \(exitCode)" : errDetail
                finalStatus = .failed(msg)
            }

            DispatchQueue.main.async {
                if let idx = self.tunnels.firstIndex(where: { $0.id == tunnelId }) {
                    self.tunnels[idx].status = finalStatus
                }
            }
        }

        ProcessRunner.shared.appendLog("[Tunnel:\(localPort)] Starting localhost:\(localPort) → \(remoteSpec) via \(instance.displayName) (\(instance.id))")

        do {
            try process.run()
        } catch {
            outPipe.fileHandleForReading.readabilityHandler = nil
            errPipe.fileHandleForReading.readabilityHandler = nil
            ProcessRunner.shared.appendLog("[Tunnel:\(localPort)] Failed to launch: \(error.localizedDescription)", isError: true)
            return .failure(error)
        }

        tunnel.pid = process.processIdentifier
        lock.lock()
        processes[tunnelId] = process
        lock.unlock()

        let created = tunnel
        let insert = { self.tunnels.insert(created, at: 0) }
        if Thread.isMainThread { insert() } else { DispatchQueue.main.async(execute: insert) }

        // Transition `.starting` -> `.running` once process survives initial bind/auth handshake.
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) { [weak self] in
            guard let self = self else { return }
            self.lock.lock()
            let stillAlive = self.processes[tunnelId]?.isRunning ?? false
            self.lock.unlock()
            if stillAlive, let idx = self.tunnels.firstIndex(where: { $0.id == tunnelId }),
               self.tunnels[idx].status == .starting {
                self.tunnels[idx].status = .running
            }
        }

        return .success(created)
    }

    public func stopTunnel(id: UUID) {
        lock.lock()
        let proc = processes[id]
        userStopped.insert(id)
        lock.unlock()

        if let pid = proc?.processIdentifier {
            ProcessRunner.shared.appendLog("[Tunnel] Stopping PID \(pid)")
            DispatchQueue.global(qos: .userInitiated).async {
                ProcessRunner.terminateTree(pid: pid)
            }
        }

        let update = {
            if let idx = self.tunnels.firstIndex(where: { $0.id == id }) {
                self.tunnels[idx].status = .stopped
            }
        }
        if Thread.isMainThread { update() } else { DispatchQueue.main.async(execute: update) }
    }

    public func clearInactiveTunnels() {
        let update = {
            self.tunnels.removeAll { !$0.status.isActive }
        }
        if Thread.isMainThread { update() } else { DispatchQueue.main.async(execute: update) }
    }

    /// Synchronously tear down all managed tunnels (called during app quit).
    public func stopAllTunnelsSynchronously() {
        lock.lock()
        let running = processes
        for id in running.keys {
            userStopped.insert(id)
        }
        processes.removeAll()
        lock.unlock()

        for (_, proc) in running {
            if proc.isRunning {
                ProcessRunner.terminateTree(pid: proc.processIdentifier)
            }
        }
    }

    /// Testing & screenshot helper.
    public func applySyntheticTunnelsForTesting(_ list: [ManagedTunnel]) {
        let apply = { self.tunnels = list }
        if Thread.isMainThread { apply() } else { DispatchQueue.main.async(execute: apply) }
    }
}
