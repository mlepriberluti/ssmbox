"""CLI entrypoint for ssmbox: subcommand-first UX with legacy flag aliases & interactive menu."""

from __future__ import annotations

import argparse
import json
import os
import posixpath
import shlex
import shutil
import sys
from typing import Any

import questionary
from rich.panel import Panel
from rich.text import Text

from ssmbox import __version__, paths
from ssmbox.aws import get_profiles, set_non_interactive, validate_credentials
from ssmbox.cabundle import configure_ca_bundle
from ssmbox.cache import (
    build_cache,
    cache_needs_platform_upgrade,
    clear_cache,
    count_cached_instances,
    get_cache_age_string,
    is_cache_valid,
    load_cache,
)
from ssmbox.commands import (
    DEFAULT_COMMAND_TIMEOUT,
    execute_command_batch,
    execute_command_single,
    parse_duration_seconds,
    print_command_stream,
)
from ssmbox.completion import (
    SUBCOMMANDS,
    SUPPORTED_SHELLS,
    complete_candidates,
    generate_completion_script,
)
from ssmbox.config import (
    add_favorite,
    add_port_preset,
    load_config,
    load_favorites,
    load_grid_config,
    load_history,
    load_port_presets,
    log_connection,
    remove_favorite,
    resolve_default_region,
    save_config,
    save_grid_history,
    save_port_presets,
    validate_config,
)
from ssmbox.constants import DEFAULT_SSM_PLUGIN_URL, GO_BACK, console
from ssmbox.debug import enable_debug
from ssmbox.docs import DOC_TOPIC_SLUGS, flow_documentation, print_documentation
from ssmbox.doctor import run_doctor
from ssmbox.export import export_inventory, flatten_cached_instances
from ssmbox.flows import (
    flow_connect,
    flow_connect_grid,
    flow_edit_config,
    flow_favorites,
    flow_init_config,
    flow_quick_lookup,
    flow_recent,
    flow_refresh_cache,
    run_connection,
    select_connection_mode,
)
from ssmbox.grid import (
    flow_grid,
    flow_last_grid,
    last_grid,
    refresh_from_cache,
    summarize_names,
)
from ssmbox.helpers import (
    check_aws_cli_version,
    check_ssm_plugin,
    detect_platform,
    instance_table,
    parse_platform_filter,
    parse_tag_filters,
    platform_icon,
    state_emoji,
)
from ssmbox.params import (
    VALID_PARAM_TYPES,
    delete_parameter,
    flow_parameter_store,
    get_parameter,
    list_parameters,
    parameters_table,
    put_parameter,
)
from ssmbox.port_forward import (
    forward_port,
    is_local_port_in_use,
    parse_remote_forward_spec,
)
from ssmbox.rdp import quick_rdp
from ssmbox.search import print_term_summary, resolve_terms
from ssmbox.sessions import (
    find_and_terminate_session,
    flow_active_sessions,
    list_active_sessions,
    sessions_table,
)
from ssmbox.shell import connect_to_instance
from ssmbox.ssh_tunnel import download_file_ssh, quick_sftp, upload_file_ssh
from ssmbox.terminals import multi_connect
from ssmbox.transfer import (
    INBAND_MAX_UPLOAD_BYTES,
    TransferResult,
    inband_download,
    inband_upload,
    parse_cp_arg,
    parse_s3_url,
    s3_download_file,
    s3_upload,
)


def split_passthrough_args(argv: list[str]) -> tuple[list[str], list[str]]:
    """Split CLI argv on the first ``--`` into ``(cli_args, passthrough_command)``."""
    if "--" in argv:
        idx = argv.index("--")
        return list(argv[:idx]), list(argv[idx + 1 :])
    return list(argv), []


def build_remote_command(passthrough: list[str], is_windows: bool = False) -> str:
    """Turn passthrough tokens after ``--`` into a command string.

    A single argument is preserved verbatim (allowing pipes, redirects, and ``&&``).
    Multiple tokens are safely quoted for POSIX sh or PowerShell.
    """
    if not passthrough:
        return ""
    if len(passthrough) == 1:
        return passthrough[0]
    if is_windows:
        parts = []
        for tok in passthrough:
            if any(ch.isspace() for ch in tok):
                parts.append('"' + tok.replace('"', '`"') + '"')
            else:
                parts.append(tok)
        return " ".join(parts)
    return shlex.join(passthrough)


_GLOBAL_VALUE_FLAGS = frozenset({
    "-p", "--profile",
    "-r", "--region",
    "-o", "--output",
    "-t", "--timeout",
    "--config",
    "--ca-bundle",
    "--tag",
    "--platform",
    "--search",
})

_LEGACY_FLAG_MAP: dict[str, list[str]] = {
    "--connect": ["connect"],
    "--lookup": ["lookup"],
    "--grid": ["grid"],
    "--run": ["run"],
    "--forward": ["forward"],
    "--cp": ["cp"],
    "--param": ["param"],
    "--sessions": ["sessions"],
    "--terminate-session": ["sessions", "terminate"],
    "--fav": ["fav"],
    "--refresh-cache": ["cache", "refresh"],
    "--export-excel": ["export", "--format", "xlsx"],
    "--completion": ["completion"],
    "--docs": ["docs"],
    "--examples": ["docs"],
    "--doctor": ["doctor"],
}


def normalize_legacy_argv(cli_argv: list[str]) -> list[str]:
    """Rewrite legacy top-level ``--connect`` / ``--run`` / etc. flags into subcommands.

    If a subcommand is already present, returns ``cli_argv`` untouched (only
    translating ``--grid-count`` to ``--count`` if needed).
    """
    out: list[str] = []
    skip_next = False
    found_subcommand = False

    for token in cli_argv:
        if skip_next:
            out.append(token)
            skip_next = False
            continue

        if not found_subcommand:
            if token in SUBCOMMANDS:
                found_subcommand = True
                out.append(token)
                continue
            if token in _GLOBAL_VALUE_FLAGS:
                out.append(token)
                skip_next = True
                continue
            if token.startswith("--") and "=" in token:
                flag, val = token.split("=", 1)
                if flag in _LEGACY_FLAG_MAP:
                    found_subcommand = True
                    out.extend(_LEGACY_FLAG_MAP[flag])
                    out.append(val)
                    continue
            if token in _LEGACY_FLAG_MAP:
                found_subcommand = True
                out.extend(_LEGACY_FLAG_MAP[token])
                continue

        if token == "--grid-count":
            out.append("--count")
        elif token.startswith("--grid-count="):
            out.append("--count=" + token.split("=", 1)[1])
        else:
            out.append(token)

    return out


