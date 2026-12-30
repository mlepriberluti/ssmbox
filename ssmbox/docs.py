"""Built-in documentation and copy-paste examples for every ssmbox workflow.

Accessible from the CLI (``ssmbox docs [TOPIC]`` or legacy ``--docs`` / ``--examples``)
without requiring AWS credentials or ``session-manager-plugin``, and from the Main Menu.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import questionary
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from ssmbox.constants import GO_BACK, console
from ssmbox.helpers import prompt_go_back


@dataclass(frozen=True)
class DocSection:
    slug: str
    title: str
    summary: str
    notes: tuple[str, ...]
    examples: tuple[tuple[str, str], ...]


DOC_SECTIONS: tuple[DocSection, ...] = (
    DocSection(
        slug="connect",
        title="Interactive Shell & Quick Connect",
        summary=(
            "Open an interactive SSM shell via direct boto3 StartSession + session-manager-plugin "
            "(no bastion, no SSH keys). On Linux, automatically injects anti-TMOUT protection "
            "(including sudo/su), idle keepalives, optional auto-sudo, and signal hygiene."
        ),
        notes=(
            "Target matching searches Name tag, Instance ID, Private IP, and tag values across all configured profiles & regions.",
            "Configure shell keepalive interval and auto-sudo under Main Menu → Settings → Shell & keepalive.",
            "Legacy flag alias `--connect <target>` works identically to `ssmbox connect <target>`.",
        ),
        examples=(
            ("Launch full interactive menu", "ssmbox"),
            ("Quick-connect straight into a server (skips menus)", "ssmbox connect web-01"),
            ("Disambiguate a server by profile, region, or tag", "ssmbox connect api -p prod --tag Environment=prod"),
            ("Connect directly to your first saved favorite", "ssmbox fav"),
            ("Connect by exact EC2 instance ID", "ssmbox connect i-0123456789abcdef0"),
        ),
    ),
    DocSection(
        slug="grid",
        title="Multi-Server & Multi-Terminal Tiled Grids",
        summary=(
            "Open tiled SSM shell panes in one window across iTerm2 (new isolated window so broadcast "
            "cannot leak), tmux, Terminal.app, or Windows Terminal (wt.exe)."
        ),
        notes=(
            "Comma-separated terms open one pane per matched server (pre-ticked picker if any term is ambiguous).",
            "A single matched server opens N terminals to that host (default 4, configurable in Settings → Grid).",
            "Your most recent grid can be reopened in one click from the Main Menu.",
        ),
        examples=(
            ("Open a tiled grid across multiple servers", 'ssmbox grid "web-01, api-01, worker-01"'),
            ("Open 4 terminals to a single server", "ssmbox grid web-01 --count 4"),
            ("Open a grid for all prod Linux web servers", 'ssmbox grid "" --tag Environment=prod --platform linux'),
        ),
    ),
    DocSection(
        slug="lookup",
        title="Search, Structured Filtering, Cache & Export",
        summary=(
            "Search your cached multi-account/multi-region EC2 fleet instantaneously with live AWS fallback "
            "per missing term, structured AND tag/platform filters, JSON output, and CSV/JSON/Excel export."
        ),
        notes=(
            "Repeatable --tag KEY=VALUE does exact case-sensitive matching (ANDed); --tag KEY matches any host with that tag key.",
            "Inside interactive search prompts you can also type inline tokens like: web, tag:Environment=prod, os:linux",
            "Excel export requires the optional `[excel]` extra (`xlsxwriter`).",
        ),
        examples=(
            ("Look up servers by substring (comma-separated OR)", 'ssmbox lookup "web-01, api-01"'),
            ("Filter by exact EC2 tags (AND) and OS platform", 'ssmbox lookup "" --tag Environment=prod --tag Role=app --platform linux'),
            ("Check instances carrying a specific tag key", 'ssmbox lookup "" --tag BackupPolicy'),
            ("Emit pure JSON for jq / shell scripts", 'ssmbox lookup web -o json | jq -r \'.[] | "\\(.name) \\(.ip) \\(.agent_version)"\''),
            ("Rebuild the local multi-account instance cache", "ssmbox cache refresh"),
            ("Export the cached inventory to CSV or Excel", "ssmbox export --format csv --output-file ./inventory.csv"),
        ),
    ),
    DocSection(
        slug="run",
        title="Ad-Hoc & Fleet Remote Commands (run)",
        summary=(
            "Execute one-shot shell (Linux) or PowerShell (Windows) commands via SSM Run Command "
            "without opening a session. Streams prefixed output in fleet mode, propagates exit codes, "
            "warns on SSM's 24,000-char output truncation, enforces executionTimeout + auto-cancel, "
            "and skips offline SSM agents automatically."
        ),
        notes=(
            "Always separate the remote command with `--` so flags like `-h` or `-l` pass through untouched.",
            "Wrap pipelines or `&&` chains in quotes as a single argument after `--`.",
            "In --output json or single-host mode, status banners go to stderr so stdout stays pipe-clean.",
        ),
        examples=(
            ("Check disk usage on a single Linux host", "ssmbox run web-01 -- df -h /"),
            ("Run a piped command on a single host", 'ssmbox run web-01 -- "ps aux | grep nginx"'),
            ("Run a PowerShell command on a Windows host", "ssmbox run win-app-01 -- Get-Service W3SVC"),
            ("Run across a filtered fleet in parallel (max 10 at once)", 'ssmbox run "" --tag Environment=prod --platform linux --concurrency 10 -- systemctl is-active nginx'),
            ("Run with a custom 5-minute timeout (auto-cancels on expiry)", "ssmbox run web-01 -t 5m -- /opt/app/migrate.sh"),
            ("Capture structured JSON results across multiple servers", 'ssmbox run "worker" -o json -- uptime | jq \'.[] | {name, exit_code, stdout}\''),
        ),
    ),
    DocSection(
        slug="forward",
        title="Port Forwarding & Remote Host Tunnels (forward)",
        summary=(
            "Forward a local port to a port on the instance itself (AWS-StartPortForwardingSession) "
            "or through the instance to a private remote host like RDS/Redis "
            "(AWS-StartPortForwardingSessionToRemoteHost), or reuse saved presets."
        ),
        notes=(
            "Bare integer --remote N targets localhost:N on the instance; --remote host:N tunnels to host:N from the instance.",
            "Press Ctrl-C to stop the tunnel and cleanly terminate the SSM session.",
        ),
        examples=(
            ("Forward local port 6379 to Redis on the instance", "ssmbox forward web-01 --local 6379 --remote 6379"),
            ("Tunnel local port 15432 to a private RDS Postgres endpoint", "ssmbox forward web-01 --local 15432 --remote db.internal:5432"),
            ("Start a tunnel using a saved port-forwarding preset", "ssmbox forward web-01 --preset staging-db"),
            ("Connect with local psql once the tunnel is open", "psql -h localhost -p 15432 -U postgres appdb"),
        ),
    ),
    DocSection(
        slug="cp",
        title="File Transfers: In-Band SSM, SSM-SSH, & S3 (cp)",
        summary=(
            "Copy files to or from Linux and Windows instances using <target>:<path> syntax "
            "(Windows local drive letters like C:\\Temp\\file.txt are handled cleanly). "
            "Supports zero-S3 in-band base64, direct SSM-SSH scp (Linux), and S3 staging (Linux + Windows)."
        ),
        notes=(
            "--via auto picks the fastest available transport (in-band for small/Windows files, SSM-SSH for Linux, S3 for large files).",
            "In-band SSM needs zero S3 bucket and zero sshd (limits: ~2 MB upload, ~18 KB raw download).",
            "S3 staging cleans up temp objects on success; pass --keep-staging to retain for inspection.",
        ),
        examples=(
            ("Upload a small config file with zero S3/SSH (Linux or Windows)", "ssmbox cp ./nginx.conf web-01:/etc/nginx/nginx.conf --via inband"),
            ("Upload to a Windows server from a Windows drive path", r"ssmbox cp C:\configs\app.ini win-app-01:C:\App\app.ini --via inband"),
            ("Download a file directly over ephemeral SSM-SSH (Linux, any size)", "ssmbox cp web-01:/var/log/app.log ./app.log --via ssh"),
            ("Upload a large archive via configured S3 bucket", "ssmbox cp ./dump.tar.gz web-01:/var/backups/dump.tar.gz --via s3"),
            ("Download via a custom S3 bucket/prefix and keep staging", "ssmbox cp web-01:/var/log/huge.log ./huge.log --via s3 --s3-bucket s3://example-bucket/staging --keep-staging"),
            ("Transfer and emit JSON metadata for automation", "ssmbox cp ./script.sh web-01:/tmp/script.sh -o json"),
        ),
    ),
    DocSection(
        slug="rdp-sftp",
        title="Quick RDP (Windows) & Quick SFTP (Linux)",
        summary="One-click GUI remote access from the interactive Server Menu with automatic setup and teardown.",
        notes=(
            "Quick RDP (Windows): creates a unique temporary local admin user via SSM, forwards 3389, writes a 0600 .rdp file, opens the RDP client, and deletes the user on exit.",
            "Quick SFTP (Linux): spawns an ephemeral loopback sshd (leaving /etc/ssh/sshd_config untouched) with an auto-expiring ed25519 key, forwards port, launches CLI sftp or a GUI client, and cleans up on exit.",
            "Quick SSH file transfer falls back to /tmp root staging when uploading to root-owned directories or downloading restricted logs.",
        ),
        examples=(
            ("Open interactive server menu to choose Quick RDP or Quick SFTP", "ssmbox"),
            ("Jump straight to a server's action menu via profile/region/search", "ssmbox -p staging -r us-east-1 --search win-app-01"),
        ),
    ),
    DocSection(
        slug="param",
        title="SSM Parameter Store (param)",
        summary=(
            "Read, browse, create, update, and delete AWS SSM Parameter Store entries across profiles "
            "and regions. SecureString values are decrypted automatically; `ssmbox param get` prints "
            "only the raw value to stdout for direct shell piping."
        ),
        notes=(
            "Also available interactively from Main Menu → Parameter Store (with clipboard copy, edit, and delete).",
            "Defaults to your configured default_profile and default_region unless -p/--profile or -r/--region is passed.",
        ),
        examples=(
            ("Fetch a decrypted SecureString straight into an env var", 'export DB_PASS="$(ssmbox param get /myapp/prod/DB_PASSWORD)"'),
            ("Get full parameter metadata as JSON", "ssmbox param get /myapp/prod/DB_PASSWORD -o json"),
            ("List all parameters recursively under a path", "ssmbox param list /myapp/ --recursive"),
            ("Create a new encrypted SecureString parameter", 'ssmbox param put /myapp/prod/API_KEY "example-secret" --param-type SecureString'),
            ("Update an existing parameter in place", 'ssmbox param put /myapp/prod/API_KEY "rotated-value" --param-type SecureString --overwrite'),
            ("Delete a parameter", "ssmbox param delete /myapp/prod/OLD_KEY"),
            ("Query a specific AWS profile and region", "ssmbox -p staging -r eu-west-1 param list /service/ --recursive"),
        ),
    ),
    DocSection(
        slug="sessions",
        title="Active SSM Sessions (sessions)",
        summary=(
            "Inspect all currently Active AWS SSM sessions across configured profiles and regions "
            "(enriched with cached instance names) and terminate stale or orphaned sessions."
        ),
        notes=(
            "Also available interactively from Main Menu → Active SSM sessions with multi-select termination.",
            "If -p and -r are omitted on `sessions terminate`, ssmbox locates the owning account/region automatically.",
        ),
        examples=(
            ("List active sessions across all configured accounts & regions", "ssmbox sessions"),
            ("Filter active sessions by profile or server name substring", "ssmbox sessions -p dev --search web-01"),
            ("Export active sessions as JSON", "ssmbox sessions -o json"),
            ("Terminate a specific session by ID", "ssmbox sessions terminate user-0123456789abcdef0"),
        ),
    ),
    DocSection(
        slug="completion",
        title="Shell Tab Completion, Doctor & Debugging",
        summary=(
            "Enable dynamic tab completion for subcommands, flags, cached server names, AWS profiles, "
            "regions, and port presets (zero AWS latency), run `ssmbox doctor`, or trace redacted AWS HTTP calls."
        ),
        notes=(
            "--debug / -d prints every AWS API request & status to stderr with Authorization and X-Amz-Security-Token redacted.",
            "Security Group deep inspection (resolving Prefix Lists and referenced SG instances) is available inside every Server Menu.",
        ),
        examples=(
            ("Run local environment & TLS diagnostics", "ssmbox doctor"),
            ("Create or customize ~/.config/ssmbox/config.yaml", "ssmbox init"),
            ("Load Zsh completion immediately", "source <(ssmbox completion zsh)"),
            ("Persist Bash completion", "echo 'source <(ssmbox completion bash)' >> ~/.bashrc"),
            ("Install Fish completion", "ssmbox completion fish > ~/.config/fish/completions/ssmbox.fish"),
            ("Load PowerShell completion", "ssmbox completion powershell | Out-String | Invoke-Expression"),
            ("Debug AWS API calls safely (auth tokens redacted)", "ssmbox --debug lookup web-01"),
        ),
    ),
)

DOC_TOPIC_MAP = {section.slug: section for section in DOC_SECTIONS}
DOC_TOPIC_SLUGS = tuple(section.slug for section in DOC_SECTIONS)


def get_doc_section(topic: str | None) -> DocSection | None:
    """Look up a documentation section by exact slug or unique prefix (case-insensitive)."""
    key = (topic or "").strip().lower()
    if not key:
        return None
    if key in DOC_TOPIC_MAP:
        return DOC_TOPIC_MAP[key]
    matches = [s for slug, s in DOC_TOPIC_MAP.items() if slug.startswith(key)]
    if len(matches) == 1:
        return matches[0]
    return None


def _render_section(section: DocSection, target_console: Any, cmd_prefix: str = "ssmbox") -> None:
    body = Table.grid(padding=(0, 1))
    body.add_row(Text(section.summary, style="white"))

    if section.notes:
        body.add_row(Text(""))
        for note in section.notes:
            body.add_row(Text(f"• {note}", style="dim"))

    if section.examples:
        body.add_row(Text(""))
        for idx, (desc, cmd) in enumerate(section.examples):
            rendered_cmd = cmd.replace("ssmbox", cmd_prefix) if cmd_prefix != "ssmbox" else cmd
            body.add_row(Text(f"# {desc}", style="cyan"))
            body.add_row(Text(f"  {rendered_cmd}", style="bold green"))
            if idx < len(section.examples) - 1:
                body.add_row(Text(""))

    target_console.print(
        Panel(
            body,
            title=f"[bold cyan]{section.title}[/] [dim](ssmbox docs {section.slug})[/]",
            border_style="cyan",
            padding=(1, 2),
        )
    )


def print_topics_table(target_console: Any = None) -> None:
    """Render a compact index of all documentation topics."""
    out = target_console or console
    tbl = Table(title="ssmbox Documentation Topics", show_lines=False, pad_edge=True, box=None)
    tbl.add_column("Topic", style="bold green", width=14)
    tbl.add_column("Title", style="cyan")
    tbl.add_column("Overview", style="dim")
    for section in DOC_SECTIONS:
        first_sentence = section.summary.split(". ")[0].rstrip(".") + "."
        tbl.add_row(section.slug, section.title, first_sentence)
    out.print()
    out.print(tbl)
    out.print("\n[dim]Run [bold]ssmbox docs <topic>[/] for one section, or [bold]ssmbox docs[/] for the full guide.[/]")


def print_documentation(
    topic: str | None = None,
    target_console: Any = None,
    cmd_prefix: str = "ssmbox",
) -> bool:
    """Print full documentation or a specific topic. Returns True on success."""
    out = target_console or console
    raw = (topic or "").strip().lower()

    if raw in ("list", "topics", "index"):
        print_topics_table(target_console=out)
        return True

    if raw in ("", "all"):
        out.print()
        out.print(
            Panel(
                Text(
                    "ssmbox — Complete Guide & Sample Commands\n"
                    f"Tip: filter by topic with `ssmbox docs <topic>` ({', '.join(DOC_TOPIC_SLUGS)})",
                    justify="center",
                    style="bold white",
                ),
                border_style="bright_cyan",
                padding=(0, 2),
            )
        )
        for item in DOC_SECTIONS:
            _render_section(item, out, cmd_prefix=cmd_prefix)
        return True

    section = get_doc_section(raw)
    if section is None:
        out.print(f"[red]✗ Unknown documentation topic {topic!r}.[/]")
        out.print(f"[dim]Available topics: {', '.join(DOC_TOPIC_SLUGS)} (or 'all' / 'list')[/]")
        return False

    out.print()
    _render_section(section, out, cmd_prefix=cmd_prefix)
    return True


def flow_documentation() -> str:
    """Interactive Main Menu help & sample commands browser."""
    while True:
        choices = [questionary.Choice("📚  View ALL topics (full guide)", value="all")]
        for section in DOC_SECTIONS:
            choices.append(questionary.Choice(f"📖  {section.title}  [{section.slug}]", value=section.slug))

        picked = prompt_go_back(choices, "Help & Sample Commands — choose a topic:", use_search_filter=True)
        if not picked or picked == GO_BACK:
            return "menu"
        print_documentation(picked)
        console.print()
