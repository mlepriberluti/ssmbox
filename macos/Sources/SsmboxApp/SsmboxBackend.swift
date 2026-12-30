import Foundation
import AppKit
import Combine
import Network

/// Central reactive state & CLI coordinator for Ssmbox.app.
public class SsmboxBackend: ObservableObject {
    public static let shared = SsmboxBackend()

    @Published public private(set) var snapshot: AppStateSnapshot = .empty
    @Published public private(set) var isStateLoaded: Bool = false
    @Published public private(set) var lastStateError: String? = nil

    @Published public private(set) var activeSessions: [ActiveSessionRecord] = []
    @Published public private(set) var sessionsLoadedAt: Date? = nil
    @Published public private(set) var sessionsError: String? = nil

    @Published public private(set) var lastDoctorReport: DoctorReport? = nil
    @Published public private(set) var lastDoctorError: String? = nil
    @Published public private(set) var lastDoctorRunAt: Date? = nil

    @Published public private(set) var activeOperation: ActiveOperation = .idle
    @Published public private(set) var bannerMessage: String? = nil
    @Published public private(set) var bannerIsError: Bool = false

    private var sessionTimer: Timer?
    private var pathMonitor: NWPathMonitor?
    private var lastNetworkSatisfied: Bool = true
    private var wakeObserver: NSObjectProtocol?
    private var bannerClearWorkItem: DispatchWorkItem?
    private var cancellables: Set<AnyCancellable> = []

    private init() {}

    public var isRunningOperation: Bool {
        activeOperation.isBusy
    }

    public var menuBarVisualState: MenuBarVisualState {
        if ConfigManager.shared.needsCLIPath {
            return .warning
        }
        if activeOperation == .refreshingCache {
            return .refreshing
        }
        if lastStateError != nil && !isStateLoaded {
            return .error
        }
        if TunnelManager.shared.activeTunnelCount > 0 || !activeSessions.isEmpty {
            return .activeWork
        }
        if isStateLoaded && snapshot.cache.exists && !snapshot.cache.valid {
            return .warning
        }
        return .normal
    }

    // MARK: - Lifecycle

    public func startLifecycleObservers() {
        wakeObserver = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didWakeNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            ProcessRunner.shared.appendLog("[Lifecycle] System woke from sleep; reloading state.")
            self?.refreshState()
        }

        let monitor = NWPathMonitor()
        monitor.pathUpdateHandler = { [weak self] path in
            guard let self = self else { return }
            let satisfied = (path.status == .satisfied)
            if satisfied && !self.lastNetworkSatisfied {
                DispatchQueue.main.async {
                    ProcessRunner.shared.appendLog("[Lifecycle] Network restored; reloading state.")
                    self.refreshState()
                }
            }
            self.lastNetworkSatisfied = satisfied
        }
        monitor.start(queue: DispatchQueue(label: "io.github.mlepriberluti.ssmbox.network"))
        self.pathMonitor = monitor

