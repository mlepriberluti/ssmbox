"""File transfer engines for ssmbox: in-band SSM (base64) and S3-staged transfers.

Supports both Linux/macOS (``AWS-RunShellScript``) and Windows
(``AWS-RunPowerShellScript``) targets, with Rich transfer progress bars,
Windows drive-letter-aware ``cp`` path parsing, unique temporary staging paths,
optional ``--keep-staging``, and interactive S3 archive downloads.
"""

from __future__ import annotations

import base64
import contextlib
import os
import posixpath
import sys
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)

from ssmbox.aws import make_client
from ssmbox.commands import DEFAULT_POLL_INTERVAL, execute_command_single
from ssmbox.config import log_connection
from ssmbox.constants import console
from ssmbox.helpers import detect_platform

# 24,576 base64 chars = 18,432 raw bytes per chunk: stays under SSM SendCommand limits.
INBAND_CHUNK_CHARS = 24576
INBAND_MAX_UPLOAD_BYTES = 2 * 1024 * 1024  # ~2 MB practical limit
INBAND_MAX_DOWNLOAD_HINT = "~18 KB raw (~24,000 base64 chars)"


@dataclass
class TransferResult:
    direction: str
    source: str
    destination: str
    bytes: int
    via: str
    chunks: int = 0
    staging_url: str = ""
    kept_staging: bool = False

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "direction": self.direction,
            "source": self.source,
            "destination": self.destination,
            "bytes": self.bytes,
            "via": self.via,
        }
        if self.chunks:
            data["chunks"] = self.chunks
        if self.staging_url:
            data["staging_url"] = self.staging_url
        if self.kept_staging:
            data["kept_staging"] = True
        return data


def clean_path_input(raw_path: str | None) -> str:
    """Strip surrounding whitespace and quotes (e.g. from terminal drag-and-drop)."""
    if not raw_path:
        return ""
    val = raw_path.strip()
    if len(val) >= 2 and ((val[0] == "'" and val[-1] == "'") or (val[0] == '"' and val[-1] == '"')):
        val = val[1:-1].strip()
    return val


def posix_single_quote(value: Any) -> str:
    return "'" + str(value).replace("'", "'\\''") + "'"


def powershell_single_quote(value: Any) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def normalize_windows_path(path_str: Any) -> str:
    return str(path_str).replace("/", "\\")


def sanitize_basename(name: Any) -> str:
    """Strip path separators from a filename so S3 staging keys cannot escape their prefix."""
    cleaned = str(name or "").replace("\\", "/").rstrip("/")
    base = posixpath.basename(cleaned)
    if not base or base in (".", "..", "/", "\\"):
        return "file"
    return base


def parse_cp_arg(arg: Any) -> tuple[str, str, bool]:
    """Parse a cp path into ``(target, path, is_remote)``.

    Windows drive-letter paths like ``C:\\temp\\a.txt`` or ``D:/configs/x.yaml``
    are recognized as local paths, not remote ``<target>:<path>`` specs.
    """
    s = str(arg or "")
    if (
        len(s) >= 3
        and s[1] == ":"
        and s[2] in ("\\", "/")
        and s[0].isascii()
        and s[0].isalpha()
    ):
        return "", s, False
    idx = s.find(":")
    if idx > 0:
        target = s[:idx]
        remote = s[idx + 1 :]
        if remote:
            return target, remote, True
    return "", s, False


def parse_s3_url(raw: Any) -> tuple[str, str]:
    """Parse ``s3://bucket[/prefix]`` or ``bucket[/prefix]`` into ``(bucket, prefix)``."""
    text = str(raw or "").strip()
    if not text:
        raise ValueError("S3 location must not be empty")
    if text.startswith("s3://"):
        rest = text[5:]
    elif "://" in text:
        raise ValueError(f"invalid S3 URL {raw!r}: must start with s3://")
    else:
        rest = text
    parts = rest.split("/", 1)
    bucket = parts[0].strip()
    if not bucket:
        raise ValueError(f"invalid S3 URL {raw!r}: missing bucket")
    prefix = parts[1].strip("/") if len(parts) == 2 else ""
    return bucket, prefix