class _AppendTagAction(argparse.Action):
    """Append repeatable ``--tag`` values onto ``namespace.tag`` across parent & subparser."""

    def __call__(
        self,
        _parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        _option_string: str | None = None,
    ) -> None:
        current = getattr(namespace, self.dest, None)
        if current is None:
            current = []
        else:
            current = list(current)
        current.append(values)
        setattr(namespace, self.dest, current)


def _add_global_flags(parser: argparse.ArgumentParser, is_subparser: bool = False) -> None:
    sup = argparse.SUPPRESS
    parser.add_argument(
        "-p", "--profile",
        default=sup if is_subparser else None,
        help="AWS profile to use",
    )
    parser.add_argument(
        "-r", "--region",
        default=sup if is_subparser else None,
        help="AWS region to use",
    )
    parser.add_argument(
        "-o", "--output",
        choices=["text", "json"],
        default=sup if is_subparser else "text",
        help="Output format for headless commands (text or json)",
    )
    parser.add_argument(
        "-t", "--timeout",
        default=sup if is_subparser else str(DEFAULT_COMMAND_TIMEOUT),
        help="Command/transfer timeout in seconds or duration (e.g. 180, 5m, 90s)",
    )
    parser.add_argument(
        "-d", "--debug",
        action="store_true",
        default=sup if is_subparser else False,
        help="Enable AWS HTTP debug logging with sensitive headers redacted",
    )
    parser.add_argument(
        "--config",
        dest="config_path",
        default=sup if is_subparser else None,
        metavar="PATH",
        help="Path to config.yaml (overrides SSMBOX_CONFIG and ~/.config/ssmbox/config.yaml)",
    )
    parser.add_argument(
        "--ca-bundle",
        dest="ca_bundle",
        default=sup if is_subparser else None,
        metavar="PATH",
        help="Custom root CA PEM file (merged with standard roots for TLS proxies)",
    )
    parser.add_argument(
        "--no-ca-bundle",
        dest="no_ca_bundle",
        action="store_true",
        default=sup if is_subparser else False,
        help="Ignore any configured or environment CA bundle and use standard roots",
    )
    parser.add_argument(
        "--tag",
        action=_AppendTagAction,
        default=sup if is_subparser else None,
        metavar="KEY[=VALUE]",
        help="Filter instances by EC2 tag (repeatable, ANDed; exact value match)",
    )
    parser.add_argument(
        "--platform",
        type=str.lower,
        choices=["linux", "windows"],
        default=sup if is_subparser else None,
        help="Filter instances by platform: linux or windows",
    )
    parser.add_argument(
        "--search",
        default=sup if is_subparser else None,
        help="Search filter (used with interactive shortcut or `sessions`)",
    )
    parser.add_argument(
        "--non-interactive",
        dest="non_interactive",
        action="store_true",
        default=sup if is_subparser else False,
        help="Never prompt or trigger interactive browser SSO login (for automation & GUI)",
    )


