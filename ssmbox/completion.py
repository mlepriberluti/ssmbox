"""Shell tab-completion generator and fast cache-backed dynamic completer.

Generates completion scripts for bash, zsh, fish, and PowerShell. Scripts call
``ssmbox --_complete <kind> <prefix>`` to complete subcommands, flags, cached
server names, AWS profiles, regions, port presets, and docs topics with zero
AWS API latency.
"""

from __future__ import annotations

from typing import Any

from ssmbox.cache import load_cache
from ssmbox.config import load_config, load_port_presets
from ssmbox.constants import AWS_REGIONS
from ssmbox.docs import DOC_TOPIC_SLUGS

SUPPORTED_SHELLS = ("bash", "zsh", "fish", "powershell")

SUBCOMMANDS = (
    "connect",
    "grid",
    "lookup",
    "run",
    "forward",
    "cp",
    "rdp",
    "sftp",
    "param",
    "sessions",
    "fav",
    "favorite",
    "preset",
    "state",
    "cache",
    "export",
    "init",
    "doctor",
    "completion",
    "docs",
)

ALL_FLAGS = (
    "--profile", "-p",
    "--region", "-r",
    "--output", "-o",
    "--timeout", "-t",
    "--debug", "-d",
    "--config",
    "--ca-bundle",
    "--no-ca-bundle",
    "--version", "-V",
    "--tag",
    "--platform",
    "--concurrency",
    "--search",
    "--count",
    "--local",
    "--remote",
    "--preset",
    "--via",
    "--s3-bucket",
    "--keep-staging",
    "--param-type",
    "--recursive",
    "--overwrite",
    "--format",
    "--output-file",
    "--help",
    # Legacy flag aliases
    "--connect",
    "--lookup",
    "--grid",
    "--grid-count",
    "--run",
    "--forward",
    "--cp",
    "--param",
    "--sessions",
    "--terminate-session",
    "--fav",
    "--refresh-cache",
    "--export-excel",
    "--doctor",
    "--completion",
    "--docs",
    "--examples",
)

MAX_SERVER_COMPLETIONS = 500


def _filter_prefix(items: Any, prefix: str) -> list[str]:
    q = (prefix or "").strip().lower()
    unique: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not item or item in seen:
            continue
        seen.add(item)
        unique.append(item)
    if not q:
        return sorted(unique, key=str.lower)
    starts = [x for x in unique if x.lower().startswith(q)]
    contains = [x for x in unique if q in x.lower() and not x.lower().startswith(q)]
    return sorted(starts, key=str.lower) + sorted(contains, key=str.lower)


def complete_candidates(
    kind: str,
    prefix: str = "",
    config: dict[str, Any] | None = None,
) -> list[str]:
    """Return completion candidates from local cache/config (zero AWS calls)."""
    cfg = config if config is not None else load_config()
    if kind == "subcommands":
        return _filter_prefix(SUBCOMMANDS, prefix)
    if kind == "servers":
        cache = load_cache() or {}
        names: list[str] = []
        for regions in (cache.get("instances") or {}).values():
            for insts in regions.values():
                for inst in insts:
                    name = inst.get("name")
                    if name and name != "N/A":
                        names.append(str(name))
        return _filter_prefix(names, prefix)[:MAX_SERVER_COMPLETIONS]
    if kind == "profiles":
        profiles = list(cfg.get("profiles") or [])
        if not profiles:
            try:
                from ssmbox.aws import get_profiles

                profiles = list(get_profiles())
            except Exception:
                profiles = []
        return _filter_prefix(profiles, prefix)
    if kind == "regions":
        regions = list(cfg.get("regions") or []) or list(AWS_REGIONS)
        return _filter_prefix(regions, prefix)
    if kind == "presets":
        presets = [p.get("name", "") for p in load_port_presets() if p.get("name")]
        return _filter_prefix(presets, prefix)
    if kind == "docs":
        return _filter_prefix(("all", "list", *DOC_TOPIC_SLUGS), prefix)
    if kind == "flags":
        return _filter_prefix(ALL_FLAGS, prefix)
    return []


