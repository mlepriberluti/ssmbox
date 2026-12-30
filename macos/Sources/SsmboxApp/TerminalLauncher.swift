import Foundation
import AppKit

public enum TerminalLaunchError: LocalizedError {
    case cliNotFound
    case executableNotFound(String)
    case launchFailed(String)

    public var errorDescription: String? {
        switch self {
        case .cliNotFound:
            return "Could not find the `ssmbox` CLI. Install it (`uv tool install ssmbox`) or set its path in Settings."
        case .executableNotFound(let app):
            return "\(app) was not found on this Mac. Pick another terminal in Settings."
        case .launchFailed(let msg):
            return "Failed to open terminal: \(msg)"
        }
    }
}

public enum TerminalLauncher {
    public static let iTermBundlePaths: [String] = [
        "/Applications/iTerm.app",
        (NSHomeDirectory() as NSString).appendingPathComponent("Applications/iTerm.app"),
    ]

    public static func isITermInstalled(fileManager: FileManager = .default) -> Bool {
        iTermBundlePaths.contains { fileManager.fileExists(atPath: $0) }
    }

    public static func resolveEffectiveTerminal(
        _ preference: TerminalAppPreference,
        iTermInstalled: Bool? = nil
    ) -> TerminalAppPreference {
        if preference == .auto {
            let hasITerm = iTermInstalled ?? isITermInstalled()
            return hasITerm ? .iterm : .terminal
        }
        return preference
    }

    /// Strict POSIX single-quoting safe for arbitrary arguments (spaces, quotes, `$`, backticks).
    public static func shellQuote(_ value: String) -> String {
        if value.isEmpty { return "''" }
        let safeSet = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_./:@=+,")
        if value.unicodeScalars.allSatisfy({ safeSet.contains($0) }) {
            return value
        }
        return "'" + value.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }

    public static func applescriptString(_ value: String) -> String {
        let escaped = value
            .replacingOccurrences(of: "\\", with: "\\\\")
            .replacingOccurrences(of: "\"", with: "\\\"")
            .replacingOccurrences(of: "\n", with: "\\n")
        return "\"\(escaped)\""
    }

    public static func buildShellCommand(cli: ResolvedCLI, args: [String]) -> String {
        let argv = [cli.executablePath] + cli.prefixArgs + args
        let cmd = argv.map(shellQuote).joined(separator: " ")
        if let cwd = cli.workingDirectory, !cwd.isEmpty {
            return "cd \(shellQuote(cwd)) && \(cmd)"
        }
        return cmd
    }

    public static func buildITermScript(command: String) -> String {
        return """
        tell application "iTerm"
            activate
            set newWin to (create window with default profile)
            tell current session of newWin
                write text \(applescriptString(command))
            end tell
        end tell
        """
    }

    public static func buildTerminalAppScript(command: String) -> String {
        return """
        tell application "Terminal"
            activate
            do script \(applescriptString(command))
        end tell
        """
    }

    public static func buildCustomShellCommand(template: String, command: String) -> String {
        let trimmed = template.trimmingCharacters(in: .whitespacesAndNewlines)
        let quotedCmd = shellQuote(command)
        if trimmed.contains("{cmd}") {
            return trimmed.replacingOccurrences(of: "{cmd}", with: quotedCmd)
        }
        return "\(trimmed) \(quotedCmd)"
    }

    // MARK: - High-level ssmbox Actions

    @discardableResult
    public static func launchShell(instance: InstanceRecord) -> Result<Void, Error> {
        var args = ["connect", instance.id]
        if !instance.profile.isEmpty { args += ["--profile", instance.profile] }
        if !instance.region.isEmpty { args += ["--region", instance.region] }
        return launchCLI(args: args)
    }

    @discardableResult
    public static func launchRDP(instance: InstanceRecord) -> Result<Void, Error> {
        var args = ["rdp", instance.id]
        if !instance.profile.isEmpty { args += ["--profile", instance.profile] }
        if !instance.region.isEmpty { args += ["--region", instance.region] }
        return launchCLI(args: args)
    }