def build_parser() -> argparse.ArgumentParser:
    topics_list = ", ".join(DOC_TOPIC_SLUGS)
    epilog = (
        "quick examples:\n"
        "  ssmbox                               Interactive menu\n"
        "  ssmbox connect web-01                Quick shell into a cached server\n"
        "  ssmbox lookup web -o json            Search cached fleet as JSON\n"
        "  ssmbox run web-01 -- df -h /         Run one-shot command via SSM\n"
        "  ssmbox grid \"web-01, api-01\"         Open tiled multi-pane shell grid\n"
        "  ssmbox forward web-01 --local 5432 --remote db.internal:5432\n"
        "  ssmbox cp ./app.conf web-01:/etc/app/app.conf --via inband\n"
        "  ssmbox param get /app/prod/DB_PASS   Fetch decrypted SecureString\n"
        "  ssmbox sessions                      List active SSM sessions\n"
        "  ssmbox doctor                        Check environment, permissions & TLS\n"
        f"  ssmbox docs [topic]                  Topic guide ({topics_list}, list)\n\n"
        "legacy flag aliases (--connect, --run, --lookup, --grid, --forward, --cp, --param,\n"
        "--sessions, --terminate-session, --fav, --refresh-cache, --export-excel, --doctor,\n"
        "--completion, --docs) are also accepted.\n"
    )
    parser = argparse.ArgumentParser(
        prog="ssmbox",
        description="AWS Systems Manager (SSM) CLI for interactive shells, tiled grids, fleet commands, port forwarding, file transfers, and Parameter Store",
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "-V", "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    _add_global_flags(parser, is_subparser=False)

    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    def _sub(name: str, help_text: str) -> argparse.ArgumentParser:
        sp = sub.add_parser(name, help=help_text)
        _add_global_flags(sp, is_subparser=True)
        return sp

    # connect
    p_conn = _sub("connect", "Quick-connect shell to a matched instance")
    p_conn.add_argument("target", help="Instance name, ID, IP, or tag substring")

    # fav
    _sub("fav", "Quick-connect to your first saved favorite")

    # lookup
    p_lookup = _sub("lookup", "Search cached instances (with live AWS fallback)")
    p_lookup.add_argument("query", nargs="?", default="", help="Comma-separated search terms (empty = all)")

    # grid
    p_grid = _sub("grid", "Open tiled multi-pane SSM shells")
    p_grid.add_argument("target", nargs="?", default="", help="Target server(s), comma-separated")
    p_grid.add_argument("--count", type=int, default=None, help="Pane count when matching a single server")

    # run
    p_run = _sub("run", "Run a one-shot command on 1 or many instances (pass command after `--`)")
    p_run.add_argument("target", nargs="?", default="", help="Optional target search (combine with --tag/--platform)")
    p_run.add_argument("--concurrency", type=int, default=0, help="Max instances to run in parallel (0 = auto batching)")

    # forward
    p_fwd = _sub("forward", "Port forward through a matched instance")
    p_fwd.add_argument("target", help="Target instance search")
    p_fwd.add_argument("--local", type=int, default=None, metavar="PORT", help="Local port (1-65535)")
    p_fwd.add_argument("--remote", default=None, metavar="PORT_OR_HOST:PORT", help="Remote port or host:port")
    p_fwd.add_argument("--preset", default=None, metavar="NAME", help="Saved port-forwarding preset name")

    # cp
    p_cp = _sub("cp", "Copy file to/from an instance (<local> <target>:<remote> or vice versa)")
    p_cp.add_argument("src", metavar="SRC", help="Source local path or <target>:<remote>")
    p_cp.add_argument("dst", metavar="DST", help="Destination <target>:<remote> or local path")
    p_cp.add_argument("--via", choices=["auto", "inband", "ssh", "s3"], default="auto", help="Transfer transport")
    p_cp.add_argument("--s3-bucket", default=None, metavar="s3://BUCKET[/PREFIX]", help="S3 bucket/prefix override")
    p_cp.add_argument("--keep-staging", action="store_true", help="Retain temporary S3 staging object")

    # rdp / sftp direct launchers
    p_rdp = _sub("rdp", "Start Quick RDP session to a matched Windows instance")
    p_rdp.add_argument("target", help="Target Windows instance name, ID, or IP")

    p_sftp = _sub("sftp", "Start Quick SFTP tunnel to a matched Linux instance")
    p_sftp.add_argument("target", help="Target Linux instance name, ID, or IP")

    # favorite
    p_fav_cmd = _sub("favorite", "Manage saved favorite instances (list | add <target> | remove <id>)")
    p_fav_cmd.add_argument("fav_args", nargs="*", metavar="ACTION", help="[list] | add <target> | remove <instance-id>")

    # preset
    p_preset = _sub("preset", "Manage saved port-forwarding presets (list | add <name> ... | remove <name>)")
    p_preset.add_argument("preset_args", nargs="*", metavar="ACTION", help="[list] | add <name> | remove <name>")
    p_preset.add_argument("--local", type=int, default=None, metavar="PORT", help="Local port for preset add")
    p_preset.add_argument("--remote", default=None, metavar="PORT_OR_HOST:PORT", help="Remote port or host:port for preset add")

    # state (machine-readable local snapshot for scripts & menu-bar app)
    p_state = _sub("state", "Emit local config, cache, favorites, recents, and presets snapshot (zero AWS calls)")
    p_state.add_argument("--include-instances", action="store_true", help="Include full flattened cached instance list")

    # param
    p_param = _sub("param", "SSM Parameter Store CRUD: get | list | put | delete")
    p_param.add_argument("param_args", nargs="+", metavar="ACTION", help="get <name> | list <path> | put <name> <val> | delete <name>")
    p_param.add_argument("--param-type", choices=list(VALID_PARAM_TYPES), default="String", help="Parameter type for put")
    p_param.add_argument("--recursive", action="store_true", help="List sub-paths recursively")
    p_param.add_argument("--overwrite", action="store_true", help="Overwrite existing parameter on put")

    # sessions
    p_sess = _sub("sessions", "List or terminate active AWS SSM sessions")
    p_sess.add_argument("session_args", nargs="*", metavar="ACTION", help="[list] | terminate <session-id>")

    # cache
    p_cache = _sub("cache", "Manage local EC2 instance cache (refresh | status | clear)")
    p_cache.add_argument("cache_action", nargs="?", choices=["refresh", "status", "clear"], default="status")

    # export
    p_exp = _sub("export", "Export cached inventory to CSV, JSON, or Excel (.xlsx)")
    p_exp.add_argument("--format", dest="export_format", choices=["xlsx", "csv", "json"], default="csv")
    p_exp.add_argument("--output-file", dest="output_file", default=None, metavar="PATH")

    # init
    p_init = _sub("init", "Create or customize ~/.config/ssmbox/config.yaml")
    p_init.add_argument("--profiles", default=None, help="Comma-separated AWS profiles (non-interactive)")
    p_init.add_argument("--regions", default=None, help="Comma-separated AWS regions (non-interactive)")
    p_init.add_argument("--default-profile", default=None, help="Default AWS profile")
    p_init.add_argument("--default-region", default=None, help="Default AWS region")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing config.yaml without prompting")

    # doctor
    _sub("doctor", "Check Python, dependencies, plugin, permissions, config, and TLS posture")

    # completion
    p_comp = _sub("completion", "Print shell tab-completion script (bash, zsh, fish, powershell)")
    p_comp.add_argument("shell", choices=list(SUPPORTED_SHELLS))

    # docs
    p_docs = _sub("docs", f"Show guide & sample commands ({topics_list}, list, all)")
    p_docs.add_argument("topic", nargs="?", default="all")

    return parser


def _validate_filters(args: argparse.Namespace) -> None:
    try:
        parse_tag_filters(args.tag)
        parse_platform_filter(args.platform)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)


def _resolve_single_target(config: dict[str, Any], search_str: str, args: argparse.Namespace) -> dict[str, Any]:
    res = resolve_terms(
        config,
        search_str,
        profile_filter=args.profile,
        region_filter=args.region,
        tag_filters=args.tag,
        platform_filter=args.platform,
    )
    if not res.instances:
        console.print(f"[yellow]⚠ No instances matching '{search_str}' found.[/]")
        sys.exit(1)
    if len(res.instances) > 1:
        console.print(instance_table(res.instances, show_account=True))
        console.print(
            f"[yellow]⚠ {len(res.instances)} matches — use a more specific search, "
            "add --profile/--region/--tag/--platform, or use `ssmbox grid`.[/]"
        )
        sys.exit(1)
    return res.instances[0]


def cli_lookup(config: dict[str, Any], args: argparse.Namespace) -> None:
    res = resolve_terms(
        config,
        args.query,
        profile_filter=args.profile,
        region_filter=args.region,
        tag_filters=args.tag,
        platform_filter=args.platform,
    )
    if args.output == "json":
        print(json.dumps(res.instances, indent=2, default=str))
        return
    print_term_summary(res)
    if not res.instances:
        console.print("[yellow]⚠ No instances found matching criteria.[/]")
        return
    console.print(instance_table(res.instances, show_account=True))
    console.print(f"\n[dim]{len(res.instances)} result(s).[/]")


def _validate_all(instances: list[dict[str, Any]]) -> bool:
    for p, r in sorted({(i["profile"], i["region"]) for i in instances}):
        if validate_credentials(p, r) is None:
            return False
    return True


def cli_grid(config: dict[str, Any], args: argparse.Namespace) -> None:
    res = resolve_terms(
        config,
        args.target,
        profile_filter=args.profile,
        region_filter=args.region,
        tag_filters=args.tag,
        platform_filter=args.platform,
    )
    print_term_summary(res)
    if not res.instances:
        console.print(f"[yellow]⚠ No instances matching '{args.target}' found.[/]")
        sys.exit(1)
    gcfg = load_grid_config(config)
    max_panes = gcfg["max_panes"]

    if len(res.instances) == 1:
        hit = res.instances[0]
        if not _validate_all([hit]):
            sys.exit(1)
        count = max(1, min(args.count or gcfg["default_terminals"], max_panes))
        save_grid_history([hit], terminals=count)
        multi_connect([hit] * count, config=config)
    elif res.unambiguous and len(res.instances) <= max_panes:
        if not _validate_all(res.instances):
            sys.exit(1)
        save_grid_history(res.instances)
        multi_connect(res.instances, config=config)
    else:
        flow_grid(config, candidates=res.instances)
    sys.exit(0)


