"""Hardened single- and multi-instance SSM Run Command execution.

- Detects SSM's ~24,000-char stdout/stderr truncation and warns clearly.
- Enforces ``executionTimeout`` on the remote agent and calls ``CancelCommand`` on timeout.
- Surfaces real exit codes (``ResponseCode``) and SSM ``StatusDetails`` cleanly.
- Pre-checks SSM ``Online`` status before batch ``SendCommand`` so one offline host
  never fails a 50-host chunk.
- Executes cross-account / cross-region batches in parallel with optional concurrency cap.
- Supports per-OS command formatting so mixed Linux/Windows fleets quote safely.
"""

from __future__ import annotations

import re
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any, TextIO

from rich.markup import escape
from rich.panel import Panel

from ssmbox.aws import get_ssm_info, make_client, validate_credentials
from ssmbox.config import log_connection
from ssmbox.constants import console
from ssmbox.helpers import detect_platform

MAX_INLINE_OUTPUT_CHARS = 24000
DEFAULT_COMMAND_TIMEOUT = 180
DEFAULT_POLL_INTERVAL = 2.0

FINAL_STATES = (
    "Success",
    "Failed",
    "Cancelled",
    "TimedOut",
    "Cancelling",
    "Undeliverable",
    "Terminated",
    "DeliveryTimedOut",
    "ExecutionTimedOut",
)

_DURATION_PART_RE = re.compile(r"(\d+)\s*([hms]?)", re.IGNORECASE)


def parse_duration_seconds(value: Any, default: int = DEFAULT_COMMAND_TIMEOUT) -> int:
    """Parse seconds or duration strings (``120``, ``5m``, ``1h30m``, ``90s``) into seconds >= 1."""
    if value is None or value == "":
        return int(default)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        secs = int(value)
        if secs < 1:
            raise ValueError("timeout must be at least 1 second")
        return secs
    text = str(value).strip()
    if text.isdigit():
        secs = int(text)
        if secs < 1:
            raise ValueError("timeout must be at least 1 second")
        return secs
    pos = 0
    total = 0
    multipliers = {"": 1, "s": 1, "m": 60, "h": 3600}
    for match in _DURATION_PART_RE.finditer(text):
        if match.start() != pos or not match.group(0):
            break
        amount = int(match.group(1))
        unit = match.group(2).lower()
        total += amount * multipliers[unit]
        pos = match.end()
    if pos != len(text) or total < 1:
        raise ValueError(
            f"invalid timeout {value!r}: expected seconds (e.g. '120') or duration (e.g. '5m', '90s')"
        )
    return total


@dataclass
class CommandResult:
    instance_id: str
    name: str
    profile: str = ""
    region: str = ""
    status: str = ""
    status_details: str = ""
    exit_code: int = -1
    stdout: str = ""
    stderr: str = ""
    truncated: bool = False
    error: str = ""
    command_id: str = ""

    @property
    def label(self) -> str:
        return self.name if self.name and self.name != "N/A" else self.instance_id

    @property
    def ok(self) -> bool:
        return self.status == "Success" and not self.error and self.exit_code == 0

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "instance_id": self.instance_id,
            "name": self.name,
            "profile": self.profile,
            "region": self.region,
            "status": self.status,
            "exit_code": self.exit_code,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "truncated": self.truncated,
        }
        if self.status_details:
            data["status_details"] = self.status_details
        if self.error:
            data["error"] = self.error
        if self.command_id:
            data["command_id"] = self.command_id
        return data


def run_document_for(instance: dict[str, Any]) -> str:
    """SSM document for an ad-hoc command: PowerShell on Windows, shell elsewhere."""
    return "AWS-RunPowerShellScript" if detect_platform(instance) == "Windows" else "AWS-RunShellScript"


def is_truncation_hit(stdout: str | None, stderr: str | None) -> bool:
    """True when either stream reached SSM's ~24,000-character inline limit."""
    return (
        len(stdout or "") >= MAX_INLINE_OUTPUT_CHARS
        or len(stderr or "") >= MAX_INLINE_OUTPUT_CHARS
    )


def format_status_error(instance_id: str, status: str, status_details: str = "") -> str:
    """Human-readable error message for SSM terminal statuses without a real script exit code."""
    info = f"status: {status}"
    if status_details and status_details != status:
        info += f", details: {status_details}"
    if status in ("TimedOut", "DeliveryTimedOut", "ExecutionTimedOut"):
        return f"command timed out on {instance_id} ({info})"
    if status in ("Cancelled", "Cancelling"):
        return f"command was cancelled on {instance_id} ({info})"
    if status == "Undeliverable":
        return f"command was not delivered to {instance_id} ({info}) — is the SSM agent running?"
    if status == "Terminated":
        return f"command was terminated on {instance_id} ({info})"
    return f"command did not complete on {instance_id} ({info})"


