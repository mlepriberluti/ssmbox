"""Configuration, atomic private file I/O, and runtime state storage for ssmbox."""

from __future__ import annotations

import configparser
import csv
import json
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from ssmbox import paths
from ssmbox.constants import (
    DEFAULT_SSM_PLUGIN_URL,
    MAX_GRID_HISTORY,
    MAX_RECENT,
    MAX_SEARCH_HISTORY,
    console,
)


def expand_yaml_env(val: Any) -> Any:
    """Recursively expand ``$VAR`` / ``${VAR}`` environment references in YAML values."""
    if isinstance(val, str):
        return os.path.expandvars(val)
    if isinstance(val, dict):
        return {k: expand_yaml_env(v) for k, v in val.items()}
    if isinstance(val, list):
        return [expand_yaml_env(v) for v in val]
    return val


# ── Private filesystem helpers ────────────────────────────────────────────────


def ensure_private_dir(directory: str | Path) -> Path:
    """Create ``directory`` and tighten it to ``0700`` on POSIX."""
    path = Path(directory)
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    return path


def _chmod_file(path: str | Path, mode: int = 0o600) -> None:
    if os.name == "nt":
        return
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def write_text_atomic(path: str | Path, content: str, mode: int = 0o600) -> None:
    """Atomically write UTF-8 text via a private temp file + fsync + replace."""
    target = Path(path)
    ensure_private_dir(target.parent)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".tmp-", suffix=target.suffix or ".tmp")
    try:
        _chmod_file(tmp, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        for attempt in range(5):
            try:
                os.replace(tmp, target)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.1)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_json_atomic(
    path: str | Path,
    data: Any,
    indent: int | None = 2,
    mode: int = 0o600,
) -> None:
    """Write JSON atomically with ``0600`` permissions (no partial writes on Ctrl+C)."""
    if indent is None:
        serialized = json.dumps(data, separators=(",", ":"))
    else:
        serialized = json.dumps(data, indent=indent)
    write_text_atomic(path, serialized, mode=mode)


def read_json(path: str | Path, default: Any) -> Any:
    target = Path(path)
    if not target.exists():
        return default
    try:
        with open(target, encoding="utf-8") as handle:
            return json.load(handle)
    except Exception:
        return default


# ── config.yaml ───────────────────────────────────────────────────────────────


def _infer_aws_default_regions() -> list[str]:
    """Infer sensible default regions from env or ``~/.aws/config`` (fallback: us-east-1)."""
    regions: list[str] = []
    for var in ("AWS_REGION", "AWS_DEFAULT_REGION"):
        val = (os.environ.get(var) or "").strip()
        if val and val not in regions:
            regions.append(val)

    aws_cfg = paths.aws_config_file()
    if aws_cfg.exists():
        parser = configparser.RawConfigParser()
        try:
            parser.read(aws_cfg, encoding="utf-8")
            for section in parser.sections():
                reg = parser.get(section, "region", fallback="").strip()
                if reg and reg not in regions:
                    regions.append(reg)
        except Exception:
            pass

    return regions or ["us-east-1"]


def default_config_dict() -> dict[str, Any]:
    """Return a clean zero-config default configuration dictionary."""
    inferred_regions = _infer_aws_default_regions()
    return {
        "default_region": inferred_regions[0],
        "regions": inferred_regions,
        "profiles": [],
        "cache_expiry_days": 14,
        "ssm_plugin_url": DEFAULT_SSM_PLUGIN_URL,
    }