def cli_run(config: dict[str, Any], args: argparse.Namespace, passthrough: list[str]) -> None:
    if not passthrough:
        print("error: `run` requires a remote command after `--` (e.g. ssmbox run web-01 -- df -h /)", file=sys.stderr)
        sys.exit(2)
    try:
        timeout_s = parse_duration_seconds(args.timeout)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)

    if not args.target and not args.tag and not args.platform and not args.profile:
        print("error: specify a target search, --tag, --platform, or --profile with `run`", file=sys.stderr)
        sys.exit(2)

    res = resolve_terms(
        config,
        args.target,
        profile_filter=args.profile,
        region_filter=args.region,
        tag_filters=args.tag,
        platform_filter=args.platform,
    )
    if not res.instances:
        print("error: no instances matched the target criteria", file=sys.stderr)
        sys.exit(1)

    if len(res.instances) == 1:
        hit = res.instances[0]
        session = validate_credentials(hit["profile"], hit["region"], quiet=(args.output == "json"))
        if session is None:
            sys.exit(1)
        is_win = detect_platform(hit) == "Windows"
        cmd_str = build_remote_command(passthrough, is_windows=is_win)
        log_connection(hit["profile"], hit["region"], hit, f"remote_cmd:{cmd_str[:50]}")
        result = execute_command_single(
            session, hit["region"], hit, cmd_str, profile=hit["profile"], timeout=timeout_s
        )
        if args.output == "json":
            print(json.dumps(result.to_dict(), indent=2))
        else:
            print_command_stream(result, prefix=False)
        sys.exit(0 if result.ok else (result.exit_code if result.exit_code > 0 else 1))

    print(f"running on {len(res.instances)} instance(s)...", file=sys.stderr)

    def _on_skipped(inst: dict[str, Any], ping: str) -> None:
        print(
            f"skipping {inst.get('name', inst['id'])} ({inst['id']}): SSM status is {ping}",
            file=sys.stderr,
        )

    on_done = None if args.output == "json" else (lambda r: print_command_stream(r, prefix=True))
    results, _skipped = execute_command_batch(
        config,
        res.instances,
        lambda is_win: build_remote_command(passthrough, is_windows=is_win),
        timeout=timeout_s,
        concurrency=max(0, int(args.concurrency or 0)),
        skip_offline=True,
        on_done=on_done,
        on_skipped=_on_skipped,
    )

    if args.output == "json":
        print(json.dumps([r.to_dict() for r in results], indent=2))

    if not results:
        print("error: no online SSM instances were available to run the command", file=sys.stderr)
        sys.exit(1)
    sys.exit(0 if all(r.ok for r in results) else 1)


def cli_forward(config: dict[str, Any], args: argparse.Namespace) -> None:
    check_ssm_plugin(config.get("ssm_plugin_url"))
    hit = _resolve_single_target(config, args.target, args)

    if args.preset:
        presets = load_port_presets()
        match = next(
            (p for p in presets if p.get("name") == args.preset),
            next((p for p in presets if (p.get("name") or "").lower() == args.preset.lower()), None),
        )
        if match is None:
            print(f"error: port preset {args.preset!r} not found", file=sys.stderr)
            sys.exit(1)
        l_port = int(match["local_port"])
        r_port = int(match["remote_port"])
        r_host: str | None = match.get("remote_host") or None
    else:
        if args.local is None or not args.remote:
            print(
                "error: `forward` requires either --preset NAME or both --local PORT and --remote PORT|HOST:PORT",
                file=sys.stderr,
            )
            sys.exit(2)
        if not (1 <= args.local <= 65535):
            print(f"error: invalid --local port {args.local}: must be between 1 and 65535", file=sys.stderr)
            sys.exit(2)
        try:
            r_host, r_port = parse_remote_forward_spec(args.remote)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            sys.exit(2)
        l_port = args.local

    in_use, details = is_local_port_in_use(l_port)
    if in_use and not sys.stdin.isatty():
        detail_msg = f" ({details})" if details else ""
        print(f"error: local port {l_port} is already in use{detail_msg}", file=sys.stderr)
        sys.exit(1)

    if validate_credentials(hit["profile"], hit["region"]) is None:
        sys.exit(1)

    ok = forward_port(
        hit["profile"],
        hit["region"],
        hit,
        l_port,
        r_port,
        remote_host=r_host or None,
        check_port=sys.stdin.isatty(),
    )
    sys.exit(0 if ok else 1)


def _choose_cp_transport(
    via: str,
    direction: str,
    instance: dict[str, Any],
    local_path: str,
    config: dict[str, Any],
    s3_override: str | None,
) -> str:
    if via != "auto":
        return via
    if s3_override:
        return "s3"
    is_win = detect_platform(instance) == "Windows"
    has_ssh_tools = (
        (not is_win)
        and bool(shutil.which("scp"))
        and bool(shutil.which("ssh-keygen"))
        and bool(shutil.which("session-manager-plugin"))
    )
    bucket_key = f"{instance['profile']}/{instance['region']}"
    has_bucket = bool((config.get("s3_buckets") or {}).get(bucket_key))

    if direction == "upload":
        expanded = os.path.expanduser(local_path)
        size = os.path.getsize(expanded) if os.path.isfile(expanded) else -1
        if 0 <= size <= INBAND_MAX_UPLOAD_BYTES and (is_win or size <= 65536):
            return "inband"
        if has_ssh_tools:
            return "ssh"
        if has_bucket:
            return "s3"
        if 0 <= size <= INBAND_MAX_UPLOAD_BYTES:
            return "inband"
        raise ValueError(
            "file exceeds in-band limit (~2 MB) and no SSH tools or configured S3 bucket are available; "
            "pass --s3-bucket s3://<bucket>[/<prefix>]"
        )

    if has_ssh_tools:
        return "ssh"
    if has_bucket:
        return "s3"
    return "inband"