def cancel_command_best_effort(ssm_client: Any, command_id: str, instance_ids: list[str]) -> None:
    """Ask SSM to cancel a command that outlived the client-side timeout."""
    if not ssm_client or not command_id or not instance_ids:
        return
    if not hasattr(ssm_client, "cancel_command"):
        return
    try:
        ssm_client.cancel_command(CommandId=command_id, InstanceIds=list(instance_ids))
    except Exception:
        pass


def wait_for_invocations(
    ssm_client: Any,
    command_id: str,
    instance_ids: list[str],
    timeout: float = DEFAULT_COMMAND_TIMEOUT,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
    on_done: Callable[[str, dict[str, Any]], None] | None = None,
    cancel_on_timeout: bool = True,
) -> dict[str, dict[str, Any] | None]:
    """Poll ``get_command_invocation`` until every instance finishes or ``timeout`` passes."""
    pending = list(instance_ids)
    results: dict[str, dict[str, Any] | None] = dict.fromkeys(instance_ids)
    deadline = time.time() + max(1.0, float(timeout))
    not_found_exc = getattr(getattr(ssm_client, "exceptions", None), "InvocationDoesNotExist", None)

    while pending and time.time() < deadline:
        sleep_for = min(float(poll_interval), max(0.05, deadline - time.time()))
        if sleep_for > 0:
            time.sleep(sleep_for)
        for iid in list(pending):
            try:
                inv = ssm_client.get_command_invocation(CommandId=command_id, InstanceId=iid)
            except Exception as exc:
                if not_found_exc is not None and isinstance(exc, not_found_exc):
                    continue
                if type(exc).__name__ == "InvocationDoesNotExist":
                    continue
                inv = {"Status": "Failed", "ResponseCode": -1, "StandardErrorContent": str(exc)}
            results[iid] = inv
            if inv.get("Status") in FINAL_STATES:
                pending.remove(iid)
                if on_done:
                    on_done(iid, inv)

    if pending:
        if cancel_on_timeout:
            cancel_command_best_effort(ssm_client, command_id, pending)
        for iid in list(pending):
            prev = results.get(iid) or {}
            timed_out_inv = {
                "Status": "TimedOut",
                "StatusDetails": f"Client timed out after {int(timeout)}s",
                "ResponseCode": -1,
                "StandardOutputContent": prev.get("StandardOutputContent", ""),
                "StandardErrorContent": prev.get("StandardErrorContent", ""),
            }
            results[iid] = timed_out_inv
            if on_done:
                on_done(iid, timed_out_inv)

    return results


def invocation_to_result(
    instance: dict[str, Any],
    inv: dict[str, Any] | None,
    command_id: str = "",
) -> CommandResult:
    """Convert a raw boto3 ``get_command_invocation`` dict into a ``CommandResult``."""
    iid = instance["id"]
    name = str(instance.get("name", iid))
    profile = str(instance.get("profile", ""))
    region = str(instance.get("region", ""))

    if not inv:
        return CommandResult(
            instance_id=iid,
            name=name,
            profile=profile,
            region=region,
            status="NoResponse",
            exit_code=-1,
            error=format_status_error(iid, "NoResponse"),
            command_id=command_id,
        )

    status = inv.get("Status", "Unknown")
    status_details = inv.get("StatusDetails", "")
    stdout = inv.get("StandardOutputContent") or ""
    stderr = inv.get("StandardErrorContent") or ""
    raw_rc = inv.get("ResponseCode")
    try:
        exit_code = int(raw_rc) if raw_rc is not None else (0 if status == "Success" else -1)
    except (TypeError, ValueError):
        exit_code = -1

    truncated = is_truncation_hit(stdout, stderr)
    error = ""
    if status != "Success":
        if status == "Failed" and exit_code != -1:
            error = ""
        else:
            error = format_status_error(iid, status, status_details)

    return CommandResult(
        instance_id=iid,
        name=name,
        profile=profile,
        region=region,
        status=status,
        status_details=status_details,
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        truncated=truncated,
        error=error,
        command_id=command_id,
    )