def validate_config(config: Any) -> list[str]:
    """Validate a loaded config dict and return a list of error strings (empty if valid)."""
    if not isinstance(config, dict):
        return ["config root must be a YAML mapping"]
    errors: list[str] = []
    if "profiles" in config and config["profiles"] is not None:
        if not isinstance(config["profiles"], list) or not all(
            isinstance(p, str) and p.strip() for p in config["profiles"]
        ):
            errors.append("'profiles' must be a list of non-empty strings")
    if "regions" in config and config["regions"] is not None:
        if not isinstance(config["regions"], list) or not all(
            isinstance(r, str) and r.strip() for r in config["regions"]
        ):
            errors.append("'regions' must be a list of non-empty strings")
    if "cache_expiry_days" in config and config["cache_expiry_days"] is not None:
        val = config["cache_expiry_days"]
        if isinstance(val, bool) or not isinstance(val, int) or val < 1:
            errors.append("'cache_expiry_days' must be a positive integer")
    if "s3_buckets" in config and config["s3_buckets"] is not None:
        if not isinstance(config["s3_buckets"], dict):
            errors.append("'s3_buckets' must be a mapping of '<profile>/<region>: <bucket>'")
    if "ca_bundle" in config and config["ca_bundle"] is not None:
        if not isinstance(config["ca_bundle"], str):
            errors.append("'ca_bundle' must be a file path string")
    return errors


def load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Load ``config.yaml`` (or return zero-config defaults if absent)."""
    cfg_path = paths.config_file(config_path)
    if not cfg_path.exists():
        return default_config_dict()
    with open(cfg_path, encoding="utf-8") as handle:
        raw = yaml.safe_load(handle)
    if raw is None:
        return default_config_dict()
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid config in {cfg_path}: expected a YAML mapping")
    expanded = expand_yaml_env(raw)
    if not isinstance(expanded, dict):
        return default_config_dict()
    return expanded


def save_config(config: dict[str, Any], config_path: str | Path | None = None) -> bool:
    """Atomically write ``config`` to ``config.yaml`` with ``0600`` permissions."""
    cfg_path = paths.config_file(config_path)
    try:
        rendered = yaml.safe_dump(
            config,
            default_flow_style=False,
            sort_keys=False,
            allow_unicode=True,
        )
        write_text_atomic(cfg_path, rendered, mode=0o600)
        console.print(f"[green]✓ Config saved to {cfg_path}.[/]")
        return True
    except Exception as exc:
        console.print(f"[red]✗ Failed to save config: {exc}[/]")
        return False


def resolve_default_region(config: dict[str, Any] | None = None, explicit: str | None = None) -> str:
    """Resolve the effective AWS region (explicit flag -> config -> env -> regions[0] -> us-east-1)."""
    if explicit:
        return explicit
    cfg = config or {}
    if cfg.get("default_region"):
        return str(cfg["default_region"])
    for var in ("AWS_REGION", "AWS_DEFAULT_REGION"):
        val = (os.environ.get(var) or "").strip()
        if val:
            return val
    regions = cfg.get("regions") or []
    if regions:
        return str(regions[0])
    return _infer_aws_default_regions()[0]


# ── Block config loaders ──────────────────────────────────────────────────────

_SFTP_DEFAULTS: dict[str, Any] = {
    "candidate_users": ["ec2-user", "ubuntu", "admin", "rocky", "centos", "cloud-user"],
    "default_user": "",
    "ephemeral_sshd": True,
    "remote_port": 22,
    "local_port_base": 2222,
    "key_ttl_minutes": 30,
    "harden_key": True,
    "gui_clients": {"darwin": ["FileZilla", "Cyberduck"], "windows": ["WinSCP"]},
}


def load_sftp_config(config: dict[str, Any] | None) -> dict[str, Any]:
    """Return Quick SFTP settings, merging ``config.yaml``'s ``quick_sftp:`` block over defaults."""
    cfg = dict(_SFTP_DEFAULTS)
    cfg.update((config or {}).get("quick_sftp", {}) or {})
    return cfg


_GRID_DEFAULTS: dict[str, Any] = {
    "max_panes": 12,
    "default_terminals": 4,
    "terminal": "auto",
    "sync_panes": "auto",
}


