import Foundation
import Combine

/// How Ssmbox.app invokes the `ssmbox` CLI.
public struct ResolvedCLI: Equatable {
    public let executablePath: String
    public let prefixArgs: [String]
    public let workingDirectory: String?

    public var displayPath: String {
        prefixArgs.isEmpty
            ? executablePath
            : "\(executablePath) \(prefixArgs.joined(separator: " "))"
    }

    public init(executablePath: String, prefixArgs: [String] = [], workingDirectory: String? = nil) {
        self.executablePath = executablePath
        self.prefixArgs = prefixArgs
        self.workingDirectory = workingDirectory
    }
}

public class ConfigManager: ObservableObject {
    public static let shared = ConfigManager()

    public static let cliPathKey = "ssmbox_cli_path"
    public static let terminalPrefKey = "ssmbox_terminal_pref"
    public static let customTerminalTemplateKey = "ssmbox_custom_terminal_template"
    public static let menuBarStyleKey = "ssmbox_menubar_style"
    public static let sessionPollMinutesKey = "ssmbox_session_poll_minutes"
    public static let defaultGridPanesKey = "ssmbox_default_grid_panes"
    public static let launchAgentLabel = "io.github.mlepriberluti.ssmbox"

    public static var launchAgentPlistPath: String {
        (NSHomeDirectory() as NSString)
            .appendingPathComponent("Library/LaunchAgents/\(launchAgentLabel).plist")
    }

    @Published public private(set) var launchAtLogin: Bool
    @Published public private(set) var customCLIPath: String

    @Published public var terminalPreference: TerminalAppPreference {
        didSet { UserDefaults.standard.set(terminalPreference.rawValue, forKey: Self.terminalPrefKey) }
    }

    @Published public var customTerminalTemplate: String {
        didSet { UserDefaults.standard.set(customTerminalTemplate, forKey: Self.customTerminalTemplateKey) }
    }

    @Published public var menuBarDisplayStyle: MenuBarDisplayStyle {
        didSet { UserDefaults.standard.set(menuBarDisplayStyle.rawValue, forKey: Self.menuBarStyleKey) }
    }

    /// 0 = manual only; >0 = periodic background `ssmbox sessions` check every N minutes.
    @Published public var sessionPollMinutes: Int {
        didSet { UserDefaults.standard.set(sessionPollMinutes, forKey: Self.sessionPollMinutesKey) }
    }

    @Published public var defaultGridPanes: Int {
        didSet { UserDefaults.standard.set(defaultGridPanes, forKey: Self.defaultGridPanesKey) }
    }

    private var cachedLoginShellCLI: String?? = nil

    private init() {
        let defaults = UserDefaults.standard
        self.launchAtLogin = FileManager.default.fileExists(atPath: Self.launchAgentPlistPath)
        self.customCLIPath = defaults.string(forKey: Self.cliPathKey) ?? ""

        if let rawTerm = defaults.string(forKey: Self.terminalPrefKey),
           let parsedTerm = TerminalAppPreference(rawValue: rawTerm) {
            self.terminalPreference = parsedTerm
        } else {
            self.terminalPreference = .auto
        }

        self.customTerminalTemplate = defaults.string(forKey: Self.customTerminalTemplateKey)
            ?? "open -na Ghostty --args -e sh -lc {cmd}"

        if let rawStyle = defaults.string(forKey: Self.menuBarStyleKey),
           let parsedStyle = MenuBarDisplayStyle(rawValue: rawStyle) {
            self.menuBarDisplayStyle = parsedStyle
        } else {
            self.menuBarDisplayStyle = .iconAndCounts
        }

        self.sessionPollMinutes = defaults.integer(forKey: Self.sessionPollMinutesKey)
        let savedPanes = defaults.integer(forKey: Self.defaultGridPanesKey)
        self.defaultGridPanes = savedPanes >= 2 ? savedPanes : 2
    }