def execute_command_single(
    session: Any,
    region: str,
    instance: dict[str, Any],
    command: str,
    profile: str = "",
    timeout: int = DEFAULT_COMMAND_TIMEOUT,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
) -> CommandResult:
    """Send a command to one instance with ``executionTimeout`` and auto-cancel on timeout."""
    timeout_s = max(1, int(timeout))
    delivery_timeout = max(30, min(timeout_s, 3600))
    inst_full = {**instance, "profile": profile or instance.get("profile", ""), "region": region}
    try:
        ssm_client = make_client(session, "ssm", region_name=region)
        resp = ssm_client.send_command(
            InstanceIds=[instance["id"]],
            DocumentName=run_document_for(inst_full),
            Parameters={
                "commands": [command],
                "executionTimeout": [str(timeout_s)],
            },
            TimeoutSeconds=delivery_timeout,
        )
        command_id = resp["Command"]["CommandId"]
    except Exception as exc:
        return CommandResult(
            instance_id=instance["id"],
            name=str(instance.get("name", instance["id"])),
            profile=str(inst_full["profile"]),
            region=region,
            status="Error",
            exit_code=-1,
            error=f"failed to send command: {exc}",
        )

    invocations = wait_for_invocations(
        ssm_client,
        command_id,
        [instance["id"]],
        timeout=timeout_s,
        poll_interval=poll_interval,
        cancel_on_timeout=True,
    )
    return invocation_to_result(inst_full, invocations.get(instance["id"]), command_id=command_id)


def execute_command_batch(
    _config: dict[str, Any],
    instances: list[dict[str, Any]],
    command: str | Callable[[bool], str],
    timeout: int = DEFAULT_COMMAND_TIMEOUT,
    concurrency: int = 0,
    skip_offline: bool = True,
    on_done: Callable[[CommandResult], None] | None = None,
    on_skipped: Callable[[dict[str, Any], str], None] | None = None,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
    session_provider: Any = None,
    ssm_info_provider: Any = None,
) -> tuple[list[CommandResult], list[tuple[dict[str, Any], str]]]:
    """Run ``command`` across many instances (spanning accounts, regions, and OSes).

    ``command`` may be a plain string or a callable ``(is_windows: bool) -> str``
    so mixed Linux/Windows fleets get OS-appropriate shell quoting.
    """
    timeout_s = max(1, int(timeout))
    delivery_timeout = max(30, min(timeout_s, 3600))
    get_session = session_provider or validate_credentials
    get_info = ssm_info_provider or get_ssm_info

    index_by_id = {inst["id"]: idx for idx, inst in enumerate(instances)}
    ordered_results: dict[str, CommandResult] = {}
    skipped: list[tuple[dict[str, Any], str]] = []
    done_lock = threading.Lock()

    def _record(res: CommandResult) -> None:
        with done_lock:
            ordered_results[res.instance_id] = res
            if on_done:
                on_done(res)

    by_pr: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for inst in instances:
        by_pr.setdefault((inst["profile"], inst["region"]), []).append(inst)

    sessions: dict[tuple[str, str], Any] = {}
    online_groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for (profile, region), members in by_pr.items():
        session = get_session(profile, region)
        if session is None:
            for member in members:
                _record(
                    CommandResult(
                        instance_id=member["id"],
                        name=str(member.get("name", member["id"])),
                        profile=profile,
                        region=region,
                        status="AuthFailed",
                        exit_code=-1,
                        error=f"authentication failed for {profile}/{region}",
                    )
                )
            continue
        sessions[(profile, region)] = session

        active_members = members
        if skip_offline:
            info_map = get_info(session, region, [m["id"] for m in members])
            active_members = []
            for member in members:
                ping = (info_map.get(member["id"]) or {}).get("ping", "Unknown")
                if ping != "Online":
                    skipped.append((member, ping))
                    if on_skipped:
                        on_skipped(member, ping)
                else:
                    active_members.append(member)

        for member in active_members:
            doc = run_document_for(member)
            online_groups.setdefault((profile, region, doc), []).append(member)

    chunk_size = 1 if concurrency and concurrency > 0 else 50
    tasks: list[tuple[str, str, str, list[dict[str, Any]]]] = []
    for (profile, region, doc), members in online_groups.items():
        for idx in range(0, len(members), chunk_size):
            tasks.append((profile, region, doc, members[idx : idx + chunk_size]))

    def _run_chunk(task: tuple[str, str, str, list[dict[str, Any]]]) -> None:
        profile, region, doc, chunk = task
        is_win = doc == "AWS-RunPowerShellScript"
        cmd_str = command(is_win) if callable(command) else command
        session = sessions[(profile, region)]
        ssm_client = make_client(session, "ssm", region_name=region)
        by_id = {m["id"]: m for m in chunk}
        try:
            resp = ssm_client.send_command(
                InstanceIds=[m["id"] for m in chunk],
                DocumentName=doc,
                Parameters={
                    "commands": [cmd_str],
                    "executionTimeout": [str(timeout_s)],
                },
                TimeoutSeconds=delivery_timeout,
            )
            command_id = resp["Command"]["CommandId"]
        except Exception as exc:
            for member in chunk:
                _record(
                    CommandResult(
                        instance_id=member["id"],
                        name=str(member.get("name", member["id"])),
                        profile=profile,
                        region=region,
                        status="Error",
                        exit_code=-1,
                        error=f"failed to send command: {exc}",
                    )
                )
            return

        def _on_inv_done(iid: str, inv: dict[str, Any]) -> None:
            _record(invocation_to_result(by_id[iid], inv, command_id=command_id))

        wait_for_invocations(
            ssm_client,
            command_id,
            [m["id"] for m in chunk],
            timeout=timeout_s,
            poll_interval=poll_interval,
            on_done=_on_inv_done,
            cancel_on_timeout=True,
        )
        for member in chunk:
            log_connection(profile, region, member, f"batch_cmd:{cmd_str[:50]}")

    if tasks:
        max_workers = (
            min(concurrency, len(tasks))
            if concurrency and concurrency > 0
            else min(16, len(tasks))
        )
        with ThreadPoolExecutor(max_workers=max(1, max_workers)) as executor:
            futures = [executor.submit(_run_chunk, t) for t in tasks]
            for fut in as_completed(futures):
                fut.result()

    ordered = [
        ordered_results[inst["id"]]
        for inst in sorted(instances, key=lambda x: index_by_id[x["id"]])
        if inst["id"] in ordered_results
    ]
    return ordered, skipped