def build_staging_key(prefix: str | None, instance_id: str, basename: str) -> str:
    """Generate a unique S3 staging key under ``prefix``."""
    safe = sanitize_basename(basename)
    token = uuid.uuid4().hex[:12]
    leaf = f"{instance_id}/{token}/{safe}"
    clean_prefix = (prefix or "").strip("/")
    return f"{clean_prefix}/{leaf}" if clean_prefix else leaf


@contextlib.contextmanager
def transfer_progress(
    description: str,
    total_bytes: int | None,
    quiet: bool = False,
) -> Iterator[Callable[[int], None]]:
    """Yield a byte-delta callback wired to a Rich transfer progress bar."""
    is_tty = bool(
        getattr(sys.stderr, "isatty", lambda: False)()
        or getattr(sys.stdout, "isatty", lambda: False)()
    )
    if quiet or not is_tty:
        yield lambda _n: None
        return

    total = int(total_bytes) if total_bytes is not None and total_bytes >= 0 else None
    progress = Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        DownloadColumn(),
        TransferSpeedColumn(),
        TimeRemainingColumn(),
        console=console,
        transient=False,
    )
    with progress:
        task_id = progress.add_task(description, total=total)

        def _advance(n: int) -> None:
            if n:
                progress.update(task_id, advance=n)

        yield _advance


def _remote_is_windows(instance: dict[str, Any] | None) -> bool:
    return detect_platform(instance or {}) == "Windows"


def _resolve_remote_upload_path(local_path: str, remote_path: str, is_windows: bool) -> str:
    base = os.path.basename(local_path.rstrip("/\\"))
    if is_windows:
        norm = normalize_windows_path(remote_path)
        return norm + base if norm.endswith("\\") else norm
    return remote_path + base if remote_path.endswith("/") else remote_path


def _resolve_local_download_path(remote_path: str, local_path: str) -> str:
    base = sanitize_basename(remote_path)
    expanded = os.path.expanduser(local_path)
    if os.path.isdir(expanded) or local_path.endswith(("/", "\\")):
        return os.path.join(expanded, base)
    return expanded


# ── In-band SSM (base64) transfers ───────────────────────────────────────────