    /// Resolve the default config.yaml path (mirroring `ssmbox.paths.config_file`).
    public var configFilePath: String {
        let env = ProcessInfo.processInfo.environment
        if let overrideCfg = env["SSMBOX_CONFIG"], !overrideCfg.isEmpty {
            return (overrideCfg as NSString).expandingTildeInPath
        }
        let baseDir: String
        if let xdg = env["XDG_CONFIG_HOME"], !xdg.isEmpty {
            baseDir = ((xdg as NSString).expandingTildeInPath as NSString).appendingPathComponent("ssmbox")
        } else {
            baseDir = (NSHomeDirectory() as NSString).appendingPathComponent(".config/ssmbox")
        }
        return (baseDir as NSString).appendingPathComponent("config.yaml")
    }

    public var configFileExists: Bool {
        FileManager.default.fileExists(atPath: configFilePath)
    }

    public var stateDirPath: String {
        let env = ProcessInfo.processInfo.environment
        if let overrideHome = env["SSMBOX_HOME"], !overrideHome.isEmpty {
            return (overrideHome as NSString).expandingTildeInPath
        }
        return (NSHomeDirectory() as NSString).appendingPathComponent(".ssmbox")
    }

    public var auditLogFilePath: String {
        (stateDirPath as NSString).appendingPathComponent("connection_log.csv")
    }

    public static func abbreviateHomePath(_ path: String) -> String {
        let home = NSHomeDirectory()
        if path == home { return "~" }
        if path.hasPrefix(home + "/") {
            return "~" + path.dropFirst(home.count)
        }
        return path
    }

    public var displayConfigFilePath: String {
        Self.abbreviateHomePath(configFilePath)
    }

    public var appVersionString: String {
        let info = Bundle.main.infoDictionary ?? [:]
        let short = info["CFBundleShortVersionString"] as? String ?? "dev"
        let build = info["CFBundleVersion"] as? String
        if let build = build, !build.isEmpty {
            return "\(short) (\(build))"
        }
        return short
    }

    public func reloadExternalState() {
        cachedLoginShellCLI = nil
        let update = {
            self.launchAtLogin = FileManager.default.fileExists(atPath: Self.launchAgentPlistPath)
            self.customCLIPath = UserDefaults.standard.string(forKey: Self.cliPathKey) ?? ""
        }
        if Thread.isMainThread { update() } else { DispatchQueue.main.async(execute: update) }
    }