def cli_cp(config: dict[str, Any], args: argparse.Namespace) -> None:
    src_tgt, src_path, src_remote = parse_cp_arg(args.src)
    dst_tgt, dst_path, dst_remote = parse_cp_arg(args.dst)

    if src_remote == dst_remote:
        print("error: exactly one of SRC or DST must be remote (<target>:<path>)", file=sys.stderr)
        sys.exit(2)

    try:
        timeout_s = parse_duration_seconds(args.timeout)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)

    direction = "upload" if dst_remote else "download"
    target_query = dst_tgt if dst_remote else src_tgt
    remote_path = dst_path if dst_remote else src_path
    local_path = src_path if dst_remote else dst_path

    hit = _resolve_single_target(config, target_query, args)

    try:
        via = _choose_cp_transport(args.via, direction, hit, local_path, config, args.s3_bucket)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)

    if via == "ssh":
        check_ssm_plugin(config.get("ssm_plugin_url"))

    session = validate_credentials(hit["profile"], hit["region"], quiet=(args.output == "json"))
    if session is None:
        sys.exit(1)

    quiet = args.output == "json"
    try:
        if via == "inband":
            if direction == "upload":
                result = inband_upload(
                    session, hit["region"], hit, local_path, remote_path,
                    profile=hit["profile"], timeout=timeout_s, quiet=quiet,
                )
            else:
                result = inband_download(
                    session, hit["region"], hit, remote_path, local_path,
                    profile=hit["profile"], timeout=timeout_s, quiet=quiet,
                )
        elif via == "s3":
            if args.s3_bucket:
                bucket, prefix = parse_s3_url(args.s3_bucket)
            else:
                key = f"{hit['profile']}/{hit['region']}"
                bucket_raw = (config.get("s3_buckets") or {}).get(key)
                if not bucket_raw:
                    raise ValueError(
                        f"no S3 bucket configured for {key}; pass --s3-bucket s3://<bucket>[/<prefix>]"
                    )
                bucket = str(bucket_raw)
                prefix = "ssm-transfer"
            if direction == "upload":
                result = s3_upload(
                    session, hit["region"], hit, local_path, remote_path, bucket,
                    prefix=prefix or "ssm-transfer", profile=hit["profile"],
                    keep_staging=args.keep_staging, timeout=timeout_s, quiet=quiet,
                )
            else:
                result = s3_download_file(
                    session, hit["region"], hit, remote_path, local_path, bucket,
                    prefix=prefix or "ssm-transfer", profile=hit["profile"],
                    keep_staging=args.keep_staging, timeout=timeout_s, quiet=quiet,
                )
        else:
            if detect_platform(hit) == "Windows":
                raise ValueError("--via ssh is only supported on Linux targets; use --via inband or --via s3")
            if direction == "upload":
                rdir = remote_path.rstrip("/") if remote_path.endswith("/") else (posixpath.dirname(remote_path) or "/tmp")
                ok = upload_file_ssh(config, hit["profile"], hit["region"], hit, local_path=local_path, remote_dir=rdir)
                if not ok:
                    sys.exit(1)
                exp_local = os.path.expanduser(local_path)
                size = os.path.getsize(exp_local) if os.path.isfile(exp_local) else 0
                result = TransferResult(
                    direction="upload", source=exp_local,
                    destination=f"{hit['id']}:{remote_path}", bytes=size, via="ssh",
                )
            else:
                exp_local = os.path.expanduser(local_path)
                ldir = exp_local if os.path.isdir(exp_local) else (os.path.dirname(os.path.abspath(exp_local)) or ".")
                os.makedirs(ldir, exist_ok=True)
                ok = download_file_ssh(config, hit["profile"], hit["region"], hit, remote_path=remote_path, local_dir=ldir)
                if not ok:
                    sys.exit(1)
                downloaded = os.path.join(ldir, posixpath.basename(remote_path.rstrip("/")))
                final_dst = downloaded
                if not os.path.isdir(exp_local) and os.path.abspath(downloaded) != os.path.abspath(exp_local):
                    if os.path.exists(downloaded):
                        os.replace(downloaded, exp_local)
                        final_dst = exp_local
                size = os.path.getsize(final_dst) if os.path.isfile(final_dst) else 0
                result = TransferResult(
                    direction="download", source=f"{hit['id']}:{remote_path}",
                    destination=final_dst, bytes=size, via="ssh",
                )
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)

    if args.output == "json":
        print(json.dumps(result.to_dict(), indent=2))
    else:
        console.print(
            f"[green]✓ {result.direction.capitalize()} complete via {result.via}: "
            f"{result.source} → {result.destination} ({result.bytes:,} B)[/]"
        )
        if result.kept_staging and result.staging_url:
            console.print(f"[dim]Staging object retained at: {result.staging_url}[/]")
    sys.exit(0)


def cli_param(config: dict[str, Any], args: argparse.Namespace) -> None:
    parts = args.param_args
    action = parts[0].lower()
    if action not in ("get", "list", "put", "delete"):
        print(f"error: unknown param action {action!r}; expected get, list, put, or delete", file=sys.stderr)
        sys.exit(2)

    profile = args.profile or config.get("default_profile")
    region = resolve_default_region(config, explicit=args.region)
    if not profile:
        profiles = config.get("profiles") or []
        profile = profiles[0] if profiles else None

    session = validate_credentials(profile, region, quiet=(args.output == "json"))
    if session is None:
        sys.exit(1)

    try:
        if action == "get":
            if len(parts) != 2:
                print("error: usage: ssmbox param get <name>", file=sys.stderr)
                sys.exit(2)
            param = get_parameter(session, region, parts[1])
            if args.output == "json":
                print(json.dumps(param.to_dict(), indent=2))
            else:
                print(param.value)
        elif action == "list":
            if len(parts) != 2:
                print("error: usage: ssmbox param list <path> [--recursive]", file=sys.stderr)
                sys.exit(2)
            params = list_parameters(session, region, parts[1], recursive=args.recursive)
            if args.output == "json":
                print(json.dumps([p.to_dict() for p in params], indent=2))
            elif not params:
                console.print(f"[yellow]⚠ No parameters found under '{parts[1]}'.[/]")
            else:
                console.print(parameters_table(params))
        elif action == "put":
            if len(parts) != 3:
                print("error: usage: ssmbox param put <name> <value> [--param-type ...] [--overwrite]", file=sys.stderr)
                sys.exit(2)
            res = put_parameter(
                session, region, parts[1], parts[2],
                param_type=args.param_type, overwrite=args.overwrite,
            )
            if args.output == "json":
                print(json.dumps(res.to_dict(), indent=2))
            else:
                console.print(f"[green]✓ Saved {res.name} (version {res.version}).[/]")
        elif action == "delete":
            if len(parts) != 2:
                print("error: usage: ssmbox param delete <name>", file=sys.stderr)
                sys.exit(2)
            delete_parameter(session, region, parts[1])
            if args.output == "json":
                print(json.dumps({"deleted": parts[1]}, indent=2))
            else:
                console.print(f"[green]✓ Deleted {parts[1]}.[/]")
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
    sys.exit(0)