    @discardableResult
    public static func launchSFTP(instance: InstanceRecord) -> Result<Void, Error> {
        var args = ["sftp", instance.id]
        if !instance.profile.isEmpty { args += ["--profile", instance.profile] }
        if !instance.region.isEmpty { args += ["--region", instance.region] }
        return launchCLI(args: args)
    }

    @discardableResult
    public static func launchGrid(instances: [InstanceRecord], paneCount: Int? = nil) -> Result<Void, Error> {
        guard !instances.isEmpty else {
            return .failure(TerminalLaunchError.launchFailed("Select at least one instance for Grid."))
        }
        var args: [String]
        if instances.count == 1 {
            let inst = instances[0]
            args = ["grid", inst.id]
            if !inst.profile.isEmpty { args += ["--profile", inst.profile] }
            if !inst.region.isEmpty { args += ["--region", inst.region] }
            let count = max(1, paneCount ?? ConfigManager.shared.defaultGridPanes)
            args += ["--count", "\(count)"]
        } else {
            let targetList = instances.map(\.id).joined(separator: ", ")
            args = ["grid", targetList]
        }

        // If iTerm2 is the effective terminal, `ssmbox grid` opens a native tiled iTerm2 window directly.
        // For all other terminals, launch `ssmbox grid` inside that terminal so tmux / output stays visible.
        let effective = resolveEffectiveTerminal(ConfigManager.shared.terminalPreference)
        if effective == .iterm {
            ProcessRunner.shared.runCLI(args: args, nonInteractive: false, timeout: 60, logCommand: true, logOutput: true) { result in
                if case .failure(let err) = result {
                    SsmboxBackend.shared.showBanner(err.localizedDescription, isError: true)
                } else if case .success(let out) = result, out.exitCode != 0 {
                    SsmboxBackend.shared.showBanner("Grid exited with code \(out.exitCode) — check Logs.", isError: true)
                }
            }
            return .success(())
        }
        return launchCLI(args: args)
    }

    @discardableResult
    public static func launchCLI(
        args: [String],
        preference: TerminalAppPreference? = nil,
        customTemplate: String? = nil
    ) -> Result<Void, Error> {
        guard let cli = ConfigManager.shared.resolveCLI() else {
            return .failure(TerminalLaunchError.cliNotFound)
        }
        let pref = preference ?? ConfigManager.shared.terminalPreference
        let effective = resolveEffectiveTerminal(pref)
        let command = buildShellCommand(cli: cli, args: args)
        ProcessRunner.shared.appendLog("[Terminal:\(effective.rawValue)] Launching: ssmbox \(args.joined(separator: " "))")

        switch effective {
        case .iterm, .auto:
            return runAppleScript(buildITermScript(command: command))
        case .terminal:
            return runAppleScript(buildTerminalAppScript(command: command))
        case .ghostty:
            return launchGhostty(command: command)
        case .warp:
            return launchWarp(command: command)
        case .wezterm:
            return launchWezTerm(command: command)
        case .kitty:
            return launchKitty(command: command)
        case .custom:
            let tpl = customTemplate ?? ConfigManager.shared.customTerminalTemplate
            let line = buildCustomShellCommand(template: tpl, command: command)
            return runDetached("/bin/sh", ["-lc", line])
        }
    }

    // MARK: - Terminal-Specific Runners