    public func setCustomCLIPath(_ path: String) -> Bool {
        let trimmed = path.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            UserDefaults.standard.removeObject(forKey: Self.cliPathKey)
            let update = { self.customCLIPath = "" }
            if Thread.isMainThread { update() } else { DispatchQueue.main.async(execute: update) }
            return true
        }
        guard FileManager.default.isExecutableFile(atPath: trimmed) else { return false }
        UserDefaults.standard.set(trimmed, forKey: Self.cliPathKey)
        let update = { self.customCLIPath = trimmed }
        if Thread.isMainThread { update() } else { DispatchQueue.main.async(execute: update) }
        return true
    }

    /// Locate an executable `ssmbox` CLI:
    /// 1. Explicit Settings override
    /// 2. Standard install & shim paths (`~/.local/bin`, Homebrew, mise, pyenv, asdf, pip --user, PATH)
    /// 3. Local dev repo checkout inferred from `Ssmbox.app`
    /// 4. One-shot login shell lookup (`command -v ssmbox`)
    public func resolveCLI() -> ResolvedCLI? {
        let fm = FileManager.default
        let home = NSHomeDirectory()

        if !customCLIPath.isEmpty, fm.isExecutableFile(atPath: customCLIPath) {
            return ResolvedCLI(executablePath: customCLIPath, prefixArgs: [], workingDirectory: nil)
        }

        var candidates: [String] = [
            (home as NSString).appendingPathComponent(".local/bin/ssmbox"),
            "/opt/homebrew/bin/ssmbox",
            "/usr/local/bin/ssmbox",
            (home as NSString).appendingPathComponent(".venvs/ssmbox/bin/ssmbox"),
            (home as NSString).appendingPathComponent(".local/share/mise/shims/ssmbox"),
            (home as NSString).appendingPathComponent(".pyenv/shims/ssmbox"),
            (home as NSString).appendingPathComponent(".asdf/shims/ssmbox"),
        ]

        let userPythonDir = (home as NSString).appendingPathComponent("Library/Python")
        if let versions = try? fm.contentsOfDirectory(atPath: userPythonDir) {
            for version in versions.sorted(by: >) {
                let candidate = ((userPythonDir as NSString).appendingPathComponent(version) as NSString)
                    .appendingPathComponent("bin/ssmbox")
                candidates.append(candidate)
            }
        }

        if let pathEnv = ProcessInfo.processInfo.environment["PATH"] {
            for dir in pathEnv.split(separator: ":") {
                let candidate = (String(dir) as NSString).appendingPathComponent("ssmbox")
                if !candidates.contains(candidate) {
                    candidates.append(candidate)
                }
            }
        }

        for candidate in candidates where fm.isExecutableFile(atPath: candidate) {
            return ResolvedCLI(executablePath: candidate, prefixArgs: [], workingDirectory: nil)
        }

        // Local dev checkout: <repo>/macos/Ssmbox.app -> <repo>
        let inferredRepo = Bundle.main.bundleURL
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .path
        if fm.fileExists(atPath: (inferredRepo as NSString).appendingPathComponent("ssmbox/__init__.py")) {
            let repoCli = (inferredRepo as NSString).appendingPathComponent(".venv/bin/ssmbox")
            if fm.isExecutableFile(atPath: repoCli) {
                return ResolvedCLI(executablePath: repoCli, prefixArgs: [], workingDirectory: inferredRepo)
            }
            let repoPy = (inferredRepo as NSString).appendingPathComponent(".venv/bin/python")
            if fm.isExecutableFile(atPath: repoPy) {
                return ResolvedCLI(
                    executablePath: repoPy,
                    prefixArgs: ["-m", "ssmbox"],
                    workingDirectory: inferredRepo
                )
            }
        }

        if let shellFound = resolveCLIViaLoginShell(), fm.isExecutableFile(atPath: shellFound) {
            return ResolvedCLI(executablePath: shellFound, prefixArgs: [], workingDirectory: nil)
        }

        return nil
    }

    private func resolveCLIViaLoginShell() -> String? {
        if let cached = cachedLoginShellCLI {
            return cached
        }
        let shells = [
            ProcessInfo.processInfo.environment["SHELL"] ?? "/bin/zsh",
            "/bin/zsh",
            "/bin/bash",
        ]
        var seen: Set<String> = []
        for shell in shells where seen.insert(shell).inserted && FileManager.default.isExecutableFile(atPath: shell) {
            let p = Process()
            let outPipe = Pipe()
            p.executableURL = URL(fileURLWithPath: shell)
            p.arguments = ["-lc", "command -v ssmbox"]
            p.standardOutput = outPipe
            p.standardError = FileHandle.nullDevice

            do {
                try p.run()
                let deadline = DispatchTime.now() + .seconds(3)
                let done = DispatchSemaphore(value: 0)
                p.terminationHandler = { _ in done.signal() }
                if done.wait(timeout: deadline) == .timedOut {
                    p.terminate()
                    continue
                }
                guard p.terminationStatus == 0 else { continue }
                let data = outPipe.fileHandleForReading.readDataToEndOfFile()
                if let raw = String(data: data, encoding: .utf8)?
                    .split(separator: "\n")
                    .last
                    .map({ $0.trimmingCharacters(in: .whitespacesAndNewlines) }),
                   !raw.isEmpty,
                   raw.hasPrefix("/") {
                    cachedLoginShellCLI = .some(raw)
                    return raw
                }
            } catch {
                continue
            }
        }
        cachedLoginShellCLI = .some(nil)
        return nil
    }

    public var needsCLIPath: Bool { resolveCLI() == nil }

    private func resolveLaunchAgentScript() -> String? {
        let bundleSibling = Bundle.main.bundleURL
            .deletingLastPathComponent()
            .appendingPathComponent("install_launch_agent.sh")
            .path
        if FileManager.default.fileExists(atPath: bundleSibling) {
            return bundleSibling
        }
        return nil
    }

    @discardableResult
    public func setLaunchAtLogin(_ enabled: Bool) -> (success: Bool, error: String?) {
        if let scriptPath = resolveLaunchAgentScript() {
            return runLaunchAgentScript(scriptPath, enabled: enabled)
        }
        return manageLaunchAgentInline(enabled: enabled)
    }

    private func runLaunchAgentScript(_ scriptPath: String, enabled: Bool) -> (Bool, String?) {
        let task = Process()
        let outPipe = Pipe()
        let errPipe = Pipe()
        task.executableURL = URL(fileURLWithPath: "/bin/bash")
        task.arguments = enabled ? [scriptPath] : [scriptPath, "--uninstall"]
        task.standardOutput = outPipe
        task.standardError = errPipe

        do {
            try task.run()
            let outData = outPipe.fileHandleForReading.readDataToEndOfFile()
            let errData = errPipe.fileHandleForReading.readDataToEndOfFile()
            task.waitUntilExit()

            let actualInstalled = FileManager.default.fileExists(atPath: Self.launchAgentPlistPath)
            let update = { self.launchAtLogin = actualInstalled }
            if Thread.isMainThread { update() } else { DispatchQueue.main.async(execute: update) }

            if task.terminationStatus == 0 {
                return (true, nil)
            }
            let errText = String(data: errData, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            let outText = String(data: outData, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            let detail = !errText.isEmpty ? errText : (!outText.isEmpty ? outText : "Exited with code \(task.terminationStatus).")
            ProcessRunner.shared.appendLog("[LaunchAtLogin] Failed: \(detail)", isError: true)
            return (false, detail)
        } catch {
            reloadExternalState()
            return (false, error.localizedDescription)
        }
    }

    private func manageLaunchAgentInline(enabled: Bool) -> (Bool, String?) {
        let fm = FileManager.default
        let plistPath = Self.launchAgentPlistPath
        let uid = getuid()

        if !enabled {
            _ = runQuick("/bin/launchctl", ["bootout", "gui/\(uid)/\(Self.launchAgentLabel)"])
            try? fm.removeItem(atPath: plistPath)
            reloadExternalState()
            return (true, nil)
        }

        let appPath = Bundle.main.bundleURL.path
        let launchAgentsDir = (plistPath as NSString).deletingLastPathComponent
        let logDir = (NSHomeDirectory() as NSString).appendingPathComponent("Library/Logs/Ssmbox")

        do {
            try fm.createDirectory(atPath: launchAgentsDir, withIntermediateDirectories: true)
            try fm.createDirectory(atPath: logDir, withIntermediateDirectories: true)

            let plist: [String: Any] = [
                "Label": Self.launchAgentLabel,
                "ProgramArguments": ["/usr/bin/open", "-a", appPath],
                "RunAtLoad": true,
                "KeepAlive": false,
                "LimitLoadToSessionType": "Aqua",
                "ProcessType": "Interactive",
                "StandardOutPath": (logDir as NSString).appendingPathComponent("launchagent.out.log"),
                "StandardErrorPath": (logDir as NSString).appendingPathComponent("launchagent.err.log"),
            ]
            let data = try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
            try data.write(to: URL(fileURLWithPath: plistPath), options: .atomic)

            _ = runQuick("/bin/launchctl", ["bootout", "gui/\(uid)/\(Self.launchAgentLabel)"])
            let status = runQuick("/bin/launchctl", ["bootstrap", "gui/\(uid)", plistPath])
            reloadExternalState()
            if status != 0 {
                return (false, "launchctl bootstrap exited with code \(status).")
            }
            return (true, nil)
        } catch {
            reloadExternalState()
            return (false, error.localizedDescription)
        }
    }

    private func runQuick(_ executable: String, _ args: [String]) -> Int32 {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: executable)
        p.arguments = args
        p.standardOutput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        do {
            try p.run()
            p.waitUntilExit()
            return p.terminationStatus
        } catch {
            return 1
        }
    }
}
