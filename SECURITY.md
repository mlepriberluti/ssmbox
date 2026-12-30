# Security Policy

## Reporting a Vulnerability

If you discover a security issue in `ssmbox`, please report it privately using GitHub's **Private Vulnerability Reporting** ("Report a vulnerability" under the repository's **Security** tab) rather than opening a public issue.

## What `ssmbox` writes to disk

| Path | Contents | Permissions |
|---|---|---|
| `~/.config/ssmbox/config.yaml` | Configured profiles, regions, S3 staging buckets, shell/grid preferences | `0600` (atomic) |
| `~/.ssmbox/instance_cache.json` | Cached EC2 instance metadata (names, IDs, private IPs, tags) | `0600` (atomic) |
| `~/.ssmbox/last_session.json` | Recent connection history | `0600` (atomic) |
| `~/.ssmbox/favorites.json` | Saved favorite instances | `0600` (atomic) |
| `~/.ssmbox/port_presets.json` | Saved port-forwarding presets | `0600` (atomic) |
| `~/.ssmbox/search_history.json` | Interactive search history | `0600` (atomic) |
| `~/.ssmbox/grid_history.json` | Recent multi-terminal grid definitions | `0600` (atomic) |
| `~/.ssmbox/connection_log.csv` | Local connection & command audit log | `0600` |
| `~/.ssmbox/ca-bundle.pem` | Merged `certifi` + custom CA bundle (only when a custom CA is configured) | `0600` (atomic) |
| `$TMPDIR/ssmbox_rdp_*.rdp` | Temporary RDP launch file (deleted on session exit) | `0600` |

Containing config and state directories (`~/.config/ssmbox`, `~/.ssmbox`) are created and tightened to `0700` on POSIX. JSON and YAML files are written via atomic temp-file replacement (`0600` applied before `os.replace`) so there is no world-readable window during updates.

Run `ssmbox doctor` to verify file permissions and TLS posture locally.

## Debug log redaction

When `--debug` / `-d` is passed, `ssmbox` prints AWS SDK HTTP request/response diagnostics to `stderr` after replacing sensitive headers (`Authorization`, `X-Amz-Security-Token`, `Cookie`, `Set-Cookie`, `Proxy-Authorization`) with `[REDACTED]`. Always review debug output before pasting it into bug reports.

## TLS verification

`ssmbox` fails closed on TLS verification:

- `urllib3`'s `InsecureRequestWarning` is promoted to an exception (`ssmbox/tls.py`).
- Custom corporate/proxy CA bundles are merged with standard public roots (`certifi`) rather than disabling verification.

## Ephemeral access helpers (Quick RDP & Quick SFTP)

- **Quick RDP (Windows):** Creates a unique per-session local administrator (`ssmbox-rdp-<hex>`) with a random 16-character password and deletes the user and temporary `.rdp` file inside a `finally` block on exit.
- **Quick SFTP / SSM-SSH (Linux):** Defaults to an ephemeral loopback-only `sshd` bound to `127.0.0.1` with a freshly generated `ed25519` key (`restrict,expiry-time=...` when supported by target OpenSSH) and an automatic TTL teardown safety net, leaving `/etc/ssh/sshd_config` untouched.

## macOS Menu-Bar App (`Ssmbox.app`)

- **Thin CLI wrapper:** `Ssmbox.app` delegates all AWS API calls and local config/state writes to the `ssmbox` CLI using `--non-interactive` and structured `-o json` output.
- **Redacted in-memory logs:** Execution logs shown in the Logs window pass through `LogRedactor`, stripping AWS access keys, secret keys, session tokens, Bearer headers, PEM blocks, and long token blobs before display or export.
- **Masked secrets:** Parameter Store `SecureString` values stay masked (`••••••`) in the UI until the user clicks **Reveal** and are never written to app logs.
- **Tunnel cleanup:** Local port-forwarding processes spawned by `TunnelManager` are torn down via recursive process-tree termination (`SIGTERM`, escalating to `SIGKILL`) when stopped or when `Ssmbox.app` quits, preventing orphaned `session-manager-plugin` listeners on `localhost`.
- **Optional LaunchAgent:** Enabling Launch at Login writes a user plist to `~/Library/LaunchAgents/io.github.mlepriberluti.ssmbox.plist` and logs stdout/stderr under `~/Library/Logs/Ssmbox/`.
- **Warp ephemeral launcher scripts:** When Warp is selected as the terminal app, Ssmbox creates a `0700` temporary `.command` script that immediately deletes itself before `exec`-ing `ssmbox`.
