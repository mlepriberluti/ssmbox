# Changelog

All notable changes to `ssmbox` will be documented here.

## [0.1.0] - 2026-12-30

### Added
- Standalone Python CLI (`ssmbox`) installable via `uv tool install` and `pipx install`, supporting both subcommands (`connect`, `grid`, `lookup`, `run`, `forward`, `cp`, `rdp`, `sftp`, `param`, `sessions`, `fav`, `favorite`, `preset`, `state`, `cache`, `export`, `init`, `doctor`, `completion`, `docs`) and legacy `--flag` aliases, plus `--non-interactive` for background automation.
- Native macOS 13+ universal (`arm64` + `x86_64`) Swift/SwiftUI menu-bar app (`Ssmbox.app`) built with Command Line Tools only (no Xcode required), featuring instant fuzzy search across 2,000+ cached hosts, pinned favorites/recents, Profile/OS filters, multi-select Grid launcher, managed local port-forwarding tunnels, live AWS SSM session management, a Parameter Store viewer with masked `SecureString` values, configurable terminal launcher (iTerm2, Terminal.app, Ghostty, Warp, WezTerm, Kitty, or custom template), Doctor/Logs/Settings/Setup windows, LaunchAgent installer, and DMG packager.
- Dynamic XDG/home paths (`~/.config/ssmbox/config.yaml`, `~/.ssmbox/`) with `SSMBOX_CONFIG`, `SSMBOX_HOME`, `SSMBOX_CACHE_DIR`, and `--config` overrides, atomic `0600` file writes, and `0700` directory permissions.
- Interactive SSM shell sessions via direct `boto3` `StartSession` + `session-manager-plugin`, signal hygiene, and optional Linux anti-`TMOUT` + PTY idle keepalive.
- Multi-terminal tiled grids (isolated iTerm2 window, `tmux`, Terminal.app, Windows Terminal) with grid history.
- Multi-account/multi-region EC2 instance cache with TTL, adaptive retries, partial-failure preservation, structured `--tag` / `--platform` filtering, and large-fleet (300–500+ instances) picker caps and chunked API calls.
- Hardened single- and multi-instance SSM Run Command (`run`), port & remote-host forwarding (`forward`) with saved presets, multi-transport file transfer (`cp`: in-band SSM base64, ephemeral SSM-SSH `scp`, and S3 staging), Quick RDP (Windows), Quick SFTP (Linux), SSM Parameter Store CRUD (`param`), active SSM session viewer/terminator (`sessions`), and Security Group resolver.
- Optional `[excel]` extra (`xlsxwriter`) for `.xlsx` inventory export alongside built-in CSV and JSON export (`export`).
- `ssmbox doctor` diagnostics (text & JSON), `ssmbox init` setup wizard, custom CA bundle merging with fail-closed TLS verification, redacted `--debug` HTTP logging, dynamic shell tab completion, and built-in `ssmbox docs`.
