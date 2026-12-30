"""Environment, configuration, permission, and TLS diagnostics for ssmbox."""

from __future__ import annotations

import json
import os
import platform
import shutil
import sys
import warnings
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ssmbox import paths
from ssmbox.aws import aws_cli_banner, find_aws_cli_v2, find_shadowing_cli
from ssmbox.cabundle import configure_ca_bundle
from ssmbox.cache import count_cached_instances, get_cache_age_string, is_cache_valid, load_cache
from ssmbox.config import load_config, validate_config
from ssmbox.constants import console
from ssmbox.tls import truststore_is_injected


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    fatal: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "ok": self.ok,
            "fatal": self.fatal,
            "detail": self.detail,
        }


def _check_python() -> Check:
    version = platform.python_version()
    ok = sys.version_info >= (3, 10)
    return Check("Python", ok, f"{version} ({sys.executable})")


def _check_dependencies() -> list[Check]:
    checks: list[Check] = []
    for module in ("boto3", "botocore", "certifi", "prompt_toolkit", "yaml", "questionary", "rich"):
        try:
            __import__(module)
            checks.append(Check(module, True, "importable"))
        except ImportError as exc:
            checks.append(Check(module, False, f"not importable: {exc}"))

    try:
        __import__("xlsxwriter")
        checks.append(Check("xlsxwriter (optional)", True, "installed (Excel export enabled)", fatal=False))
    except ImportError:
        checks.append(
            Check(
                "xlsxwriter (optional)",
                True,
                "not installed (optional — install `ssmbox[excel]` for .xlsx export)",
                fatal=False,
            )
        )
    return checks


def _check_ssm_plugin() -> Check:
    plugin = shutil.which("session-manager-plugin")
    if plugin:
        return Check("session-manager-plugin", True, f"found at {plugin}")
    return Check(
        "session-manager-plugin",
        False,
        "not found on PATH (required for interactive shells, port forwarding, and SSM-SSH)",
        fatal=False,
    )


def _check_aws_cli() -> Check:
    v2 = find_aws_cli_v2()
    shadow = find_shadowing_cli()

    if v2 and not shadow:
        return Check("AWS CLI", True, f"{aws_cli_banner(v2)} at {v2}", fatal=False)
    if v2 and shadow:
        return Check(
            "AWS CLI",
            False,
            f"{aws_cli_banner(shadow)} at {shadow} shadows v2 at {v2} — remove v1 or fix PATH",
            fatal=False,
        )
    if shadow:
        return Check(
            "AWS CLI",
            False,
            f"{aws_cli_banner(shadow)} at {shadow} and no v2 found (needed for `aws sso login`)",
            fatal=False,
        )
    return Check(
        "AWS CLI",
        True,
        "not installed (optional — only needed for `aws sso login` and grid fallback)",
        fatal=False,
    )


def _check_config(config_path: Path) -> Check:
    if not config_path.exists():
        return Check(
            "config.yaml",
            True,
            f"not present at {config_path} (using zero-config defaults; run `ssmbox init` to customize)",
            fatal=False,
        )
    try:
        cfg = load_config(config_path)
    except Exception as exc:
        return Check("config.yaml", False, str(exc).replace("\n", " "))
    errors = validate_config(cfg)
    if errors:
        return Check("config.yaml", False, "; ".join(errors))
    profiles = cfg.get("profiles") or []
    regions = cfg.get("regions") or []
    return Check(
        "config.yaml",
        True,
        f"{len(profiles)} configured profile(s), {len(regions)} region(s) at {config_path}",
    )


def _check_permissions(config_path: Path) -> list[Check]:
    checks: list[Check] = []
    targets = (
        ("state dir", paths.state_dir(), 0o700),
        ("config.yaml", config_path, 0o600),
        ("instance cache", paths.cache_file(), 0o600),
        ("audit log", paths.log_file(), 0o600),
    )
    for label, path, want_mode in targets:
        if not path.exists():
            checks.append(Check(label, True, "not present yet", fatal=False))
            continue
        if os.name == "nt":
            checks.append(Check(label, True, f"present at {path}", fatal=False))
            continue
        mode = path.stat().st_mode & 0o777
        ok = (mode & 0o077) == 0
        checks.append(
            Check(label, ok, f"{oct(mode)} (want {oct(want_mode)}) at {path}", fatal=not ok)
        )
    return checks