def generate_completion_script(shell: str, prog: str = "ssmbox") -> str:
    """Return a shell completion script for bash, zsh, fish, or powershell."""
    sh = (shell or "").strip().lower()
    if sh not in SUPPORTED_SHELLS:
        raise ValueError(
            f"unsupported shell {shell!r}: expected one of {', '.join(SUPPORTED_SHELLS)}"
        )

    if sh == "bash":
        return f"""# Bash completion for {prog}
# Load once:    source <({prog} completion bash)
# Persist:      echo 'source <({prog} completion bash)' >> ~/.bashrc

_ssmbox_completions() {{
    local cur prev opts
    COMPREPLY=()
    cur="${{COMP_WORDS[COMP_CWORD]}}"
    prev="${{COMP_WORDS[COMP_CWORD-1]}}"

    if [[ $COMP_CWORD -eq 1 && "$cur" != -* ]]; then
        opts="$({prog} --_complete subcommands "$cur" 2>/dev/null)"
        COMPREPLY=( $(compgen -W "$opts" -- "$cur") )
        return 0
    fi

    case "$prev" in
        connect|lookup|grid|run|forward|--connect|--lookup|--grid|--run|--forward|--search)
            opts="$({prog} --_complete servers "$cur" 2>/dev/null)"
            COMPREPLY=( $(compgen -W "$opts" -- "$cur") )
            return 0
            ;;
        --profile|-p)
            opts="$({prog} --_complete profiles "$cur" 2>/dev/null)"
            COMPREPLY=( $(compgen -W "$opts" -- "$cur") )
            return 0
            ;;
        --region|-r)
            opts="$({prog} --_complete regions "$cur" 2>/dev/null)"
            COMPREPLY=( $(compgen -W "$opts" -- "$cur") )
            return 0
            ;;
        --preset)
            opts="$({prog} --_complete presets "$cur" 2>/dev/null)"
            COMPREPLY=( $(compgen -W "$opts" -- "$cur") )
            return 0
            ;;
        --platform)
            COMPREPLY=( $(compgen -W "linux windows" -- "$cur") )
            return 0
            ;;
        --output|-o)
            COMPREPLY=( $(compgen -W "text json" -- "$cur") )
            return 0
            ;;
        --via)
            COMPREPLY=( $(compgen -W "auto inband ssh s3" -- "$cur") )
            return 0
            ;;
        param|--param)
            COMPREPLY=( $(compgen -W "get list put delete" -- "$cur") )
            return 0
            ;;
        cache)
            COMPREPLY=( $(compgen -W "refresh status clear" -- "$cur") )
            return 0
            ;;
        sessions)
            COMPREPLY=( $(compgen -W "list terminate" -- "$cur") )
            return 0
            ;;
        --format)
            COMPREPLY=( $(compgen -W "xlsx csv json" -- "$cur") )
            return 0
            ;;
        --param-type)
            COMPREPLY=( $(compgen -W "String StringList SecureString" -- "$cur") )
            return 0
            ;;
        completion|--completion)
            COMPREPLY=( $(compgen -W "bash zsh fish powershell" -- "$cur") )
            return 0
            ;;
        docs|--docs|--examples)
            opts="$({prog} --_complete docs "$cur" 2>/dev/null)"
            COMPREPLY=( $(compgen -W "$opts" -- "$cur") )
            return 0
            ;;
    esac

    if [[ "$cur" == -* ]]; then
        opts="$({prog} --_complete flags "$cur" 2>/dev/null)"
        COMPREPLY=( $(compgen -W "$opts" -- "$cur") )
        return 0
    fi
}}

complete -F _ssmbox_completions {prog}
"""

    if sh == "zsh":
        return f"""#compdef {prog}
# Zsh completion for {prog}
# Load once:    source <({prog} completion zsh)
# Persist:      echo 'source <({prog} completion zsh)' >> ~/.zshrc

_ssmbox() {{
    local cur prev
    cur="${{words[CURRENT]}}"
    prev="${{words[CURRENT-1]}}"
    local -a candidates

    if [[ $CURRENT -eq 2 && "$cur" != -* ]]; then
        candidates=(${{(f)"$({prog} --_complete subcommands "$cur" 2>/dev/null)"}})
        compadd -a candidates
        return
    fi

    case "$prev" in
        connect|lookup|grid|run|forward|--connect|--lookup|--grid|--run|--forward|--search)
            candidates=(${{(f)"$({prog} --_complete servers "$cur" 2>/dev/null)"}})
            compadd -a candidates
            return
            ;;
        --profile|-p)
            candidates=(${{(f)"$({prog} --_complete profiles "$cur" 2>/dev/null)"}})
            compadd -a candidates
            return
            ;;
        --region|-r)
            candidates=(${{(f)"$({prog} --_complete regions "$cur" 2>/dev/null)"}})
            compadd -a candidates
            return
            ;;
        --preset)
            candidates=(${{(f)"$({prog} --_complete presets "$cur" 2>/dev/null)"}})
            compadd -a candidates
            return
            ;;
        --platform)
            compadd linux windows
            return
            ;;
        --output|-o)
            compadd text json
            return
            ;;
        --via)
            compadd auto inband ssh s3
            return
            ;;
        param|--param)
            compadd get list put delete
            return
            ;;
        cache)
            compadd refresh status clear
            return
            ;;
        sessions)
            compadd list terminate
            return
            ;;
        --format)
            compadd xlsx csv json
            return
            ;;
        --param-type)
            compadd String StringList SecureString
            return
            ;;
        completion|--completion)
            compadd bash zsh fish powershell
            return
            ;;
        docs|--docs|--examples)
            candidates=(${{(f)"$({prog} --_complete docs "$cur" 2>/dev/null)"}})
            compadd -a candidates
            return
            ;;
    esac

    if [[ "$cur" == -* ]]; then
        candidates=(${{(f)"$({prog} --_complete flags "$cur" 2>/dev/null)"}})
        compadd -a candidates
        return
    fi

    _files
}}

compdef _ssmbox {prog}
"""

    if sh == "fish":
        return f"""# Fish completion for {prog}
# Load once:    {prog} completion fish | source
# Persist:      {prog} completion fish > ~/.config/fish/completions/{prog}.fish

complete -c {prog} -n "__fish_use_subcommand" -a "({prog} --_complete subcommands (commandline -ct) 2>/dev/null)"
complete -c {prog} -n "__fish_seen_subcommand_from connect lookup grid run forward" -a "({prog} --_complete servers (commandline -ct) 2>/dev/null)"
complete -c {prog} -n "__fish_seen_subcommand_from cache" -a "refresh status clear"
complete -c {prog} -n "__fish_seen_subcommand_from param" -a "get list put delete"
complete -c {prog} -n "__fish_seen_subcommand_from sessions" -a "list terminate"
complete -c {prog} -n "__fish_seen_subcommand_from completion" -a "bash zsh fish powershell"
complete -c {prog} -n "__fish_seen_subcommand_from docs" -a "({prog} --_complete docs (commandline -ct) 2>/dev/null)"

complete -c {prog} -s p -l profile -r -a "({prog} --_complete profiles (commandline -ct) 2>/dev/null)" -d "AWS profile"
complete -c {prog} -s r -l region -r -a "({prog} --_complete regions (commandline -ct) 2>/dev/null)" -d "AWS region"
complete -c {prog} -s o -l output -r -a "text json" -d "Output format"
complete -c {prog} -s t -l timeout -r -d "Command timeout (e.g. 180 or 5m)"
complete -c {prog} -s d -l debug -d "Enable redacted AWS HTTP debug logs"
complete -c {prog} -l tag -r -d "Filter by tag (KEY=VALUE or KEY)"
complete -c {prog} -l platform -r -a "linux windows" -d "Filter by platform"
complete -c {prog} -l preset -r -a "({prog} --_complete presets (commandline -ct) 2>/dev/null)" -d "Saved port-forward preset"
complete -c {prog} -l via -r -a "auto inband ssh s3" -d "File transfer transport"
complete -c {prog} -l format -r -a "xlsx csv json" -d "Export format"
complete -c {prog} -l param-type -r -a "String StringList SecureString" -d "Parameter type"
"""

    return f"""# PowerShell completion for {prog}
# Load once:    {prog} completion powershell | Out-String | Invoke-Expression

Register-ArgumentCompleter -Native -CommandName '{prog}' -ScriptBlock {{
    param($wordToComplete, $commandAst, $cursorPosition)
    $elements = $commandAst.CommandElements
    $prev = if ($elements.Count -ge 2) {{ $elements[$elements.Count - 2].Extent.Text }} else {{ "" }}

    if ($elements.Count -le 2 -and $wordToComplete -notlike '-*') {{
        $items = & {prog} --_complete subcommands $wordToComplete 2>$null
    }} else {{
        $items = switch ($prev) {{
            {{ $_ -in 'connect','lookup','grid','run','forward','--connect','--lookup','--grid','--run','--forward','--search' }} {{
                & {prog} --_complete servers $wordToComplete 2>$null
            }}
            {{ $_ -in '--profile','-p' }} {{
                & {prog} --_complete profiles $wordToComplete 2>$null
            }}
            {{ $_ -in '--region','-r' }} {{
                & {prog} --_complete regions $wordToComplete 2>$null
            }}
            '--preset' {{
                & {prog} --_complete presets $wordToComplete 2>$null
            }}
            '--platform' {{ @('linux', 'windows') | Where-Object {{ $_ -like "$wordToComplete*" }} }}
            {{ $_ -in '--output','-o' }} {{ @('text', 'json') | Where-Object {{ $_ -like "$wordToComplete*" }} }}
            '--via' {{ @('auto', 'inband', 'ssh', 's3') | Where-Object {{ $_ -like "$wordToComplete*" }} }}
            {{ $_ -in 'param','--param' }} {{ @('get', 'list', 'put', 'delete') | Where-Object {{ $_ -like "$wordToComplete*" }} }}
            'cache' {{ @('refresh', 'status', 'clear') | Where-Object {{ $_ -like "$wordToComplete*" }} }}
            'sessions' {{ @('list', 'terminate') | Where-Object {{ $_ -like "$wordToComplete*" }} }}
            '--format' {{ @('xlsx', 'csv', 'json') | Where-Object {{ $_ -like "$wordToComplete*" }} }}
            '--param-type' {{ @('String', 'StringList', 'SecureString') | Where-Object {{ $_ -like "$wordToComplete*" }} }}
            {{ $_ -in 'completion','--completion' }} {{ @('bash', 'zsh', 'fish', 'powershell') | Where-Object {{ $_ -like "$wordToComplete*" }} }}
            {{ $_ -in 'docs','--docs','--examples' }} {{
                & {prog} --_complete docs $wordToComplete 2>$null
            }}
            default {{
                if ($wordToComplete -like '-*') {{
                    & {prog} --_complete flags $wordToComplete 2>$null
                }}
            }}
        }}
    }}

    foreach ($item in $items) {{
        [System.Management.Automation.CompletionResult]::new($item, $item, 'ParameterValue', $item)
    }}
}}
"""