def load_grid_config(config: dict[str, Any] | None) -> dict[str, Any]:
    cfg = dict(_GRID_DEFAULTS)
    cfg.update((config or {}).get("grid", {}) or {})
    try:
        cfg["max_panes"] = max(1, int(cfg["max_panes"]))
    except (TypeError, ValueError):
        cfg["max_panes"] = _GRID_DEFAULTS["max_panes"]
    try:
        cfg["default_terminals"] = max(1, min(int(cfg["default_terminals"]), cfg["max_panes"]))
    except (TypeError, ValueError):
        cfg["default_terminals"] = min(_GRID_DEFAULTS["default_terminals"], cfg["max_panes"])
    return cfg


_SHELL_DEFAULTS: dict[str, Any] = {
    "keepalive": True,
    "keepalive_seconds": 60,
    "auto_sudo": False,
}


def load_shell_config(config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return shell session settings, merging ``config.yaml``'s ``shell:`` block over defaults."""
    cfg = dict(_SHELL_DEFAULTS)
    cfg.update((config or {}).get("shell", {}) or {})
    cfg["keepalive"] = bool(cfg.get("keepalive", True))
    cfg["auto_sudo"] = bool(cfg.get("auto_sudo", False))
    try:
        cfg["keepalive_seconds"] = max(10, int(cfg["keepalive_seconds"]))
    except (TypeError, ValueError):
        cfg["keepalive_seconds"] = _SHELL_DEFAULTS["keepalive_seconds"]
    return cfg


# ── Recent connections ────────────────────────────────────────────────────────


def _strip_location(instance: dict[str, Any]) -> dict[str, Any]:
    """History/favorites keep profile/region beside the instance, not inside it."""
    return {k: v for k, v in instance.items() if k not in ("profile", "region", "ssm_ping")}


def load_history() -> list[dict[str, Any]]:
    data = read_json(paths.history_file(), [])
    if isinstance(data, dict) and "recent" not in data:
        return [data]
    if isinstance(data, dict):
        recent = data.get("recent", [])
        return recent if isinstance(recent, list) else []
    return data if isinstance(data, list) else []


def save_history(profile: str, region: str, instance: dict[str, Any]) -> None:
    recent = load_history()
    entry = {
        "profile": profile,
        "region": region,
        "instance": _strip_location(instance),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    recent = [r for r in recent if r.get("instance", {}).get("id") != instance["id"]]
    recent.insert(0, entry)
    recent = recent[:MAX_RECENT]
    try:
        write_json_atomic(paths.history_file(), {"recent": recent})
    except Exception as exc:
        console.print(f"[yellow]⚠ Could not save history: {exc}[/]")


# ── Favorites ─────────────────────────────────────────────────────────────────


def load_favorites() -> list[dict[str, Any]]:
    data = read_json(paths.favorites_file(), [])
    return data if isinstance(data, list) else []


def save_favorites(favorites: list[dict[str, Any]]) -> None:
    try:
        write_json_atomic(paths.favorites_file(), favorites)
    except Exception as exc:
        console.print(f"[yellow]⚠ Could not save favorites: {exc}[/]")


def add_favorite(
    profile: str, region: str, instance: dict[str, Any], *, quiet: bool = False
) -> None:
    favs = load_favorites()
    favs = [f for f in favs if f.get("instance", {}).get("id") != instance["id"]]
    favs.append({"profile": profile, "region": region, "instance": _strip_location(instance)})
    save_favorites(favs)
    if not quiet:
        console.print(f"[green]✓ Added {instance['name']} to favorites.[/]")


def remove_favorite(instance_id: str, *, quiet: bool = False) -> None:
    favs = load_favorites()
    favs = [f for f in favs if f.get("instance", {}).get("id") != instance_id]
    save_favorites(favs)
    if not quiet:
        console.print("[green]✓ Removed from favorites.[/]")


def is_favorite(instance_id: str) -> bool:
    return any(f.get("instance", {}).get("id") == instance_id for f in load_favorites())


# ── Audit log ─────────────────────────────────────────────────────────────────


def log_connection(
    profile: str,
    region: str,
    instance: dict[str, Any],
    mode: str,
    duration_seconds: float | None = None,
) -> None:
    """Append a connection event to the private ``0600`` CSV audit log."""
    try:
        target = paths.log_file()
        ensure_private_dir(target.parent)
        file_exists = target.exists() and target.stat().st_size > 0
        flags = os.O_CREAT | os.O_APPEND | os.O_WRONLY
        fd = os.open(str(target), flags, 0o600)
        try:
            _chmod_file(target, 0o600)
            with os.fdopen(fd, "a", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                if not file_exists:
                    writer.writerow([
                        "timestamp",
                        "profile",
                        "region",
                        "instance_name",
                        "instance_id",
                        "ip",
                        "mode",
                        "duration_s",
                    ])
                writer.writerow([
                    datetime.now(timezone.utc).isoformat(),
                    profile,
                    region,
                    instance.get("name", ""),
                    instance.get("id", ""),
                    instance.get("ip", ""),
                    mode,
                    int(duration_seconds) if duration_seconds is not None else "",
                ])
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
    except Exception:
        pass  # Best-effort, never interrupt the user


# ── Port presets ──────────────────────────────────────────────────────────────


def load_port_presets() -> list[dict[str, Any]]:
    data = read_json(paths.port_presets_file(), [])
    return data if isinstance(data, list) else []


def save_port_presets(presets: list[dict[str, Any]]) -> None:
    try:
        write_json_atomic(paths.port_presets_file(), presets)
    except Exception as exc:
        console.print(f"[yellow]⚠ Could not save port presets: {exc}[/]")


def add_port_preset(
    name: str,
    local_port: int,
    remote_port: int,
    remote_host: str | None = None,
    *,
    quiet: bool = False,
) -> None:
    presets = load_port_presets()
    preset: dict[str, Any] = {
        "name": name,
        "local_port": local_port,
        "remote_port": remote_port,
    }
    if remote_host:
        preset["remote_host"] = remote_host
    presets = [p for p in presets if p.get("name") != name]
    presets.append(preset)
    save_port_presets(presets)
    if not quiet:
        console.print(f"[green]✓ Preset '{name}' saved.[/]")


# ── Search history ────────────────────────────────────────────────────────────


def load_search_history() -> list[str]:
    data = read_json(paths.search_history_file(), [])
    return [t for t in data if isinstance(t, str)] if isinstance(data, list) else []


def save_search_term(term: str) -> None:
    """Add a search term to history (most recent first, case-insensitive dedupe)."""
    cleaned = (term or "").strip()
    if not cleaned:
        return
    history = load_search_history()
    history = [t for t in history if t.lower() != cleaned.lower()]
    history.insert(0, cleaned)
    history = history[:MAX_SEARCH_HISTORY]
    try:
        write_json_atomic(paths.search_history_file(), history)
    except Exception:
        pass


# ── Grid history ──────────────────────────────────────────────────────────────


def load_grid_history() -> list[dict[str, Any]]:
    data = read_json(paths.grid_history_file(), [])
    return data if isinstance(data, list) else []


def save_grid_history(instances: list[dict[str, Any]], terminals: int | None = None) -> None:
    """Remember a grid (its server set, and the terminal count for a one-server grid)."""
    servers: list[dict[str, Any]] = []
    seen = set()
    for inst in instances:
        iid = inst["id"]
        if iid in seen:
            continue
        seen.add(iid)
        servers.append({
            "profile": inst.get("profile"),
            "region": inst.get("region"),
            "instance": _strip_location(inst),
        })
    if not servers:
        return
    ids = [s["instance"]["id"] for s in servers]
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "servers": servers,
        "terminals": terminals if len(servers) == 1 else None,
    }
    history = [
        g
        for g in load_grid_history()
        if [s.get("instance", {}).get("id") for s in g.get("servers", [])] != ids
    ]
    history.insert(0, entry)
    try:
        write_json_atomic(paths.grid_history_file(), history[:MAX_GRID_HISTORY])
    except Exception:
        pass