def inband_upload(
    session: Any,
    region: str,
    instance: dict[str, Any],
    local_path: str,
    remote_path: str,
    profile: str = "",
    timeout: int = 180,
    quiet: bool = False,
    chunk_chars: int = INBAND_CHUNK_CHARS,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
) -> TransferResult:
    """Upload a small local file directly over SSM Run Command (base64 chunks)."""
    src = os.path.expanduser(local_path)
    if not os.path.isfile(src):
        raise FileNotFoundError(f"local file not found: {src}")

    with open(src, "rb") as handle:
        data = handle.read()
    total_bytes = len(data)
    if total_bytes > INBAND_MAX_UPLOAD_BYTES:
        raise ValueError(
            f"file is {total_bytes:,} bytes (in-band SSM upload limit is ~{INBAND_MAX_UPLOAD_BYTES:,} bytes); "
            "use S3 or SSM SSH transfer for larger files"
        )

    is_win = _remote_is_windows(instance)
    dest = _resolve_remote_upload_path(src, remote_path, is_win)
    xfer_id = uuid.uuid4().hex[:12]
    temp_file = (
        f"C:\\Windows\\Temp\\.ssm_xfer_{xfer_id}"
        if is_win
        else f"/tmp/.ssm_xfer_{xfer_id}"
    )

    def _run(cmd_str: str) -> Any:
        return execute_command_single(
            session,
            region,
            instance,
            cmd_str,
            profile=profile,
            timeout=timeout,
            poll_interval=poll_interval,
        )

    def _cleanup_remote_temp() -> None:
        try:
            if is_win:
                _run(
                    f"Remove-Item -LiteralPath {powershell_single_quote(temp_file)} "
                    "-Force -ErrorAction SilentlyContinue"
                )
            else:
                _run(f"rm -f {posix_single_quote(temp_file)}")
        except Exception:
            pass

    if is_win:
        init_cmd = f"[System.IO.File]::WriteAllBytes({powershell_single_quote(temp_file)}, [byte[]]@())"
    else:
        init_cmd = f"printf '' > {posix_single_quote(temp_file)}"

    init_res = _run(init_cmd)
    if not init_res.ok:
        raise RuntimeError(
            f"failed to initialize remote staging file: {init_res.error or init_res.stderr or init_res.status}"
        )

    encoded = base64.b64encode(data).decode("ascii")
    step = max(4, (int(chunk_chars) // 4) * 4)
    chunks = 0
    log_connection(
        profile or str(instance.get("profile", "")),
        region,
        instance,
        f"inband_upload:{os.path.basename(src)}",
    )

    try:
        with transfer_progress(
            f"Uploading {os.path.basename(src)} (in-band SSM)",
            total_bytes,
            quiet=quiet,
        ) as advance:
            for offset in range(0, len(encoded), step):
                chunk = encoded[offset : offset + step]
                if is_win:
                    chunk_cmd = (
                        f"$b = [System.Convert]::FromBase64String({powershell_single_quote(chunk)}); "
                        f"$s = [System.IO.File]::Open({powershell_single_quote(temp_file)}, "
                        "[System.IO.FileMode]::Append, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None); "
                        "try { $s.Write($b, 0, $b.Length) } finally { $s.Dispose() }"
                    )
                else:
                    chunk_cmd = (
                        f"cat << '__SSM_XFER_EOF__' | base64 -d >> {posix_single_quote(temp_file)}\n"
                        f"{chunk}\n"
                        "__SSM_XFER_EOF__"
                    )
                res = _run(chunk_cmd)
                if not res.ok:
                    raise RuntimeError(
                        f"chunk {chunks + 1} failed: {res.error or res.stderr or res.status}"
                    )
                chunks += 1
                approx_raw = (len(chunk) * 3) // 4
                advance(min(approx_raw, total_bytes))

        if is_win:
            final_cmd = (
                f"$dst = {powershell_single_quote(dest)}; "
                "$dir = [System.IO.Path]::GetDirectoryName($dst); "
                "if ($dir) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }; "
                f"Move-Item -Force -LiteralPath {powershell_single_quote(temp_file)} -Destination $dst"
            )
        else:
            parent_dir = posixpath.dirname(dest)
            if parent_dir and parent_dir != ".":
                final_cmd = (
                    f"mkdir -p {posix_single_quote(parent_dir)} && "
                    f"mv -f {posix_single_quote(temp_file)} {posix_single_quote(dest)}"
                )
            else:
                final_cmd = f"mv -f {posix_single_quote(temp_file)} {posix_single_quote(dest)}"

        fin_res = _run(final_cmd)
        if not fin_res.ok:
            raise RuntimeError(
                f"failed to move file to {dest}: {fin_res.error or fin_res.stderr or fin_res.status}"
            )
    except Exception:
        _cleanup_remote_temp()
        raise

    return TransferResult(
        direction="upload",
        source=src,
        destination=f"{instance['id']}:{dest}",
        bytes=total_bytes,
        via="inband",
        chunks=chunks,
    )


def inband_download(
    session: Any,
    region: str,
    instance: dict[str, Any],
    remote_path: str,
    local_path: str,
    profile: str = "",
    timeout: int = 180,
    quiet: bool = False,  # noqa: ARG001
    poll_interval: float = DEFAULT_POLL_INTERVAL,
) -> TransferResult:
    """Download a small remote file directly over SSM Run Command (base64 stdout)."""
    is_win = _remote_is_windows(instance)
    src_remote = normalize_windows_path(remote_path) if is_win else remote_path
    dst_local = _resolve_local_download_path(src_remote, local_path)

    if is_win:
        cmd = (
            f"$p = {powershell_single_quote(src_remote)}; "
            'if (-not (Test-Path -LiteralPath $p -PathType Leaf)) { Write-Error "File not found: $p"; exit 1 }; '
            "[System.Convert]::ToBase64String([System.IO.File]::ReadAllBytes($p))"
        )
    else:
        q = posix_single_quote(src_remote)
        cmd = f'if [ ! -f {q} ]; then echo "File not found: " {q} >&2; exit 1; fi; base64 < {q} | tr -d \'\\n\''

    log_connection(
        profile or str(instance.get("profile", "")),
        region,
        instance,
        f"inband_download:{sanitize_basename(src_remote)}",
    )
    res = execute_command_single(
        session,
        region,
        instance,
        cmd,
        profile=profile,
        timeout=timeout,
        poll_interval=poll_interval,
    )
    if not res.ok:
        raise RuntimeError(f"remote read failed: {res.error or res.stderr or res.status}")
    if res.truncated:
        raise RuntimeError(
            f"remote file exceeds SSM's inline output limit ({INBAND_MAX_DOWNLOAD_HINT}); "
            "use S3 or SSM SSH transfer instead"
        )

    payload = "".join(res.stdout.split())
    try:
        raw = base64.b64decode(payload, validate=True)
    except Exception as exc:
        raise RuntimeError(
            f"failed to decode base64 output (file may have been truncated): {exc}"
        ) from exc

    parent = os.path.dirname(os.path.abspath(dst_local))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(dst_local, "wb") as handle:
        handle.write(raw)

    return TransferResult(
        direction="download",
        source=f"{instance['id']}:{src_remote}",
        destination=dst_local,
        bytes=len(raw),
        via="inband",
    )


# ── S3-staged transfers ───────────────────────────────────────────────────────


def s3_upload(
    session: Any,
    region: str,
    instance: dict[str, Any],
    local_path: str,
    remote_path: str,
    bucket: str,
    prefix: str = "ssm-transfer",
    profile: str = "",
    keep_staging: bool = False,
    timeout: int = 300,
    quiet: bool = False,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
) -> TransferResult:
    """Upload a local file to a Linux or Windows instance via S3 staging."""
    src = os.path.expanduser(local_path)
    if not os.path.isfile(src):
        raise FileNotFoundError(f"local file not found: {src}")

    is_win = _remote_is_windows(instance)
    dest = _resolve_remote_upload_path(src, remote_path, is_win)
    file_size = os.path.getsize(src)
    s3_key = build_staging_key(prefix, instance["id"], os.path.basename(src))
    staging_url = f"s3://{bucket}/{s3_key}"

    s3_client = make_client(session, "s3", region_name=region)
    with transfer_progress(f"Staging {os.path.basename(src)} to S3", file_size, quiet=quiet) as advance:
        s3_client.upload_file(src, bucket, s3_key, Callback=advance)

    if is_win:
        pull_cmd = (
            "$ErrorActionPreference = 'Stop'\n"
            f"$dst = {powershell_single_quote(dest)}\n"
            f"$bucket = {powershell_single_quote(bucket)}\n"
            f"$key = {powershell_single_quote(s3_key)}\n"
            "$dir = [System.IO.Path]::GetDirectoryName($dst)\n"
            "if ($dir) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }\n"
            "if (Get-Command aws -ErrorAction SilentlyContinue) {\n"
            '    & aws s3 cp "s3://$bucket/$key" $dst\n'
            "    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }\n"
            "} elseif (Get-Command Read-S3Object -ErrorAction SilentlyContinue) {\n"
            "    Read-S3Object -BucketName $bucket -Key $key -File $dst | Out-Null\n"
            "} else {\n"
            '    Write-Error "Neither aws CLI nor Read-S3Object found on instance."\n'
            "    exit 1\n"
            "}\n"
            "Write-Output 'SSM_TRANSFER_OK'\n"
        )
    else:
        parent_dir = posixpath.dirname(dest)
        mkdir_part = f"mkdir -p {posix_single_quote(parent_dir)} && " if parent_dir and parent_dir != "." else ""
        pull_cmd = (
            f"set -e; {mkdir_part}"
            f"aws s3 cp {posix_single_quote(staging_url)} {posix_single_quote(dest)} && "
            "echo 'SSM_TRANSFER_OK'"
        )

    log_connection(
        profile or str(instance.get("profile", "")),
        region,
        instance,
        f"upload:{os.path.basename(src)}",
    )
    res = execute_command_single(
        session,
        region,
        instance,
        pull_cmd,
        profile=profile,
        timeout=timeout,
        poll_interval=poll_interval,
    )
    succeeded = res.ok and "SSM_TRANSFER_OK" in res.stdout

    kept = True
    if succeeded and not keep_staging:
        try:
            s3_client.delete_object(Bucket=bucket, Key=s3_key)
            kept = False
        except Exception:
            kept = True

    if not succeeded:
        detail = res.error or res.stderr.strip() or res.stdout.strip() or res.status
        raise RuntimeError(
            f"remote S3 pull failed ({detail}); staging object retained at {staging_url}"
        )

    return TransferResult(
        direction="upload",
        source=src,
        destination=f"{instance['id']}:{dest}",
        bytes=file_size,
        via="s3",
        staging_url=staging_url,
        kept_staging=kept,
    )


def s3_download_file(
    session: Any,
    region: str,
    instance: dict[str, Any],
    remote_path: str,
    local_path: str,
    bucket: str,
    prefix: str = "ssm-transfer",
    profile: str = "",
    keep_staging: bool = False,
    timeout: int = 600,
    quiet: bool = False,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
) -> TransferResult:
    """Download a single file from a Linux or Windows instance via S3 staging."""
    is_win = _remote_is_windows(instance)
    src_remote = normalize_windows_path(remote_path) if is_win else remote_path
    dst_local = _resolve_local_download_path(src_remote, local_path)
    base = sanitize_basename(src_remote)
    s3_key = build_staging_key(prefix, instance["id"], base)
    staging_url = f"s3://{bucket}/{s3_key}"

    if is_win:
        push_cmd = (
            "$ErrorActionPreference = 'Stop'\n"
            f"$src = {powershell_single_quote(src_remote)}\n"
            f"$bucket = {powershell_single_quote(bucket)}\n"
            f"$key = {powershell_single_quote(s3_key)}\n"
            'if (-not (Test-Path -LiteralPath $src -PathType Leaf)) { Write-Error "File not found: $src"; exit 1 }\n'
            "if (Get-Command aws -ErrorAction SilentlyContinue) {\n"
            '    & aws s3 cp $src "s3://$bucket/$key"\n'
            "    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }\n"
            "} elseif (Get-Command Write-S3Object -ErrorAction SilentlyContinue) {\n"
            "    Write-S3Object -BucketName $bucket -Key $key -File $src | Out-Null\n"
            "} else {\n"
            '    Write-Error "Neither aws CLI nor Write-S3Object found on instance."\n'
            "    exit 1\n"
            "}\n"
            "Write-Output 'SSM_TRANSFER_OK'\n"
        )
    else:
        push_cmd = (
            "set -e; "
            f"if [ ! -f {posix_single_quote(src_remote)} ]; then echo 'File not found' >&2; exit 1; fi; "
            f"aws s3 cp {posix_single_quote(src_remote)} {posix_single_quote(staging_url)} && "
            "echo 'SSM_TRANSFER_OK'"
        )

    log_connection(
        profile or str(instance.get("profile", "")),
        region,
        instance,
        f"download:{base}",
    )
    res = execute_command_single(
        session,
        region,
        instance,
        push_cmd,
        profile=profile,
        timeout=timeout,
        poll_interval=poll_interval,
    )
    if not (res.ok and "SSM_TRANSFER_OK" in res.stdout):
        detail = res.error or res.stderr.strip() or res.stdout.strip() or res.status
        raise RuntimeError(f"remote S3 push failed ({detail})")

    s3_client = make_client(session, "s3", region_name=region)
    total_size = -1
    try:
        head = s3_client.head_object(Bucket=bucket, Key=s3_key)
        total_size = int(head.get("ContentLength", -1))
    except Exception:
        pass

    parent = os.path.dirname(os.path.abspath(dst_local))
    if parent:
        os.makedirs(parent, exist_ok=True)

    with transfer_progress(f"Downloading {base} from S3", total_size, quiet=quiet) as advance:
        s3_client.download_file(bucket, s3_key, dst_local, Callback=advance)

    kept = True
    if not keep_staging:
        try:
            s3_client.delete_object(Bucket=bucket, Key=s3_key)
            kept = False
        except Exception:
            kept = True

    final_size = os.path.getsize(dst_local) if os.path.exists(dst_local) else max(0, total_size)
    return TransferResult(
        direction="download",
        source=f"{instance['id']}:{src_remote}",
        destination=dst_local,
        bytes=final_size,
        via="s3",
        staging_url=staging_url,
        kept_staging=kept,
    )
