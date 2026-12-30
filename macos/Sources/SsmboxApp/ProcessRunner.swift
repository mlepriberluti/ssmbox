import Foundation
import Combine

public struct LogEntry: Identifiable, Equatable {
    public let id: UUID
    public let timestamp: Date
    public let text: String
    public let isError: Bool

    public init(id: UUID = UUID(), timestamp: Date = Date(), text: String, isError: Bool = false) {
        self.id = id
        self.timestamp = timestamp
        self.text = text
        self.isError = isError
    }

    private static let timeFormatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "HH:mm:ss"
        return f
    }()

    public var formattedLine: String {
        "[\(Self.timeFormatter.string(from: timestamp))] \(text)"
    }
}

public struct ProcessOutput {
    public let exitCode: Int32
    public let stdout: Data
    public let stderr: Data
    public let timedOut: Bool

    public var stdoutString: String {
        String(data: stdout, encoding: .utf8) ?? ""
    }

    public var stderrString: String {
        String(data: stderr, encoding: .utf8) ?? ""
    }
}

public class ProcessRunner: ObservableObject {
    public static let shared = ProcessRunner()

    public static let maxLogBytes = 200 * 1024
    public static let maxLogEntries = 2000

    @Published public private(set) var logEntries: [LogEntry] = []

    private let activeProcessesLock = NSLock()
    private var activeProcesses: [Int32: Process] = [:]

    private init() {}

    /// Build an environment dictionary with standard macOS CLI tool paths prepended.
    public static func augmentedEnvironment(extra: [String: String] = [:]) -> [String: String] {
        var env = ProcessInfo.processInfo.environment
        let home = NSHomeDirectory()
        let extraPaths = [
            (home as NSString).appendingPathComponent(".local/bin"),
            "/opt/homebrew/bin",
            "/usr/local/bin",
            "/usr/bin",
            "/bin",
            "/usr/sbin",
            "/sbin",
        ]
        let existing = (env["PATH"] ?? "").split(separator: ":").map(String.init)
        var merged: [String] = []
        var seen: Set<String> = []
        for p in extraPaths + existing where !p.isEmpty && seen.insert(p).inserted {
            merged.append(p)
        }
        env["PATH"] = merged.joined(separator: ":")
        env["PYTHONIOENCODING"] = "utf-8"
        for (k, v) in extra {
            env[k] = v
        }
        return env
    }

    /// Keep at most `maxBytes` from the tail of `text`, breaking cleanly on a newline boundary.
    public static func trimLogPreservingLines(_ text: String, maxBytes: Int) -> String {
        let utf8 = text.utf8
        guard utf8.count > maxBytes else { return text }
        let dropCount = utf8.count - maxBytes
        guard let cutIdx = utf8.index(utf8.startIndex, offsetBy: dropCount, limitedBy: utf8.endIndex) else {
            return text
        }
        let tail = String(text[cutIdx...])
        if let nl = tail.firstIndex(of: "\n") {
            let after = tail.index(after: nl)
            return String(tail[after...])
        }
        return tail
    }

    public func appendLog(_ text: String, isError: Bool = false) {
        let redacted = LogRedactor.redact(text)
        let lines = redacted
            .replacingOccurrences(of: "\r\n", with: "\n")
            .replacingOccurrences(of: "\r", with: "\n")
            .split(separator: "\n", omittingEmptySubsequences: true)
            .map(String.init)
        guard !lines.isEmpty else { return }

        let now = Date()
        let newEntries = lines.map { LogEntry(timestamp: now, text: $0, isError: isError) }
        let update = {
            self.logEntries.append(contentsOf: newEntries)
            if self.logEntries.count > Self.maxLogEntries {
                self.logEntries.removeFirst(self.logEntries.count - Self.maxLogEntries)
            }
        }
        if Thread.isMainThread { update() } else { DispatchQueue.main.async(execute: update) }
    }

    public func clearLogs() {
        let update = { self.logEntries.removeAll() }
        if Thread.isMainThread { update() } else { DispatchQueue.main.async(execute: update) }
    }