def print_command_panel(result: CommandResult) -> None:
    """Display a single ``CommandResult`` as a Rich Panel (interactive UX)."""
    title_base = escape(f"{result.label} ({result.instance_id})")
    if result.ok:
        console.print(
            Panel(
                result.stdout or "(no output)",
                title=f"[green]✓ {title_base}[/]",
                border_style="green",
            )
        )
        if result.stderr:
            console.print(
                Panel(result.stderr, title=f"[yellow]stderr — {title_base}[/]", border_style="yellow")
            )
    else:
        status_note = f"{result.status}"
        if result.exit_code != -1 and result.status == "Failed":
            status_note = f"exit {result.exit_code}"
        parts = [p for p in (result.error, result.stderr.rstrip(), result.stdout.rstrip()) if p]
        body = "\n".join(parts) or "(no output)"
        console.print(
            Panel(body, title=f"[red]✗ {title_base} — {escape(status_note)}[/]", border_style="red")
        )

    if result.truncated:
        console.print(
            f"[yellow]⚠ warning ({escape(result.label)}): output truncated at "
            f"~{MAX_INLINE_OUTPUT_CHARS:,} chars (SSM limit). "
            "Redirect output to a file and download via S3/SSH for full output.[/]"
        )


def print_command_stream(
    result: CommandResult,
    prefix: bool = False,
    out_stream: TextIO | None = None,
    err_stream: TextIO | None = None,
) -> None:
    """Print a ``CommandResult`` in CLI/pipe-friendly form (optional ``[host] `` line prefix)."""
    out = out_stream or sys.stdout
    err = err_stream or sys.stderr
    tag = f"[{result.label}] " if prefix else ""

    if result.stdout:
        for line in result.stdout.splitlines(keepends=True):
            out.write(f"{tag}{line}")
        if not result.stdout.endswith("\n"):
            out.write("\n")
        out.flush()
    if result.stderr:
        for line in result.stderr.splitlines(keepends=True):
            err.write(f"{tag}{line}")
        if not result.stderr.endswith("\n"):
            err.write("\n")
        err.flush()
    if result.error:
        err.write(f"{tag}error: {result.error}\n")
        err.flush()
    if result.truncated:
        err.write(
            f"{tag}warning: output truncated at ~{MAX_INLINE_OUTPUT_CHARS:,} chars (SSM limit); "
            "redirect to a file and transfer via S3/SSH for full output.\n"
        )
        err.flush()