def cli_sessions(config: dict[str, Any], args: argparse.Namespace) -> None:
    sub_args = args.session_args or []
    if sub_args and sub_args[0].lower() == "terminate":
        if len(sub_args) != 2:
            print("error: usage: ssmbox sessions terminate <session-id>", file=sys.stderr)
            sys.exit(2)
        try:
            profile, region, sid = find_and_terminate_session(
                config,
                sub_args[1],
                profile_filter=args.profile,
                region_filter=args.region,
            )
        except Exception as exc:
            print(f"error: {exc}", file=sys.stderr)
            sys.exit(1)
        if args.output == "json":
            print(json.dumps({"terminated": sid, "profile": profile, "region": region}, indent=2))
        else:
            console.print(f"[green]✓ Terminated session {sid} ({profile}/{region}).[/]")
        sys.exit(0)

    if sub_args and sub_args[0].lower() != "list":
        print(f"error: unknown sessions action {sub_args[0]!r}; expected 'list' or 'terminate <id>'", file=sys.stderr)
        sys.exit(2)

    sessions, errors = list_active_sessions(
        config,
        profile_filter=args.profile,
        region_filter=args.region,
        target_filter=args.search,
        show_status=(args.output != "json"),
    )
    if errors:
        for err in errors:
            print(f"warning: {err}", file=sys.stderr)
    if args.output == "json":
        print(json.dumps([s.to_dict() for s in sessions], indent=2))
        sys.exit(0)
    if not sessions:
        console.print("[green]✓ No active SSM sessions found.[/]")
        sys.exit(0)
    console.print(sessions_table(sessions))
    console.print(f"\n[dim]{len(sessions)} active session(s).[/]")
    sys.exit(0)


def cli_cache(config: dict[str, Any], args: argparse.Namespace) -> None:
    action = args.cache_action
    if action == "refresh":
        build_cache(config, show_progress=not bool(args.non_interactive))
        sys.exit(0)
    if action == "clear":
        removed = clear_cache()
        if args.output == "json":
            print(json.dumps({"cleared": removed, "path": str(paths.cache_file())}, indent=2))
        elif removed:
            console.print(f"[green]✓ Cleared instance cache ({paths.cache_file()}).[/]")
        else:
            console.print("[dim]No instance cache present.[/]")
        sys.exit(0)

    cached = load_cache()
    payload = {
        "path": str(paths.cache_file()),
        "exists": cached is not None,
        "count": count_cached_instances(cached),
        "age": get_cache_age_string(),
        "valid": is_cache_valid(config),
        "last_updated": (cached or {}).get("last_updated"),
    }
    if args.output == "json":
        print(json.dumps(payload, indent=2))
    else:
        status = "fresh" if payload["valid"] else "stale"
        console.print(
            f"Cache: [bold]{payload['count']}[/] instance(s), {status} "
            f"(updated {payload['age']}) at {payload['path']}"
        )
    sys.exit(0)


def cli_favorite(config: dict[str, Any], args: argparse.Namespace) -> None:
    parts = args.fav_args or []
    action = parts[0].lower() if parts else "list"
    if action == "list":
        favs = load_favorites()
        if args.output == "json":
            print(json.dumps(favs, indent=2, default=str))
        elif not favs:
            console.print("[dim]No favorites saved.[/]")
        else:
            for f in favs:
                inst = f.get("instance") or {}
                console.print(f"⭐ {inst.get('name', '?')} ({inst.get('id', '?')}) — {f.get('profile')}/{f.get('region')}")
        sys.exit(0)
    if action == "add":
        if len(parts) != 2:
            print("error: usage: ssmbox favorite add <target>", file=sys.stderr)
            sys.exit(2)
        hit = _resolve_single_target(config, parts[1], args)
        add_favorite(hit["profile"], hit["region"], hit, quiet=(args.output == "json"))
        if args.output == "json":
            print(json.dumps({"added": hit["id"], "name": hit.get("name", "")}, indent=2))
        sys.exit(0)
    if action == "remove":
        if len(parts) != 2:
            print("error: usage: ssmbox favorite remove <instance-id>", file=sys.stderr)
            sys.exit(2)
        remove_favorite(parts[1], quiet=(args.output == "json"))
        if args.output == "json":
            print(json.dumps({"removed": parts[1]}, indent=2))
        sys.exit(0)
    print(f"error: unknown favorite action {action!r}; expected list, add, or remove", file=sys.stderr)
    sys.exit(2)


def cli_preset(args: argparse.Namespace) -> None:
    parts = args.preset_args or []
    action = parts[0].lower() if parts else "list"
    if action == "list":
        presets = load_port_presets()
        if args.output == "json":
            print(json.dumps(presets, indent=2, default=str))
        elif not presets:
            console.print("[dim]No port presets saved.[/]")
        else:
            for p in presets:
                host = f"{p['remote_host']}:" if p.get("remote_host") else ""
                console.print(f"• {p['name']}: localhost:{p['local_port']} → {host}{p['remote_port']}")
        sys.exit(0)
    if action == "add":
        if len(parts) != 2 or args.local is None or not args.remote:
            print("error: usage: ssmbox preset add <name> --local PORT --remote PORT|HOST:PORT", file=sys.stderr)
            sys.exit(2)
        if not (1 <= args.local <= 65535):
            print(f"error: invalid --local port {args.local}: must be between 1 and 65535", file=sys.stderr)
            sys.exit(2)
        try:
            r_host, r_port = parse_remote_forward_spec(args.remote)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            sys.exit(2)
        add_port_preset(
            parts[1],
            args.local,
            r_port,
            remote_host=r_host or None,
            quiet=(args.output == "json"),
        )
        if args.output == "json":
            print(json.dumps({"saved": parts[1], "local_port": args.local, "remote_port": r_port, "remote_host": r_host or None}, indent=2))
        sys.exit(0)
    if action == "remove":
        if len(parts) != 2:
            print("error: usage: ssmbox preset remove <name>", file=sys.stderr)
            sys.exit(2)
        presets = load_port_presets()
        kept = [p for p in presets if p.get("name") != parts[1]]
        save_port_presets(kept)
        if args.output == "json":
            print(json.dumps({"removed": parts[1]}, indent=2))
        else:
            console.print(f"[green]✓ Removed preset '{parts[1]}'.[/]")
        sys.exit(0)
    print(f"error: unknown preset action {action!r}; expected list, add, or remove", file=sys.stderr)
    sys.exit(2)


