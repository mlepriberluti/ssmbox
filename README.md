# ssmbox

An interactive and scriptable AWS Systems Manager (SSM) CLI for multi-account shells, tiled terminal grids, fleet commands, port forwarding, file transfers, and Parameter Store.

> **A quick note up front:** There are many mature, widely used tools in this space — the official [AWS CLI Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html), [gossm](https://github.com/gjbae1212/gossm), [aws-ssm-tools (`ssm-session`)](https://github.com/mludvig/aws-ssm-tools), [ssmctl](https://github.com/rhysmcneill/ssmctl), and [e1s](https://github.com/keisku/e1s). `ssmbox` is not trying to replace them or claim to be the best option. It is an opinionated CLI I built for my own multi-account AWS workflow and decided to share in case it happens to fit yours too.

## What it does

`ssmbox` indexes running EC2 instances across your configured AWS profiles and regions into a fast local cache, then gives you both an interactive terminal menu and pipe-friendly subcommands for day-to-day SSM work:

- **Interactive SSM shells:** Direct `boto3` `StartSession` + `session-manager-plugin` (no bastion, no SSH keys), with signal hygiene and optional Linux anti-`TMOUT` + idle PTY keepalive.
- **Multi-pane tiled grids:** Open multiple servers (or N shells to one server) tiled in a new isolated iTerm2 window, `tmux`, Terminal.app, or Windows Terminal.
- **Fleet search & filtering:** Comma-separated OR queries with live AWS fallback per missing term, ANDed `--tag KEY[=VALUE]` and `--platform linux|windows` filters, inline `tag:`/`os:` tokens, and `--output json`.
- **Hardened fleet commands (`run`):** Run one-shot shell or PowerShell commands across 1 or hundreds of hosts, with offline-agent skipping, 24k-char truncation warnings, `executionTimeout` + auto-cancel, exit-code propagation, and `--concurrency`.
- **Port & remote-host forwarding (`forward`):** Forward local ports to the instance or through it to private endpoints (RDS, Redis, etc.), with saved presets.
- **File transfers (`cp`):** In-band SSM base64 (zero S3/SSH, small files), direct ephemeral loopback SSM-SSH `scp` (Linux, with `/tmp` root-staging fallback), and S3 staging (Linux + Windows).
- **Quick RDP (Windows) & Quick SFTP (Linux):** One-click GUI access with temporary credentials/keys and automatic teardown on exit.
- **Extras:** SSM Parameter Store CRUD (`param`), active SSM session viewer/terminator (`sessions`), Security Group rule & prefix-list resolver, dynamic tab completion, CSV/JSON/optional Excel inventory export, and `doctor` diagnostics.

## Terminal previews

*(Rendered with 100% synthetic example accounts and EC2 instances.)*

<p align="center">
  <img src="docs/screenshots/lookup-and-card.png" alt="ssmbox lookup table and instance profile card" width="820" />
</p>

<details>
<summary>More previews (Fleet command &amp; Doctor diagnostics)</summary>
<br />
<p align="center">
  <img src="docs/screenshots/doctor-and-sessions.png" alt="ssmbox doctor diagnostics and active SSM sessions" width="820" />
</p>
</details>

## Install

Requires **Python 3.10+** and AWS's [`session-manager-plugin`](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html) on `PATH` for interactive shells, port forwarding, and SSM-SSH transfers. AWS CLI v2 is optional (used for automatic `aws sso login` and grid fallback).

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

## Quick start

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
| `ssmbox param get\|list\|put\|delete ...` | Read, list, create/update, or delete SSM Parameter Store entries |
| `ssmbox sessions [list \| terminate <id>]` | Inspect or terminate active AWS SSM sessions across accounts/regions |
| `ssmbox fav` | Quick-connect to your first saved favorite |
| `ssmbox cache refresh\|status\|clear` | Rebuild, inspect, or clear the local EC2 instance cache |
| `ssmbox export --format csv\|json\|xlsx [--output-file PATH]` | Export cached inventory (`xlsx` requires optional `[excel]` extra) |
| `ssmbox init` | Create or customize `~/.config/ssmbox/config.yaml` |
| `ssmbox doctor [-o json]` | Check Python, dependencies, plugin, config, permissions, cache, and TLS |
| `ssmbox completion bash\|zsh\|fish\|powershell` | Print dynamic tab-completion script (zero AWS latency) |
| `ssmbox docs [topic]` | Print built-in guide & copy-paste examples for every feature |

> **Legacy flag aliases:** Flat flags (`--connect`, `--run`, `--lookup`, `--grid`, `--forward`, `--cp`, `--param`, `--sessions`, `--terminate-session`, `--fav`, `--refresh-cache`, `--export-excel`, `--doctor`, `--completion`, `--docs`) are also accepted for muscle memory.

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
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

.venv/bin/ruff check .
.venv/bin/mypy ssmbox --ignore-missing-imports
.venv/bin/pytest --cov=ssmbox --cov-report=term-missing
```

The test suite is fully hermetic (isolating `HOME`, `XDG_CONFIG_HOME`, `SSMBOX_HOME`, `SSMBOX_CONFIG`, and `AWS_*` with zero live AWS calls) and includes scale tests covering 300–450+ EC2 instances, duplicate `Name` tags, missing tags, special characters, chunked API limits, and throttling/partial failures.

## License

[MIT](LICENSE)