    private static func runAppleScript(_ source: String) -> Result<Void, Error> {
        let p = Process()
        let errPipe = Pipe()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
        p.arguments = ["-e", source]
        p.standardOutput = FileHandle.nullDevice
        p.standardError = errPipe
        do {
            try p.run()
            let errData = errPipe.fileHandleForReading.readDataToEndOfFile()
            p.waitUntilExit()
            if p.terminationStatus == 0 {
                return .success(())
            }
            let detail = String(data: errData, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? "osascript exited \(p.terminationStatus)"
            ProcessRunner.shared.appendLog("[Terminal] AppleScript error: \(detail)", isError: true)
            return .failure(TerminalLaunchError.launchFailed(detail))
        } catch {
            return .failure(TerminalLaunchError.launchFailed(error.localizedDescription))
        }
    }

    private static func launchGhostty(command: String) -> Result<Void, Error> {
        let binaryCandidates = [
            "/Applications/Ghostty.app/Contents/MacOS/ghostty",
            (NSHomeDirectory() as NSString).appendingPathComponent("Applications/Ghostty.app/Contents/MacOS/ghostty"),
            "/opt/homebrew/bin/ghostty",
            "/usr/local/bin/ghostty",
        ]
        if let bin = binaryCandidates.first(where: { FileManager.default.isExecutableFile(atPath: $0) }) {
            return runDetached(bin, ["-e", "/bin/sh", "-lc", command])
        }
        if FileManager.default.fileExists(atPath: "/Applications/Ghostty.app") {
            return runDetached("/usr/bin/open", ["-na", "Ghostty", "--args", "-e", "/bin/sh", "-lc", command])
        }
        return .failure(TerminalLaunchError.executableNotFound("Ghostty"))
    }

    private static func launchWarp(command: String) -> Result<Void, Error> {
        let warpPaths = [
            "/Applications/Warp.app",
            (NSHomeDirectory() as NSString).appendingPathComponent("Applications/Warp.app"),
        ]
        guard warpPaths.contains(where: { FileManager.default.fileExists(atPath: $0) }) else {
            return .failure(TerminalLaunchError.executableNotFound("Warp"))
        }
        // Write a private (0700) ephemeral launcher script that removes itself after starting.
        let tmpDir = NSTemporaryDirectory()
        let scriptPath = (tmpDir as NSString).appendingPathComponent("ssmbox-\(UUID().uuidString).command")
        let body = "#!/bin/sh\nrm -f \(shellQuote(scriptPath))\nexec /bin/sh -lc \(shellQuote(command))\n"
        do {
            try body.write(toFile: scriptPath, atomically: true, encoding: .utf8)
            try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: scriptPath)
            return runDetached("/usr/bin/open", ["-a", "Warp", scriptPath])
        } catch {
            return .failure(TerminalLaunchError.launchFailed(error.localizedDescription))
        }
    }

    private static func launchWezTerm(command: String) -> Result<Void, Error> {
        let candidates = [
            "/Applications/WezTerm.app/Contents/MacOS/wezterm",
            (NSHomeDirectory() as NSString).appendingPathComponent("Applications/WezTerm.app/Contents/MacOS/wezterm"),
            "/opt/homebrew/bin/wezterm",
            "/usr/local/bin/wezterm",
        ]
        guard let bin = candidates.first(where: { FileManager.default.isExecutableFile(atPath: $0) }) else {
            return .failure(TerminalLaunchError.executableNotFound("WezTerm"))
        }
        return runDetached(bin, ["start", "--", "/bin/sh", "-lc", command])
    }

    private static func launchKitty(command: String) -> Result<Void, Error> {
        let candidates = [
            "/Applications/kitty.app/Contents/MacOS/kitty",
            (NSHomeDirectory() as NSString).appendingPathComponent("Applications/kitty.app/Contents/MacOS/kitty"),
            "/opt/homebrew/bin/kitty",
            "/usr/local/bin/kitty",
        ]
        guard let bin = candidates.first(where: { FileManager.default.isExecutableFile(atPath: $0) }) else {
            return .failure(TerminalLaunchError.executableNotFound("Kitty"))
        }
        return runDetached(bin, ["--", "/bin/sh", "-lc", command])
    }

    private static func runDetached(_ executable: String, _ args: [String]) -> Result<Void, Error> {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: executable)
        p.arguments = args
        p.environment = ProcessRunner.augmentedEnvironment()
        p.standardOutput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        do {
            try p.run()
            return .success(())
        } catch {
            ProcessRunner.shared.appendLog("[Terminal] Launch failed: \(error.localizedDescription)", isError: true)
            return .failure(TerminalLaunchError.launchFailed(error.localizedDescription))
        }
    }
}