def _check_cache(config_path: Path) -> Check:
    cache = load_cache()
    if cache is None:
        return Check(
            "Instance cache",
            True,
            f"no cache yet at {paths.cache_file()} — run `ssmbox cache refresh`",
            fatal=False,
        )
    try:
        cfg = load_config(config_path)
    except Exception:
        cfg = {}
    count = count_cached_instances(cache)
    age = get_cache_age_string()
    fresh = is_cache_valid(cfg)
    status = "fresh" if fresh else "stale"
    return Check(
        "Instance cache",
        True,
        f"{count} instance(s), {status} (updated {age}) at {paths.cache_file()}",
        fatal=False,
    )


def _check_tls(
    config_path: Path | None = None,
    bundle_override: str | None = None,
    no_bundle: bool = False,
) -> list[Check]:
    checks: list[Check] = []
    trust = configure_ca_bundle(
        config_path=config_path,
        bundle_override=bundle_override,
        no_bundle=no_bundle,
    )
    if trust.kind in ("explicit-bundle", "combined-bundle"):
        exists = trust.bundle is not None and os.path.exists(trust.bundle)
        checks.append(Check("TLS trust", exists, trust.describe() + ("" if exists else " (MISSING)")))
    else:
        checks.append(Check("TLS trust", True, trust.describe()))

    if truststore_is_injected():
        checks.append(
            Check(
                "TLS threading",
                True,
                "truststore active — concurrent AWS calls create per-thread clients",
                fatal=False,
            )
        )

    from urllib3.exceptions import InsecureRequestWarning

    armed = any(
        flt[0] == "error" and flt[2] is InsecureRequestWarning for flt in warnings.filters
    )
    checks.append(Check("TLS fail-closed", armed, "unverified requests raise instead of warning"))
    return checks


def _check_clock() -> Check:
    now = datetime.now(timezone.utc)
    return Check("Clock", True, f"{now.isoformat(timespec='seconds')} (UTC)", fatal=False)


def collect_checks(
    config_path: Path | None = None,
    bundle_override: str | None = None,
    no_bundle: bool = False,
) -> list[Check]:
    cfg_path = config_path if config_path is not None else paths.config_file()
    checks: list[Check] = [_check_python()]
    checks.extend(_check_dependencies())
    checks.append(_check_ssm_plugin())
    checks.append(_check_aws_cli())
    checks.append(_check_config(cfg_path))
    checks.extend(_check_permissions(cfg_path))
    checks.append(_check_cache(cfg_path))
    checks.extend(
        _check_tls(
            config_path=cfg_path,
            bundle_override=bundle_override,
            no_bundle=no_bundle,
        )
    )
    checks.append(_check_clock())
    return checks


def run_doctor(
    config_path: Path | None = None,
    bundle_override: str | None = None,
    no_bundle: bool = False,
    as_json: bool = False,
) -> int:
    """Run diagnostics and print text or JSON report. Returns exit code 0 or 1."""
    checks = collect_checks(
        config_path=config_path,
        bundle_override=bundle_override,
        no_bundle=no_bundle,
    )
    failures = sum(1 for c in checks if not c.ok and c.fatal)

    if as_json:
        payload = {
            "ok": failures == 0,
            "checks": [c.to_dict() for c in checks],
        }
        print(json.dumps(payload, indent=2))
        return 1 if failures else 0

    width = max(len(c.name) for c in checks)
    for check in checks:
        if check.ok:
            badge = "[green]ok  [/]"
        elif check.fatal:
            badge = "[red]FAIL[/]"
        else:
            badge = "[yellow]warn[/]"
        console.print(f"[{badge}] {check.name:<{width}}  {check.detail}")

    if failures:
        console.print(f"\n[red]✗ {failures} check(s) failed.[/]")
        return 1
    console.print("\n[green]✓ All critical checks passed.[/]")
    return 0