def cli_state(config: dict[str, Any], args: argparse.Namespace) -> None:
    cfg_path = paths.config_file()
    cached = load_cache()
    prev_grid = last_grid()
    grid_payload = (
        {"instances": prev_grid[0], "terminals": prev_grid[1]}
        if prev_grid is not None
        else None
    )
    payload: dict[str, Any] = {
        "version": __version__,
        "config_exists": cfg_path.exists(),
        "config_path": str(cfg_path),
        "state_dir": str(paths.state_dir()),
        "profiles": list(config.get("profiles") or []),
        "available_aws_profiles": get_profiles(),
        "regions": list(config.get("regions") or []),
        "default_profile": config.get("default_profile") or "",
        "default_region": resolve_default_region(config),
        "cache_expiry_days": int(config.get("cache_expiry_days", 14)),
        "cache": {
            "exists": cached is not None,
            "path": str(paths.cache_file()),
            "count": count_cached_instances(cached),
            "age": get_cache_age_string(),
            "valid": is_cache_valid(config),
            "last_updated": (cached or {}).get("last_updated"),
        },
        "favorites": load_favorites(),
        "recent": load_history(),
        "presets": load_port_presets(),
        "last_grid": grid_payload,
    }
    if getattr(args, "include_instances", False):
        payload["instances"] = flatten_cached_instances(cached) if cached else []

    if args.output == "json":
        print(json.dumps(payload, indent=2, default=str))
    else:
        console.print(
            f"ssmbox {__version__} · {payload['cache']['count']} cached instance(s) "
            f"({payload['cache']['age']}) · {len(payload['favorites'])} favorite(s) · "
            f"{len(payload['presets'])} preset(s)"
        )
    sys.exit(0)


def cli_export(args: argparse.Namespace) -> None:
    try:
        out_path = export_inventory(fmt=args.export_format, output_path=args.output_file)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
    if args.output == "json":
        print(json.dumps({"format": args.export_format, "path": str(out_path)}, indent=2))
    else:
        console.print(f"[green]✓ Exported inventory to {out_path}[/]")
    sys.exit(0)


def cli_init(args: argparse.Namespace) -> None:
    cfg_path = paths.config_file()
    if args.profiles is not None or args.regions is not None:
        if cfg_path.exists() and not args.force:
            print(f"error: config already exists at {cfg_path} — pass --force to overwrite", file=sys.stderr)
            sys.exit(1)
        profiles = [p.strip() for p in (args.profiles or "").split(",") if p.strip()]
        regions = [r.strip() for r in (args.regions or "").split(",") if r.strip()] or [resolve_default_region()]
        new_cfg: dict[str, Any] = {
            "default_profile": args.default_profile or (profiles[0] if profiles else ""),
            "default_region": args.default_region or regions[0],
            "profiles": profiles,
            "regions": regions,
            "cache_expiry_days": 14,
            "ssm_plugin_url": DEFAULT_SSM_PLUGIN_URL,
        }
        if not save_config(new_cfg):
            sys.exit(1)
        sys.exit(0)

    if not sys.stdin.isatty():
        print("error: non-interactive `init` requires --profiles and/or --regions", file=sys.stderr)
        sys.exit(2)
    flow_init_config(force=args.force)
    sys.exit(0)


def _interactive_main_menu(config: dict[str, Any]) -> None:
    check_aws_cli_version()
    console.print(
        Panel(
            Text(f"ssmbox v{__version__} — AWS SSM CLI", style="bold white", justify="center"),
            border_style="cyan",
            padding=(0, 2),
        )
    )

    if not paths.config_file().exists():
        if questionary.confirm(
            f"No config found at {paths.config_file()}. Run quick setup now?",
            default=True,
        ).ask():
            created = flow_init_config(force=True)
            if created is not None:
                config = created

    cached = load_cache()
    if cached is None:
        if questionary.confirm("No instance cache found. Build cache now?", default=True).ask():
            build_cache(config)
    elif cache_needs_platform_upgrade(cached):
        console.print("[yellow]⚠ Cache is missing platform information. Rebuilding…[/]")
        build_cache(config)

    while True:
        recent = load_history()
        favorites = load_favorites()
        previous_grid = last_grid()
        cache_stale = not is_cache_valid(config)
        cache_age = get_cache_age_string()

        cached_data = load_cache()
        if cached_data and "instances" in cached_data:
            status_style = "red bold" if cache_stale else "green bold"
            console.print(
                f"[dim]Cache Status: [bold]{count_cached_instances(cached_data)}[/] instances in cache | "
                f"Updated: [{status_style}]{cache_age}[/][/]"
            )

        menu_choices = [
            questionary.Choice("🔌  Connect to server (Single)", value="connect"),
            questionary.Choice("🖥️   Connect to multiple servers (Grid)", value="connect_grid"),
        ]
        if previous_grid:
            grid_instances, grid_terminals = previous_grid
            if len(grid_instances) == 1 and grid_terminals:
                grid_label = f"{grid_terminals}× {grid_instances[0].get('name', '?')}"
            else:
                grid_label = summarize_names(grid_instances, limit=2)
            menu_choices.append(questionary.Choice(f"↻  Reopen last grid ({grid_label})", value="last_grid"))
        if recent:
            last = recent[0]
            current = refresh_from_cache(
                [{**last["instance"], "profile": last["profile"], "region": last["region"]}]
            )[0]
            plat = platform_icon(current)
            plat_prefix = f"{plat} " if plat else ""
            st_emoji = state_emoji(current.get("state"))
            last_label = (
                f"↻  Reconnect to {st_emoji} {plat_prefix}{current['name']} "
                f"({last['profile']}/{last['region']})"
            )
            menu_choices.append(questionary.Choice(last_label, value="reconnect_last"))
            menu_choices.append(questionary.Choice("📋  Recent connections", value="recent"))
        if favorites:
            menu_choices.append(questionary.Choice(f"⭐  Favorites ({len(favorites)})", value="favorites"))
        cache_label = "🔄  Refresh cache"
        cache_label += " ⚠ stale" if cache_stale else f"  [updated {cache_age}]"
        menu_choices += [
            questionary.Choice("🔍  Quick lookup", value="lookup"),
            questionary.Choice("🔑  Parameter Store", value="params"),
            questionary.Choice("📡  Active SSM sessions", value="sessions"),
            questionary.Choice(cache_label, value="refresh_cache"),
            questionary.Choice("📊  Export inventory", value="export"),
            questionary.Choice("🩺  Doctor (diagnostics)", value="doctor"),
            questionary.Choice("📖  Help & sample commands", value="docs"),
            questionary.Choice("⚙   Settings", value="settings"),
            questionary.Choice("✕   Exit", value="exit"),
        ]

        action = questionary.select("Main Menu:", choices=menu_choices).ask()
        if action is None or action == "exit":
            console.print("[dim]Goodbye.[/]")
            break

        if action == "connect":
            if flow_connect(config) == "exit":
                break
        elif action == "connect_grid":
            if flow_connect_grid(config) == "exit":
                break
        elif action == "last_grid":
            flow_last_grid(config)
        elif action == "reconnect_last":
            last = recent[0]
            mode = select_connection_mode(instance=last["instance"])
            if mode and mode != GO_BACK:
                if mode != "grid" and validate_credentials(last["profile"], last["region"]) is None:
                    continue
                if run_connection(config, mode, last["profile"], last["region"], last["instance"]) == "exit":
                    break
        elif action == "recent":
            if flow_recent(config) == "exit":
                break
        elif action == "favorites":
            if flow_favorites(config) == "exit":
                break
        elif action == "lookup":
            if flow_quick_lookup(config) == "exit":
                break
        elif action == "params":
            flow_parameter_store(config)
        elif action == "sessions":
            flow_active_sessions(config)
        elif action == "refresh_cache":
            flow_refresh_cache(config)
        elif action == "export":
            fmt = questionary.select("Export format:", choices=["csv", "json", "xlsx"]).ask()
            if fmt:
                try:
                    out = export_inventory(fmt=fmt)
                    console.print(f"[green]✓ Exported inventory to {out}[/]")
                except Exception as exc:
                    console.print(f"[red]✗ Export failed: {exc}[/]")
        elif action == "doctor":
            run_doctor()
        elif action == "docs":
            flow_documentation()
        elif action == "settings":
            config = flow_edit_config(config)