        ConfigManager.shared.$sessionPollMinutes
            .receive(on: DispatchQueue.main)
            .sink { [weak self] minutes in
                self?.rescheduleSessionTimer(minutes: minutes)
            }
            .store(in: &cancellables)
    }

    public func stopLifecycleObservers() {
        if let obs = wakeObserver {
            NSWorkspace.shared.notificationCenter.removeObserver(obs)
            wakeObserver = nil
        }
        pathMonitor?.cancel()
        pathMonitor = nil
        sessionTimer?.invalidate()
        sessionTimer = nil
    }

    private func rescheduleSessionTimer(minutes: Int) {
        sessionTimer?.invalidate()
        sessionTimer = nil
        guard minutes > 0 else { return }
        sessionTimer = Timer.scheduledTimer(withTimeInterval: TimeInterval(minutes * 60), repeats: true) { [weak self] _ in
            guard let self = self, !self.isRunningOperation else { return }
            self.refreshSessions(silent: true)
        }
    }

    public func showBanner(_ message: String, isError: Bool = false, duration: TimeInterval = 4.5) {
        let apply: () -> Void = { [weak self] in
            guard let self = self else { return }
            self.bannerClearWorkItem?.cancel()
            self.bannerMessage = message
            self.bannerIsError = isError
            let item = DispatchWorkItem { [weak self] in
                self?.bannerMessage = nil
            }
            self.bannerClearWorkItem = item
            DispatchQueue.main.asyncAfter(deadline: .now() + duration, execute: item)
        }
        if Thread.isMainThread { apply() } else { DispatchQueue.main.async(execute: apply) }
    }

    // MARK: - State & Cache

    public func refreshState(completion: ((Bool) -> Void)? = nil) {
        if activeOperation == .idle {
            activeOperation = .refreshingState
        }

        ProcessRunner.shared.runCLI(
            args: ["state", "--include-instances", "-o", "json"],
            nonInteractive: true,
            timeout: 20,
            logCommand: false
        ) { [weak self] result in
            guard let self = self else { return }
            if self.activeOperation == .refreshingState {
                self.activeOperation = .idle
            }

            switch result {
            case .failure(let err):
                self.lastStateError = err.localizedDescription
                completion?(false)
            case .success(let output):
                guard output.exitCode == 0 else {
                    let detail = output.stderrString.trimmingCharacters(in: .whitespacesAndNewlines)
                    self.lastStateError = detail.isEmpty ? "ssmbox state exited with code \(output.exitCode)" : detail
                    completion?(false)
                    return
                }
                do {
                    let decoded = try JSONDecoder().decode(AppStateSnapshot.self, from: output.stdout)
                    self.snapshot = decoded
                    self.isStateLoaded = true
                    self.lastStateError = nil
                    completion?(true)
                } catch {
                    self.lastStateError = "Failed to decode ssmbox state JSON: \(error.localizedDescription)"
                    ProcessRunner.shared.appendLog("[State] Decode error: \(error.localizedDescription)", isError: true)
                    completion?(false)
                }
            }
        }
    }

    public func refreshCache(completion: ((Bool) -> Void)? = nil) {
        guard !isRunningOperation else { return }
        activeOperation = .refreshingCache
        ProcessRunner.shared.runCLI(
            args: ["cache", "refresh"],
            nonInteractive: true,
            timeout: 240,
            logCommand: true,
            logOutput: true
        ) { [weak self] result in
            guard let self = self else { return }
            self.activeOperation = .idle
            switch result {
            case .failure(let err):
                self.showBanner("Cache refresh failed: \(err.localizedDescription)", isError: true)
                completion?(false)
            case .success(let out):
                if out.exitCode == 0 {
                    self.refreshState { ok in
                        self.showBanner(ok ? "Instance cache refreshed (\(self.snapshot.cache.count) hosts)" : "Cache refreshed")
                        completion?(ok)
                    }
                } else {
                    self.showBanner("Cache refresh exited \(out.exitCode) — check Logs (SSO may need renewal)", isError: true)
                    self.refreshState()
                    completion?(false)
                }
            }
        }
    }

    // MARK: - Favorites & Presets

    public func toggleFavorite(_ instance: InstanceRecord) {
        let isFav = snapshot.favoriteIDs.contains(instance.id)
        var args: [String]
        if isFav {
            args = ["favorite", "remove", instance.id, "-o", "json"]
        } else {
            args = ["favorite", "add", instance.id, "-o", "json"]
            if !instance.profile.isEmpty { args += ["--profile", instance.profile] }
            if !instance.region.isEmpty { args += ["--region", instance.region] }
        }
        activeOperation = .mutatingState
        ProcessRunner.shared.runCLI(args: args, nonInteractive: true, timeout: 15, logCommand: true) { [weak self] result in
            guard let self = self else { return }
            self.activeOperation = .idle
            switch result {
            case .failure(let err):
                self.showBanner(err.localizedDescription, isError: true)
            case .success(let out):
                if out.exitCode == 0 {
                    self.refreshState()
                } else {
                    self.showBanner("Could not update favorites (exit \(out.exitCode))", isError: true)
                }
            }
        }
    }

    public func addPreset(name: String, localPort: Int, remoteSpec: String, completion: ((Bool) -> Void)? = nil) {
        let args = ["preset", "add", name, "--local", "\(localPort)", "--remote", remoteSpec, "-o", "json"]
        activeOperation = .mutatingState
        ProcessRunner.shared.runCLI(args: args, nonInteractive: true, timeout: 15, logCommand: true) { [weak self] result in
            guard let self = self else { return }
            self.activeOperation = .idle
            switch result {
            case .failure(let err):
                self.showBanner(err.localizedDescription, isError: true)
                completion?(false)
            case .success(let out):
                if out.exitCode == 0 {
                    self.refreshState { _ in completion?(true) }
                } else {
                    let detail = out.stderrString.trimmingCharacters(in: .whitespacesAndNewlines)
                    self.showBanner(detail.isEmpty ? "Failed to save preset" : detail, isError: true)
                    completion?(false)
                }
            }
        }
    }

    public func removePreset(name: String, completion: ((Bool) -> Void)? = nil) {
        let args = ["preset", "remove", name, "-o", "json"]
        activeOperation = .mutatingState
        ProcessRunner.shared.runCLI(args: args, nonInteractive: true, timeout: 15, logCommand: true) { [weak self] result in
            guard let self = self else { return }
            self.activeOperation = .idle
            switch result {
            case .failure(let err):
                self.showBanner(err.localizedDescription, isError: true)
                completion?(false)
            case .success(let out):
                if out.exitCode == 0 {
                    self.refreshState { _ in completion?(true) }
                } else {
                    self.showBanner("Failed to remove preset", isError: true)
                    completion?(false)
                }
            }
        }
    }

    // MARK: - Active AWS SSM Sessions

    public func refreshSessions(profile: String? = nil, region: String? = nil, silent: Bool = false) {
        if !silent {
            activeOperation = .refreshingSessions
        }
        var args = ["sessions", "list", "-o", "json"]
        if let p = profile, !p.isEmpty, p != "__ALL__" { args += ["--profile", p] }
        if let r = region, !r.isEmpty, r != "__ALL__" { args += ["--region", r] }

        ProcessRunner.shared.runCLI(args: args, nonInteractive: true, timeout: 45, logCommand: !silent) { [weak self] result in
            guard let self = self else { return }
            if self.activeOperation == .refreshingSessions {
                self.activeOperation = .idle
            }
            switch result {
            case .failure(let err):
                self.sessionsError = err.localizedDescription
            case .success(let out):
                guard out.exitCode == 0 else {
                    let detail = out.stderrString.trimmingCharacters(in: .whitespacesAndNewlines)
                    self.sessionsError = detail.isEmpty ? "Exited with code \(out.exitCode)" : detail
                    return
                }
                do {
                    let decoded = try JSONDecoder().decode([ActiveSessionRecord].self, from: out.stdout)
                    self.activeSessions = decoded
                    self.sessionsLoadedAt = Date()
                    self.sessionsError = out.stderrString.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                        ? nil
                        : out.stderrString.trimmingCharacters(in: .whitespacesAndNewlines)
                } catch {
                    self.sessionsError = "Failed to decode sessions JSON: \(error.localizedDescription)"
                }
            }
        }
    }

    public func terminateSession(_ session: ActiveSessionRecord, completion: ((Bool) -> Void)? = nil) {
        activeOperation = .terminatingSession(session.sessionId)
        var args = ["sessions", "terminate", session.sessionId, "-o", "json"]
        if !session.profile.isEmpty { args += ["--profile", session.profile] }
        if !session.region.isEmpty { args += ["--region", session.region] }

        ProcessRunner.shared.runCLI(args: args, nonInteractive: true, timeout: 25, logCommand: true) { [weak self] result in
            guard let self = self else { return }
            self.activeOperation = .idle
            switch result {
            case .failure(let err):
                self.showBanner("Terminate failed: \(err.localizedDescription)", isError: true)
                completion?(false)
            case .success(let out):
                if out.exitCode == 0 {
                    self.activeSessions.removeAll { $0.sessionId == session.sessionId }
                    self.showBanner("Terminated \(session.sessionId)")
                    completion?(true)
                } else {
                    let detail = out.stderrString.trimmingCharacters(in: .whitespacesAndNewlines)
                    self.showBanner(detail.isEmpty ? "Failed to terminate session" : detail, isError: true)
                    completion?(false)
                }
            }
        }
    }

    // MARK: - Parameter Store

    public func listParameters(
        profile: String,
        region: String,
        path: String,
        recursive: Bool,
        completion: @escaping (Result<[ParameterRecord], Error>) -> Void
    ) {
        activeOperation = .loadingParams
        var args = ["param", "list", path, "--profile", profile, "--region", region, "-o", "json"]
        if recursive { args.append("--recursive") }

        ProcessRunner.shared.runCLI(args: args, nonInteractive: true, timeout: 30, logCommand: true) { [weak self] result in
            guard let self = self else { return }
            if self.activeOperation == .loadingParams {
                self.activeOperation = .idle
            }
            switch result {
            case .failure(let err):
                completion(.failure(err))
            case .success(let out):
                guard out.exitCode == 0 else {
                    let detail = out.stderrString.trimmingCharacters(in: .whitespacesAndNewlines)
                    completion(.failure(NSError(
                        domain: "SsmboxParam",
                        code: Int(out.exitCode),
                        userInfo: [NSLocalizedDescriptionKey: detail.isEmpty ? "Exited with code \(out.exitCode)" : detail]
                    )))
                    return
                }
                do {
                    let decoded = try JSONDecoder().decode([ParameterRecord].self, from: out.stdout)
                    completion(.success(decoded))
                } catch {
                    completion(.failure(error))
                }
            }
        }
    }

    public func getParameter(
        profile: String,
        region: String,
        name: String,
        completion: @escaping (Result<ParameterRecord, Error>) -> Void
    ) {
        let args = ["param", "get", name, "--profile", profile, "--region", region, "-o", "json"]
        ProcessRunner.shared.runCLI(args: args, nonInteractive: true, timeout: 25, logCommand: true) { result in
            switch result {
            case .failure(let err):
                completion(.failure(err))
            case .success(let out):
                guard out.exitCode == 0 else {
                    let detail = out.stderrString.trimmingCharacters(in: .whitespacesAndNewlines)
                    completion(.failure(NSError(
                        domain: "SsmboxParam",
                        code: Int(out.exitCode),
                        userInfo: [NSLocalizedDescriptionKey: detail.isEmpty ? "Exited with code \(out.exitCode)" : detail]
                    )))
                    return
                }
                do {
                    let decoded = try JSONDecoder().decode(ParameterRecord.self, from: out.stdout)
                    completion(.success(decoded))
                } catch {
                    completion(.failure(error))
                }
            }
        }
    }

    // MARK: - Doctor & Setup Init

    public func runDoctor() {
        activeOperation = .runningDoctor
        lastDoctorError = nil
        ProcessRunner.shared.runCLI(args: ["doctor", "-o", "json"], nonInteractive: true, timeout: 30, logCommand: true) { [weak self] result in
            guard let self = self else { return }
            if self.activeOperation == .runningDoctor {
                self.activeOperation = .idle
            }
            self.lastDoctorRunAt = Date()
            switch result {
            case .failure(let err):
                self.lastDoctorReport = nil
                self.lastDoctorError = err.localizedDescription
            case .success(let out):
                do {
                    // Note: `ssmbox doctor -o json` returns exit code 1 when a fatal check fails,
                    // while STILL emitting valid JSON on stdout.
                    let decoded = try JSONDecoder().decode(DoctorReport.self, from: out.stdout)
                    self.lastDoctorReport = decoded
                    self.lastDoctorError = nil
                } catch {
                    self.lastDoctorReport = nil
                    let detail = out.stderrString.trimmingCharacters(in: .whitespacesAndNewlines)
                    self.lastDoctorError = detail.isEmpty ? "Failed to decode doctor output: \(error.localizedDescription)" : detail
                }
            }
        }
    }

    public func runInit(
        profiles: [String],
        regions: [String],
        defaultProfile: String?,
        defaultRegion: String?,
        completion: @escaping (Result<Void, Error>) -> Void
    ) {
        activeOperation = .runningInit
        var args = ["init", "--force"]
        args += ["--profiles", profiles.joined(separator: ",")]
        args += ["--regions", regions.joined(separator: ",")]
        if let dp = defaultProfile, !dp.isEmpty { args += ["--default-profile", dp] }
        if let dr = defaultRegion, !dr.isEmpty { args += ["--default-region", dr] }

        ProcessRunner.shared.runCLI(args: args, nonInteractive: true, timeout: 20, logCommand: true) { [weak self] result in
            guard let self = self else { return }
            if self.activeOperation == .runningInit {
                self.activeOperation = .idle
            }
            switch result {
            case .failure(let err):
                completion(.failure(err))
            case .success(let out):
                if out.exitCode == 0 {
                    self.refreshState { _ in completion(.success(())) }
                } else {
                    let detail = out.stderrString.trimmingCharacters(in: .whitespacesAndNewlines)
                    completion(.failure(NSError(
                        domain: "SsmboxInit",
                        code: Int(out.exitCode),
                        userInfo: [NSLocalizedDescriptionKey: detail.isEmpty ? "ssmbox init exited \(out.exitCode)" : detail]
                    )))
                }
            }
        }
    }

    // MARK: - Testing & Screenshot Support

    public func applySyntheticStateForTesting(
        snapshot: AppStateSnapshot,
        isStateLoaded: Bool = true,
        lastStateError: String? = nil,
        activeSessions: [ActiveSessionRecord] = [],
        doctorReport: DoctorReport? = nil,
        activeOperation: ActiveOperation = .idle,
        bannerMessage: String? = nil
    ) {
        let apply = {
            self.snapshot = snapshot
            self.isStateLoaded = isStateLoaded
            self.lastStateError = lastStateError
            self.activeSessions = activeSessions
            self.sessionsLoadedAt = activeSessions.isEmpty ? nil : Date()
            self.lastDoctorReport = doctorReport
            self.lastDoctorRunAt = doctorReport != nil ? Date() : nil
            self.activeOperation = activeOperation
            self.bannerMessage = bannerMessage
        }
        if Thread.isMainThread { apply() } else { DispatchQueue.main.async(execute: apply) }
    }
}
