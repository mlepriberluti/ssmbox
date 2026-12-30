import Foundation
import AppKit

private var failures = 0
private var checks = 0

private func expect(_ condition: @autoclosure () -> Bool, _ message: String, line: Int = #line) {
    checks += 1
    if !condition() {
        failures += 1
        fputs("FAIL [line \(line)]: \(message)\n", stderr)
    }
}

private func expectEqual<T: Equatable>(_ actual: T, _ expected: T, _ message: String = "", line: Int = #line) {
    checks += 1
    if actual != expected {
        failures += 1
        let suffix = message.isEmpty ? "" : " (\(message))"
        fputs("FAIL [line \(line)]: expected \(expected), got \(actual)\(suffix)\n", stderr)
    }
}

@main
enum SsmboxAppTests {
    static func main() {
        // 1. JSON decoding of AppStateSnapshot
        do {
            let json = """
            {
              "version": "0.1.0",
              "config_exists": true,
              "config_path": "/tmp/config.yaml",
              "state_dir": "/tmp/.ssmbox",
              "profiles": ["prod", "dev"],
              "available_aws_profiles": ["prod", "dev", "sandbox"],
              "regions": ["eu-west-1", "us-east-1"],
              "default_profile": "dev",
              "default_region": "eu-west-1",
              "cache_expiry_days": 14,
              "cache": {
                "exists": true,
                "path": "/tmp/.ssmbox/instance_cache.json",
                "count": 2,
                "age": "12m ago",
                "valid": true,
                "last_updated": "2026-12-30T12:00:00+00:00"
              },
              "favorites": [
                {
                  "profile": "prod",
                  "region": "eu-west-1",
                  "instance": {
                    "id": "i-00000000000000001",
                    "name": "prod-web-01",
                    "ip": "10.10.1.10",
                    "instance_type": "m6i.large",
                    "state": "running",
                    "platform": "Linux",
                    "tags": {"Env": "production"}
                  }
                }
              ],
              "recent": [],
              "presets": [
                {"name": "Postgres", "local_port": 5432, "remote_port": 5432, "remote_host": "db.internal"}
              ],
              "last_grid": null,
              "instances": [
                {
                  "id": "i-00000000000000001",
                  "name": "prod-web-01",
                  "ip": "10.10.1.10",
                  "instance_type": "m6i.large",
                  "state": "running",
                  "platform": "Linux",
                  "az_name": "eu-west-1a",
                  "az_id": "euw1-az1",
                  "profile": "prod",
                  "region": "eu-west-1",
                  "tags": {"Env": "production", "Role": "frontend"}
                },
                {
                  "id": "i-00000000000000002",
                  "name": "N/A",
                  "ip": "10.20.2.20",
                  "instance_type": "t3.xlarge",
                  "state": "stopped",
                  "platform": "Windows",
                  "az_name": "us-east-1a",
                  "az_id": "use1-az1",
                  "profile": "dev",
                  "region": "us-east-1",
                  "tags": {}
                }
              ]
            }
            """.data(using: .utf8)!

            let snap = try! JSONDecoder().decode(AppStateSnapshot.self, from: json)
            expectEqual(snap.version, "0.1.0")
            expectEqual(snap.cache.count, 2)
            expectEqual(snap.instances.count, 2)
            expectEqual(snap.favorites.count, 1)
            expectEqual(snap.presets.count, 1)
            expectEqual(snap.presets[0].remoteSpec, "db.internal:5432")
            expectEqual(snap.instances[0].environmentBadge, "PROD")
            expectEqual(snap.instances[0].isLinux, true)
            expectEqual(snap.instances[0].isRunning, true)
            expectEqual(snap.instances[1].displayName, "i-00000000000000002", "N/A name falls back to ID")
            expectEqual(snap.instances[1].isWindows, true)
            expectEqual(snap.instances[1].environmentBadge, "DEV", "profile token derives DEV badge")
            expectEqual(
                snap.instances[0].ssmCommand,
                "aws ssm start-session --target i-00000000000000001 --region eu-west-1 --profile prod"
            )
        }

        // 2. JSON decoding of sessions, params, doctor
        do {
            let sessJSON = """
            [{"session_id":"alice-012345","target":"i-0001","target_name":"prod-api-01","profile":"prod","region":"eu-west-1","status":"Connected","owner":"arn:aws:sts::111111111111:assumed-role/Admin/alice@example.com","document_name":"Standard_Stream","start_date":"2026-12-30T11:00:00Z"}]
            """.data(using: .utf8)!
            let sessions = try! JSONDecoder().decode([ActiveSessionRecord].self, from: sessJSON)
            expectEqual(sessions.count, 1)
            expectEqual(sessions[0].shortOwner, "alice@example.com")
            expectEqual(sessions[0].displayTarget, "prod-api-01 (i-0001)")

            let paramJSON = """
            [{"name":"/app/prod/db_pass","type":"SecureString","value":"s3cr3t","version":3,"last_modified_date":"2026-12-30 10:00:00"}]
            """.data(using: .utf8)!
            let params = try! JSONDecoder().decode([ParameterRecord].self, from: paramJSON)
            expectEqual(params.count, 1)
            expectEqual(params[0].isSecret, true)

            let docJSON = """
            {"ok":true,"checks":[{"name":"Python","ok":true,"fatal":true,"detail":"3.12.9"}]}
            """.data(using: .utf8)!
            let doc = try! JSONDecoder().decode(DoctorReport.self, from: docJSON)
            expectEqual(doc.ok, true)
            expectEqual(doc.checks.count, 1)
        }

        // 3. InstanceFilterEngine across 2,500 synthetic hosts
        do {
            let profiles = ["prod", "staging", "dev", "data", "shared"]
            let regions = ["eu-west-1", "us-east-1", "eu-central-1"]
            var fleet: [InstanceRecord] = []
            fleet.reserveCapacity(2500)
            for idx in 0..<2500 {
                let prof = profiles[idx % profiles.count]
                let reg = regions[idx % regions.count]
                let isWin = (idx % 3 == 0)
                fleet.append(
                    InstanceRecord(
                        id: String(format: "i-%017x", idx + 1),
                        name: isWin ? String(format: "%@-win-app-%04d", prof, idx) : String(format: "%@-web-%04d", prof, idx),
                        ip: "10.\(idx / 256).\(idx % 256).10",
                        instanceType: "m6i.large",
                        state: idx % 10 == 0 ? "stopped" : "running",
                        platform: isWin ? "Windows" : "Linux",
                        profile: prof,
                        region: reg,
                        tags: ["Role": idx == 1234 ? "payments-core" : "compute"]
                    )
                )
            }

            let t0 = CFAbsoluteTimeGetCurrent()
            let allRes = InstanceFilterEngine.filter(
                instances: fleet,
                query: "",
                profileFilter: nil,
                platformFilter: .all,
                favoriteIDs: [fleet[999].id],
                maxVisible: 50
            )
            let dt = CFAbsoluteTimeGetCurrent() - t0
            expectEqual(allRes.totalMatches, 2500)
            expectEqual(allRes.visible.count, 50)
            expectEqual(allRes.truncated, true)
            expectEqual(allRes.visible[0].id, fleet[999].id, "favorite floats to top")
            expect(dt < 0.25, "2,500-host filter completes quickly (took \(dt)s)")

            let tagHit = InstanceFilterEngine.filter(
                instances: fleet,
                query: "payments-core",
                profileFilter: nil,
                platformFilter: .all,
                maxVisible: 50
            )
            expectEqual(tagHit.totalMatches, 1)
            expectEqual(tagHit.visible[0].id, fleet[1234].id)

            let winProd = InstanceFilterEngine.filter(
                instances: fleet,
                query: "win-app",
                profileFilter: "prod",
                platformFilter: .windows,
                maxVisible: 50
            )
            expect(winProd.totalMatches > 0, "Windows + prod filter matches")
            expect(winProd.visible.allSatisfy { $0.isWindows && $0.profile == "prod" }, "all matches satisfy profile + OS filters")
        }

        // 4. LogRedactor
        do {
            let sample = "aws_secret_access_key=SuperSecretValue12345 AKIAIOSFODNN7EXAMPLE Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig i-0123456789abcdef0 10.20.30.40"
            let clean = LogRedactor.redact(sample)
            expect(!clean.contains("SuperSecretValue12345"), "secret key redacted")
            expect(!clean.contains("AKIAIOSFODNN7EXAMPLE"), "access key ID redacted")
            expect(!clean.contains("eyJhbGciOiJIUzI1NiJ9"), "bearer token redacted")
            expect(clean.contains("i-0123456789abcdef0"), "instance ID preserved")
            expect(clean.contains("10.20.30.40"), "private IP preserved")
        }

        // 5. TerminalLauncher quoting & script builders
        do {
            expectEqual(TerminalLauncher.shellQuote("simple-arg_1.2"), "simple-arg_1.2")
            expectEqual(TerminalLauncher.shellQuote("two words"), "'two words'")
            expectEqual(TerminalLauncher.shellQuote("it's $HOME; rm -rf /"), "'it'\\''s $HOME; rm -rf /'")
            expectEqual(TerminalLauncher.shellQuote(""), "''")

            expectEqual(TerminalLauncher.resolveEffectiveTerminal(.auto, iTermInstalled: true), .iterm)
            expectEqual(TerminalLauncher.resolveEffectiveTerminal(.auto, iTermInstalled: false), .terminal)
            expectEqual(TerminalLauncher.resolveEffectiveTerminal(.ghostty, iTermInstalled: true), .ghostty)

            let cli = ResolvedCLI(executablePath: "/opt/ssmbox/bin/ssmbox", prefixArgs: [], workingDirectory: nil)
            let cmd = TerminalLauncher.buildShellCommand(cli: cli, args: ["connect", "i-001", "--profile", "prod"])
            expectEqual(cmd, "/opt/ssmbox/bin/ssmbox connect i-001 --profile prod")

            let itermScript = TerminalLauncher.buildITermScript(command: cmd)
            expect(itermScript.contains("tell application \"iTerm\""), "iTerm AppleScript targets iTerm")
            expect(itermScript.contains("create window with default profile"), "creates new iTerm window")

            let termScript = TerminalLauncher.buildTerminalAppScript(command: cmd)
            expect(termScript.contains("tell application \"Terminal\""), "Terminal AppleScript targets Terminal")

            let custom = TerminalLauncher.buildCustomShellCommand(
                template: "open -na Ghostty --args -e sh -lc {cmd}",
                command: cmd
            )
            expect(custom.contains("open -na Ghostty --args -e sh -lc '/opt/ssmbox/bin/ssmbox connect i-001 --profile prod'"), "custom template substitutes {cmd}")
        }

        // 6. MenuBarIconRenderer & ProcessRunner.trimLogPreservingLines
        do {
            expectEqual(MenuBarIconRenderer.formattedTitle(style: .iconOnly, activeTunnels: 2, activeSessions: 1, isRefreshing: false), "")
            expectEqual(MenuBarIconRenderer.formattedTitle(style: .iconAndCounts, activeTunnels: 2, activeSessions: 1, isRefreshing: false), " 2T·1S")
            expectEqual(MenuBarIconRenderer.formattedTitle(style: .iconAndCounts, activeTunnels: 2, activeSessions: 0, isRefreshing: false), " 2T")
            expectEqual(MenuBarIconRenderer.formattedTitle(style: .iconAndCounts, activeTunnels: 0, activeSessions: 3, isRefreshing: false), " 3S")
            expectEqual(MenuBarIconRenderer.formattedTitle(style: .iconAndCounts, activeTunnels: 0, activeSessions: 0, isRefreshing: false), "")

            for st in [MenuBarVisualState.normal, .activeWork, .refreshing, .warning, .error] {
                let img = MenuBarIconRenderer.renderIcon(state: st)
                expect(img.size.width > 0 && img.size.height > 0, "icon rendered for \(st)")
            }

            let trimmed = ProcessRunner.trimLogPreservingLines("line1\nline2\nline3\nline4\n", maxBytes: 14)
            expectEqual(trimmed, "line3\nline4\n")

            let homePath = (NSHomeDirectory() as NSString).appendingPathComponent(".config/ssmbox/config.yaml")
            expectEqual(ConfigManager.abbreviateHomePath(homePath), "~/.config/ssmbox/config.yaml")
        }

        if failures > 0 {
            fputs("\n\(failures) of \(checks) SsmboxApp unit checks FAILED.\n", stderr)
            exit(1)
        }
        print("All \(checks) SsmboxApp unit checks passed.")
    }
}