def main(argv: list[str] | None = None) -> None:
    raw_argv = sys.argv[1:] if argv is None else list(argv)

    # Fast-path internal tab-completion responder before argparse so flag prefixes
    # like `--f` or `-` are never misinterpreted as CLI options.
    if raw_argv and raw_argv[0] == "--_complete":
        kind = raw_argv[1] if len(raw_argv) > 1 else ""
        prefix = raw_argv[2] if len(raw_argv) > 2 else ""
        for item in complete_candidates(kind, prefix):
            print(item)
        sys.exit(0)

    cli_argv, passthrough = split_passthrough_args(raw_argv)
    normalized = normalize_legacy_argv(cli_argv)
    parser = build_parser()
    args = parser.parse_args(normalized)

    prev_override = paths.get_config_override()
    if args.config_path:
        paths.set_config_override(args.config_path)

    # Zero-dependency fast paths (no AWS/plugin/TLS needed)
    try:
        if args.command == "completion":
            print(generate_completion_script(args.shell))
            sys.exit(0)

        if args.command == "docs":
            ok = print_documentation(args.topic)
            sys.exit(0 if ok else 2)

        if args.command == "doctor":
            code = run_doctor(
                config_path=paths.config_file(),
                bundle_override=args.ca_bundle,
                no_bundle=args.no_ca_bundle,
                as_json=(args.output == "json"),
            )
            sys.exit(code)

        if args.debug:
            enable_debug(True)
        if args.non_interactive:
            set_non_interactive(True)

        pipe_clean_stdout = (
            args.output == "json"
            or args.command == "run"
            or (
                args.command == "param"
                and bool(getattr(args, "param_args", None))
                and args.param_args[0].lower() == "get"
            )
        )
        prev_console_stderr = console.stderr
        if pipe_clean_stdout:
            console.stderr = True

        try:
            _run_main(args, passthrough, parser)
        finally:
            console.stderr = prev_console_stderr
            if args.debug:
                enable_debug(False)
            if args.non_interactive:
                set_non_interactive(False)
    finally:
        paths.set_config_override(prev_override)


def _run_main(
    args: argparse.Namespace,
    passthrough: list[str],
    parser: argparse.ArgumentParser,
) -> None:
    _validate_filters(args)

    configure_ca_bundle(
        config_path=paths.config_file(),
        bundle_override=args.ca_bundle,
        no_bundle=args.no_ca_bundle,
    )

    if args.command == "init":
        cli_init(args)

    try:
        config = load_config()
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)

    cfg_errors = validate_config(config)
    if cfg_errors:
        print(f"error: invalid config ({'; '.join(cfg_errors)})", file=sys.stderr)
        sys.exit(1)

    # Headless CLI commands (do not require session-manager-plugin)
    if args.command == "state":
        cli_state(config, args)
    if args.command == "favorite":
        cli_favorite(config, args)
    if args.command == "preset":
        cli_preset(args)
    if args.command == "export":
        cli_export(args)
    if args.command == "cache":
        cli_cache(config, args)
    if args.command == "lookup":
        cli_lookup(config, args)
        sys.exit(0)
    if args.command == "run":
        cli_run(config, args, passthrough)
    if args.command == "cp":
        cli_cp(config, args)
    if args.command == "param":
        cli_param(config, args)
    if args.command == "sessions":
        cli_sessions(config, args)
    if args.command == "forward":
        cli_forward(config, args)

    # Interactive / session commands require session-manager-plugin
    if args.command == "rdp":
        check_ssm_plugin(config.get("ssm_plugin_url"))
        hit = _resolve_single_target(config, args.target, args)
        if validate_credentials(hit["profile"], hit["region"]) is None:
            sys.exit(1)
        quick_rdp(hit["profile"], hit["region"], hit, config)
        sys.exit(0)

    if args.command == "sftp":
        check_ssm_plugin(config.get("ssm_plugin_url"))
        hit = _resolve_single_target(config, args.target, args)
        if validate_credentials(hit["profile"], hit["region"]) is None:
            sys.exit(1)
        quick_sftp(hit["profile"], hit["region"], hit, config=config)
        sys.exit(0)
    if args.command == "fav":
        check_ssm_plugin(config.get("ssm_plugin_url"))
        favorites = load_favorites()
        if not favorites:
            console.print("[yellow]⚠ No favorites saved yet.[/]")
            sys.exit(1)
        fav = favorites[0]
        if validate_credentials(fav["profile"], fav["region"]) is None:
            sys.exit(1)
        connect_to_instance(fav["profile"], fav["region"], fav["instance"], config=config)
        sys.exit(0)

    if args.command == "grid":
        check_ssm_plugin(config.get("ssm_plugin_url"))
        cli_grid(config, args)

    if args.command == "connect":
        check_ssm_plugin(config.get("ssm_plugin_url"))
        hit = _resolve_single_target(config, args.target, args)
        if validate_credentials(hit["profile"], hit["region"]) is None:
            sys.exit(1)
        connect_to_instance(hit["profile"], hit["region"], hit, config=config)
        sys.exit(0)

    # Legacy shortcut: -p <profile> -r <region> --search <query>
    if args.profile and args.region and args.search:
        check_ssm_plugin(config.get("ssm_plugin_url"))
        flow_connect(config, cli_args=args)
        sys.exit(0)

    if not sys.stdin.isatty():
        print(
            "error: interactive menu requires a TTY. Pass a subcommand "
            "(e.g. `ssmbox lookup`, `ssmbox run`, `ssmbox doctor`, or `ssmbox --help`).",
            file=sys.stderr,
        )
        parser.print_usage(sys.stderr)
        sys.exit(2)

    check_ssm_plugin(config.get("ssm_plugin_url"))
    _interactive_main_menu(config)
