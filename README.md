# ssmbox

A cross-platform interactive and scriptable AWS Systems Manager (SSM) CLI (macOS, Linux, Windows) with an optional macOS menu-bar app, for multi-account shells, tiled terminal grids, fleet commands, port forwarding, file transfers, and Parameter Store.

> **A quick note up front:** There are many mature, widely used tools in this space — the official [AWS CLI Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html), [gossm](https://github.com/gjbae1212/gossm), [aws-ssm-tools (`ssm-session`)](https://github.com/mludvig/aws-ssm-tools), [ssmctl](https://github.com/rhysmcneill/ssmctl), and [e1s](https://github.com/keisku/e1s). `ssmbox` is not trying to replace them or claim to be the best option. It is an opinionated tool I built for my own multi-account AWS workflow and decided to share in case it happens to fit yours too.

## What it does

`ssmbox` indexes running EC2 instances across your configured AWS profiles and regions into a fast local cache, and is split cleanly into two independent pieces:

- **`ssmbox` (Cross-platform Python CLI — Windows, Linux, macOS):** Standalone pure-Python package holding all AWS logic, caching, TLS handling, interactive menus, and pipe-friendly subcommands. Installing the CLI installs **only** the Python CLI with zero macOS or GUI dependencies.
- **`Ssmbox.app` (Optional — macOS 13+ menu-bar app):** An entirely optional native Swift/SwiftUI companion wrapper around the CLI, distributed separately as a `.dmg` (or built from source on macOS). You never need it to use `ssmbox`, and it is not included in the Python package.

Core capabilities:

- **Interactive SSM shells:** Direct `boto3` `StartSession` + `session-manager-plugin` (no bastion, no SSH keys), with signal hygiene and optional Linux anti-`TMOUT` + idle PTY keepalive.
- **Multi-pane tiled grids:** Open multiple servers (or N shells to one server) tiled in a new isolated iTerm2 window, `tmux`, Terminal.app, or Windows Terminal.
- **Fleet search & filtering:** Comma-separated OR queries with live AWS fallback per missing term, ANDed `--tag KEY[=VALUE]` and `--platform linux|windows` filters, inline `tag:`/`os:` tokens, and `--output json`.
- **Hardened fleet commands (`run`):** Run one-shot shell or PowerShell commands across 1 or hundreds of hosts, with offline-agent skipping, 24k-char truncation warnings, `executionTimeout` + auto-cancel, exit-code propagation, and `--concurrency`.
- **Port & remote-host forwarding (`forward`):** Forward local ports to the instance or through it to private endpoints (RDS, Redis, etc.), with saved presets and managed background tunnels in `Ssmbox.app`.
- **File transfers (`cp`):** In-band SSM base64 (zero S3/SSH, small files), direct ephemeral loopback SSM-SSH `scp` (Linux, with `/tmp` root-staging fallback), and S3 staging (Linux + Windows).
- **Quick RDP (Windows) & Quick SFTP (Linux):** One-click GUI access with temporary credentials/keys and automatic teardown on exit.
- **Extras:** SSM Parameter Store CRUD (`param`), active SSM session viewer/terminator (`sessions`), Security Group rule & prefix-list resolver, dynamic tab completion, CSV/JSON/optional Excel inventory export, and `doctor` diagnostics.

## Screenshots

*(Rendered with 100% synthetic example accounts and EC2 instances.)*

<p align="center">
  <img src="docs/screenshots/app-popover.png" alt="Ssmbox macOS menu-bar popover" width="440" />
</p>

<details>
<summary>More screenshots (Sessions &amp; Tunnels, Parameter Store, and CLI terminal previews)</summary>
<br />
<p align="center">
  <img src="docs/screenshots/app-sessions-tunnels.png" alt="Ssmbox Sessions and Local Tunnels window" width="740" />
</p>
<p align="center">
  <img src="docs/screenshots/app-params.png" alt="Ssmbox Parameter Store browser" width="720" />
</p>
<p align="center">
  <img src="docs/screenshots/lookup-and-card.png" alt="ssmbox lookup table and instance profile card" width="820" />
</p>
<p align="center">
  <img src="docs/screenshots/doctor-and-sessions.png" alt="ssmbox doctor diagnostics and active SSM sessions" width="820" />
</p>
</details>

## Install the CLI (Windows, Linux, macOS)

Requires **Python 3.10+** and AWS's [`session-manager-plugin`](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html) on `PATH` for interactive shells, port forwarding, and SSM-SSH transfers. AWS CLI v2 is optional (used for automatic `aws sso login` and grid fallback). Installing the CLI is standalone and does **not** install the macOS menu-bar app.

```bash
# With uv (recommended)
uv tool install git+https://github.com/mlepriberluti/ssmbox

# With optional Excel (.xlsx) export support
uv tool install --with xlsxwriter git+https://github.com/mlepriberluti/ssmbox

# Or with pipx
pipx install git+https://github.com/mlepriberluti/ssmbox
# pipx install "ssmbox[excel] @ git+https://github.com/mlepriberluti/ssmbox"

# Or from a local clone in a virtualenv
git clone https://github.com/mlepriberluti/ssmbox.git
cd ssmbox
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

## Quick start (CLI)

### 1. Initialize configuration (optional — works zero-config with `~/.aws`)

```bash
# Interactive setup wizard (discovers profiles from ~/.aws)
ssmbox init

# Or non-interactive
ssmbox init --profiles dev,staging --regions us-east-1,eu-west-1

# Or copy the example manually to ~/.config/ssmbox/config.yaml
cp config.yaml.example ~/.config/ssmbox/config.yaml
```

### 2. Verify environment and build the local instance cache

```bash
ssmbox doctor
ssmbox cache refresh
```

### 3. Connect, search, or automate

```bash
# Interactive menu
ssmbox

# Quick shell into a cached server
ssmbox connect dev-web-01

# Filter by tags & platform as JSON
ssmbox lookup "" --tag Environment=prod --platform linux -o json

# Run a one-shot command across matching hosts
ssmbox run "worker" --concurrency 10 -- uptime

# Forward a private RDS endpoint through a jump host
ssmbox forward dev-web-01 --local 15432 --remote db.internal:5432

# Copy a config file without S3 or SSH
ssmbox cp ./app.conf dev-web-01:/etc/app/app.conf --via inband

# Fetch a decrypted SecureString straight into a variable
export DB_PASS="$(ssmbox param get /myapp/prod/DB_PASSWORD)"
```

## Optional macOS Menu-Bar App (`Ssmbox.app`)

`Ssmbox.app` is completely optional — skip this section if you are on Windows or Linux, or prefer using the CLI directly. It requires **macOS 13.0+** and the `ssmbox` CLI installed (e.g. via `uv tool` or `pipx` in `~/.local/bin/ssmbox`, Homebrew, or a custom binary path in Settings).

Download the universal `.dmg` from GitHub Releases (when tagged) or build locally from source with Command Line Tools only (no full Xcode needed):

```bash
./macos/build.sh
open macos/Ssmbox.app
```

To package a drag-to-Applications `.dmg`:

```bash
./macos/package_dmg.sh
```

To start Ssmbox at login (also toggleable inside **Settings → General**):

```bash
./macos/install_launch_agent.sh
# Remove with:
./macos/install_launch_agent.sh --uninstall
```

### Key features in `Ssmbox.app`

- **Instant fleet popover:** Fuzzy-search across 2,000+ cached instances by name, ID, private IP, profile, region, or tag; filter by Profile, OS (`Linux`/`Windows`), `★ Favs`, or `Recent`; click **Shell** or open the `•••` menu for **Quick RDP**, **Quick SFTP**, **2×/4×/6× Grid**, **Port Forward**, or **Copy IP / Instance ID / SSM Command**.
- **Multi-select Grid mode:** Switch to the **Grid** tab to check multiple hosts (or pick one host + pane count) and launch a tiled terminal grid in one click.
- **Managed local tunnels & live AWS sessions:** Start saved presets or custom local/remote port forwards directly from the menu bar, see active tunnels with one-click copy/stop, and inspect or terminate live AWS SSM sessions across accounts. Quitting `Ssmbox.app` cleanly terminates all managed local tunnel process trees.
- **Terminal picker:** Defaults to **Auto** (iTerm2 if installed, else Terminal.app) and supports **iTerm2**, **Terminal.app**, **Ghostty**, **Warp**, **WezTerm**, **Kitty**, or a custom command template (`{cmd}`).
- **Parameter Store browser:** Query parameters by profile, region, and path prefix; `SecureString` values stay masked until explicitly revealed.
- **Right-click quick menu:** Fast access to pinned favorites, recent hosts, stopping all active tunnels, refreshing cache, and opening Doctor / Logs / Settings.

### Honest caveats about macOS signing & permissions

Builds default to ad-hoc signing (`codesign -s -`), since this personal project does not ship with an Apple Developer ID:

- **Gatekeeper:** Opening a downloaded `.dmg` on another Mac may require clearing quarantine (`xattr -dr com.apple.quarantine /Applications/Ssmbox.app`).
- **Automation permission:** Launching shells in iTerm2 or Terminal.app uses Apple Events (`osascript`). macOS will prompt once to allow `Ssmbox.app` to control your terminal app. If you have a local Keychain certificate or Developer ID, build with `CODESIGN_IDENTITY="Your Identity" ./macos/build.sh` so permissions persist across rebuilds.
- **Launch at Login:** Uses a standard user `LaunchAgent` plist (`~/Library/LaunchAgents/io.github.mlepriberluti.ssmbox.plist`) rather than `SMAppService` (which requires a Developer ID).

## CLI commands

| Command | Description |
|---|---|
| `ssmbox` | Launch the interactive terminal menu |
| `ssmbox connect <target>` | Quick-connect an interactive SSM shell (skips menus) |
| `ssmbox grid <terms> [--count N]` | Open tiled SSM shells across matched hosts (or `N` panes to one host) |
| `ssmbox lookup [query] [--tag K=V] [--platform linux\|windows] [-o json]` | Search cached fleet with live AWS fallback |
| `ssmbox run [target] [--concurrency N] [-t 5m] -- <cmd>` | Execute a one-shot shell/PowerShell command on 1 or many instances |
| `ssmbox forward <target> (--local N --remote M\|host:M \| --preset NAME)` | Start local or remote-host SSM port forwarding |
| `ssmbox cp <src> <dst> [--via auto\|inband\|ssh\|s3]` | Copy files to/from Linux or Windows instances |
| `ssmbox rdp <target>` / `ssmbox sftp <target>` | Launch Quick RDP (Windows) or Quick SFTP (Linux) directly |
| `ssmbox param get\|list\|put\|delete ...` | Read, list, create/update, or delete SSM Parameter Store entries |
| `ssmbox sessions [list \| terminate <id>]` | Inspect or terminate active AWS SSM sessions across accounts/regions |
| `ssmbox fav` / `ssmbox favorite list\|add\|remove` | Quick-connect to your first favorite or manage saved favorites |
| `ssmbox preset list\|add\|remove` | Manage saved port-forwarding presets |
| `ssmbox state [--include-instances] [-o json]` | Emit a zero-AWS local state snapshot (config, cache, favorites, presets) |
| `ssmbox cache refresh\|status\|clear` | Rebuild, inspect, or clear the local EC2 instance cache |
| `ssmbox export --format csv\|json\|xlsx [--output-file PATH]` | Export cached inventory (`xlsx` requires optional `[excel]` extra) |
| `ssmbox init` | Create or customize `~/.config/ssmbox/config.yaml` |
| `ssmbox doctor [-o json]` | Check Python, dependencies, plugin, config, permissions, cache, and TLS |
| `ssmbox completion bash\|zsh\|fish\|powershell` | Print dynamic tab-completion script (zero AWS latency) |
| `ssmbox docs [topic]` | Print built-in guide & copy-paste examples for every feature |

> **Legacy flag aliases & automation:** Flat flags (`--connect`, `--run`, `--lookup`, `--grid`, `--forward`, `--cp`, `--param`, `--sessions`, `--terminate-session`, `--fav`, `--refresh-cache`, `--export-excel`, `--doctor`, `--completion`, `--docs`) are also accepted for muscle memory. Pass `--non-interactive` in scripts or background jobs to disable automatic browser `aws sso login` prompts and progress bars.

### Shell tab completion

Dynamic completion pulls cached server names, profiles, regions, and port presets straight from local files:

```bash
# Zsh
source <(ssmbox completion zsh)

# Bash
source <(ssmbox completion bash)

# Fish
ssmbox completion fish > ~/.config/fish/completions/ssmbox.fish
```

### Environment variables & paths

| Variable | Default | Purpose |
|---|---|---|
| `SSMBOX_CONFIG` | `~/.config/ssmbox/config.yaml` (honours `XDG_CONFIG_HOME`) | Override config file path (also `--config PATH`) |
| `SSMBOX_HOME` | `~/.ssmbox` | Runtime state directory (history, favorites, presets, audit log, CA bundle cache) |
| `SSMBOX_CACHE_DIR` | `$SSMBOX_HOME` | Override location of `instance_cache.json` |
| `AWS_CA_BUNDLE` | — | Custom corporate/proxy root CA PEM (also `ca_bundle:` in `config.yaml` or `--ca-bundle`) |

### Corporate TLS proxies

Behind a TLS-inspecting proxy, point `ca_bundle:` in `config.yaml`, `AWS_CA_BUNDLE`, or `--ca-bundle /path/to/ca.pem` at your root CA. `ssmbox` merges it atomically (`0600`) with standard `certifi` roots so both intercepted and direct AWS endpoints verify cleanly, and fails closed if verification is disabled. Pass `--no-ca-bundle` to ignore any configured bundle.

### Honest caveats

- **Quick RDP / Quick SFTP:** These interactive helpers temporarily create a unique local admin user (Windows) or start an ephemeral loopback `sshd` / append a restricted auto-expiring SSH key (Linux) via SSM and clean up on exit. If your organization restricts `AWS-RunShellScript` / `AWS-RunPowerShellScript` or forbids ephemeral local accounts/daemons, stick to standard SSM shell / port forwarding.
- **In-band file transfers:** Because SSM `SendCommand` has inline payload limits, `--via inband` is capped at ~2 MB for uploads and ~18 KB raw for downloads. Use `--via ssh` (Linux) or `--via s3` for larger files.

## Development & tests

```bash
# Python CLI
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/ruff check .
.venv/bin/mypy ssmbox --ignore-missing-imports
.venv/bin/pytest --cov=ssmbox --cov-report=term-missing

# macOS menu-bar app (macOS 13+ with Command Line Tools)
./macos/build.sh
./macos/Tests/run_tests.sh
```

The Python test suite is fully hermetic (isolating `HOME`, `XDG_CONFIG_HOME`, `SSMBOX_HOME`, `SSMBOX_CONFIG`, and `AWS_*` with zero live AWS calls) and includes scale tests covering 300–450+ EC2 instances, duplicate `Name` tags, missing tags, special characters, chunked API limits, and throttling/partial failures. The macOS Swift test suite runs both unit tests and headless AppKit/SwiftUI layout tests at 2,500-host scale.

## License

[MIT](LICENSE)