    /// Run a resolved `ssmbox` CLI command asynchronously on a background queue.
    public func runCLI(
        args: [String],
        nonInteractive: Bool = true,
        timeout: TimeInterval = 45,
        logCommand: Bool = true,
        logOutput: Bool = false,
        completion: @escaping (Result<ProcessOutput, Error>) -> Void
    ) {
        guard let resolved = ConfigManager.shared.resolveCLI() else {
            let err = NSError(
                domain: "SsmboxApp",
                code: 127,
                userInfo: [NSLocalizedDescriptionKey: "Could not locate the `ssmbox` CLI executable. Install it with `uv tool install ssmbox` or set its path in Settings."]
            )
            appendLog("[CLI] \(err.localizedDescription)", isError: true)
            DispatchQueue.main.async { completion(.failure(err)) }
            return
        }

        let fullArgs = resolved.prefixArgs + (nonInteractive ? ["--non-interactive"] : []) + args
        if logCommand {
            appendLog("Running: ssmbox \(args.joined(separator: " "))")
        }

        DispatchQueue.global(qos: .userInitiated).async {
            let process = Process()
            process.executableURL = URL(fileURLWithPath: resolved.executablePath)
            process.arguments = fullArgs
            process.environment = Self.augmentedEnvironment()
            if let cwd = resolved.workingDirectory {
                process.currentDirectoryURL = URL(fileURLWithPath: cwd)
            }

            let outPipe = Pipe()
            let errPipe = Pipe()
            process.standardOutput = outPipe
            process.standardError = errPipe

            let outLock = NSLock()
            var outData = Data()
            var errData = Data()

            outPipe.fileHandleForReading.readabilityHandler = { handle in
                let chunk = handle.availableData
                guard !chunk.isEmpty else { return }
                outLock.lock()
                outData.append(chunk)
                outLock.unlock()
                if logOutput, let text = String(data: chunk, encoding: .utf8) {
                    self.appendLog(text, isError: false)
                }
            }
            errPipe.fileHandleForReading.readabilityHandler = { handle in
                let chunk = handle.availableData
                guard !chunk.isEmpty else { return }
                outLock.lock()
                errData.append(chunk)
                outLock.unlock()
                if logOutput, let text = String(data: chunk, encoding: .utf8) {
                    self.appendLog(text, isError: true)
                }
            }

            let timedOutFlag = AtomicFlag(false)
            let doneSem = DispatchSemaphore(value: 0)
            process.terminationHandler = { _ in
                doneSem.signal()
            }

            do {
                try process.run()
            } catch {
                outPipe.fileHandleForReading.readabilityHandler = nil
                errPipe.fileHandleForReading.readabilityHandler = nil
                self.appendLog("[CLI] Failed to start process: \(error.localizedDescription)", isError: true)
                DispatchQueue.main.async { completion(.failure(error)) }
                return
            }

            let pid = process.processIdentifier
            self.activeProcessesLock.lock()
            self.activeProcesses[pid] = process
            self.activeProcessesLock.unlock()

            let waitResult = doneSem.wait(timeout: .now() + timeout)
            if waitResult == .timedOut {
                timedOutFlag.set(true)
                self.appendLog("[CLI] Timed out after \(Int(timeout))s: ssmbox \(args.joined(separator: " "))", isError: true)
                Self.terminateTree(pid: pid)
                _ = doneSem.wait(timeout: .now() + 3)
            }

            self.activeProcessesLock.lock()
            self.activeProcesses.removeValue(forKey: pid)
            self.activeProcessesLock.unlock()

            outPipe.fileHandleForReading.readabilityHandler = nil
            errPipe.fileHandleForReading.readabilityHandler = nil

            let remOut = outPipe.fileHandleForReading.readDataToEndOfFile()
            let remErr = errPipe.fileHandleForReading.readDataToEndOfFile()
            outLock.lock()
            outData.append(remOut)
            errData.append(remErr)
            outLock.unlock()

            let exitCode = process.terminationStatus
            let output = ProcessOutput(
                exitCode: exitCode,
                stdout: outData,
                stderr: errData,
                timedOut: timedOutFlag.isSet
            )

            if exitCode != 0 && !logOutput {
                let errSummary = output.stderrString.trimmingCharacters(in: .whitespacesAndNewlines)
                if !errSummary.isEmpty {
                    self.appendLog("[CLI exit \(exitCode)] \(errSummary)", isError: true)
                }
            }

            DispatchQueue.main.async {
                completion(.success(output))
            }
        }
    }

    /// Recursively terminate a process and all its child processes (SIGTERM, then SIGKILL if still alive).
    public static func terminateTree(pid: Int32) {
        guard pid > 1 else { return }
        let descendants = childPIDsRecursive(of: pid)
        for child in descendants.reversed() {
            kill(child, SIGTERM)
        }
        kill(pid, SIGTERM)

        // Wait up to 400ms for graceful exit before escalating to SIGKILL.
        let deadline = Date().addingTimeInterval(0.4)
        while Date() < deadline {
            if kill(pid, 0) != 0 {
                return
            }
            usleep(40_000)
        }
        for child in descendants.reversed() {
            kill(child, SIGKILL)
        }
        kill(pid, SIGKILL)
    }

    public func terminateAllTrackedProcesses() {
        activeProcessesLock.lock()
        let pids = Array(activeProcesses.keys)
        activeProcessesLock.unlock()
        for pid in pids {
            Self.terminateTree(pid: pid)
        }
    }

    private static func childPIDsRecursive(of parentPID: Int32) -> [Int32] {
        var result: [Int32] = []
        var queue: [Int32] = [parentPID]
        var seen: Set<Int32> = [parentPID]

        while !queue.isEmpty {
            let current = queue.removeFirst()
            let p = Process()
            let pipe = Pipe()
            p.executableURL = URL(fileURLWithPath: "/usr/bin/pgrep")
            p.arguments = ["-P", "\(current)"]
            p.standardOutput = pipe
            p.standardError = FileHandle.nullDevice
            do {
                try p.run()
                let data = pipe.fileHandleForReading.readDataToEndOfFile()
                p.waitUntilExit()
                guard let text = String(data: data, encoding: .utf8) else { continue }
                for token in text.split(whereSeparator: { $0.isWhitespace || $0.isNewline }) {
                    if let child = Int32(token), seen.insert(child).inserted {
                        result.append(child)
                        queue.append(child)
                    }
                }
            } catch {
                continue
            }
        }
        return result
    }
}
