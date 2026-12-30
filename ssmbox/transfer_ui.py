"""Interactive questionary flows for S3 and in-band SSM file transfers."""

from __future__ import annotations

import os
import time
import uuid
from typing import Any

import questionary
from rich.panel import Panel

from ssmbox.aws import create_session, make_client
from ssmbox.config import log_connection, save_config
from ssmbox.constants import GO_BACK, console
from ssmbox.helpers import default_download_dir, detect_platform, format_size, prompt_go_back
from ssmbox.transfer import (
    clean_path_input,
    inband_download,
    inband_upload,
    s3_upload,
    sanitize_basename,
    transfer_progress,
)


def list_s3_buckets(profile: str, region: str) -> list[str]:
    """List S3 buckets accessible from ``profile``/``region``."""
    try:
        session = create_session(profile_name=profile, region_name=region)
        s3 = make_client(session, "s3", region_name=region)
        response = s3.list_buckets()
        return sorted(b["Name"] for b in response.get("Buckets", []))
    except Exception as exc:
        console.print(f"[yellow]⚠ Could not list buckets: {exc}[/]")
        return []


def pick_s3_bucket(profile: str, region: str, prompt_msg: str = "Select S3 bucket:") -> str | None:
    """Prompt the user to pick an S3 bucket (with manual entry fallback)."""
    with console.status(f"[cyan]Listing buckets for {profile}/{region}…[/]"):
        available = list_s3_buckets(profile, region)

    if not available:
        console.print("[yellow]⚠ No buckets found (or access denied). Enter name manually.[/]")
        name = questionary.text("S3 bucket name (or leave empty to cancel):").ask()
        return name.strip() if name and name.strip() else None

    choices = [questionary.Choice("✏  Enter name manually", value="__MANUAL__")]
    choices += [questionary.Choice(b, value=b) for b in available]
    selected = prompt_go_back(choices, prompt_msg, use_search_filter=True)
    if selected is None or selected == GO_BACK:
        return None
    if selected == "__MANUAL__":
        name = questionary.text("S3 bucket name:").ask()
        return name.strip() if name and name.strip() else None
    return str(selected)


def _get_s3_bucket(config: dict[str, Any], profile: str, region: str) -> str | None:
    buckets = dict(config.get("s3_buckets", {}) or {})
    key = f"{profile}/{region}"
    configured_bucket = buckets.get(key)

    if configured_bucket:
        confirm = questionary.confirm(
            f"Use configured S3 bucket '{configured_bucket}'?",
            default=True,
        ).ask()
        if confirm is None:
            return None
        if confirm:
            return str(configured_bucket)

        console.print("[dim]Specify a custom S3 bucket to use for this transfer.[/]")
        custom_input = questionary.text(
            "Enter custom S3 bucket name (or leave empty to choose from list):"
        ).ask()
        if custom_input is None:
            return None
        custom_input = custom_input.strip()
        custom_bucket = custom_input or pick_s3_bucket(profile, region, "Select custom S3 bucket:")
        if not custom_bucket:
            return None

        if questionary.confirm(
            f"Save '{custom_bucket}' as default S3 bucket for {key} in config?",
            default=False,
        ).ask():
            buckets[key] = custom_bucket
            config["s3_buckets"] = buckets
            save_config(config)
        return custom_bucket

    console.print(f"[yellow]⚠ No S3 bucket configured for {key}.[/]")
    console.print("[dim]File transfers via S3 need a bucket accessible from both your machine and the instance.[/]")
    bucket = pick_s3_bucket(profile, region, f"S3 bucket for {key}:")
    if not bucket:
        return None

    if questionary.confirm("Save this bucket in config for future use?", default=True).ask():
        buckets[key] = bucket
        config["s3_buckets"] = buckets
        save_config(config)
    return bucket


def upload_file_interactive(
    config: dict[str, Any],
    profile: str,
    region: str,
    instance: dict[str, Any],
) -> None:
    """Interactively upload a local file to a remote Linux or Windows instance via S3."""
    bucket = _get_s3_bucket(config, profile, region)
    if not bucket:
        return

    local_path = questionary.text(
        "Local file path to upload:",
        validate=lambda v: os.path.isfile(os.path.expanduser(clean_path_input(v))) or "File not found",
    ).ask()
    if not local_path:
        return
    local_path = os.path.expanduser(clean_path_input(local_path))

    is_windows = detect_platform(instance) == "Windows"
    default_remote = r"C:\Temp" if is_windows else "/tmp"
    remote_dir = questionary.text("Remote destination directory:", default=default_remote).ask()
    if remote_dir is None:
        return
    remote_dir = clean_path_input(remote_dir) or default_remote
    sep = "\\" if is_windows else "/"
    remote_path = remote_dir.rstrip("/\\") + sep + os.path.basename(local_path)

    try:
        session = create_session(profile_name=profile, region_name=region)
        res = s3_upload(session, region, instance, local_path, remote_path, bucket, profile=profile)
        console.print(
            f"[green]✓ File delivered to {instance['name']}:{remote_path} ({format_size(res.bytes)})[/]"
        )
        if res.kept_staging:
            console.print(f"[dim]Note: temp file left at {res.staging_url}[/]")
    except Exception as exc:
        console.print(f"[red]✗ Upload failed: {exc}[/]")


def inband_upload_interactive(profile: str, region: str, instance: dict[str, Any]) -> None:
    """Interactively upload a small file (<= 2 MB) directly over SSM."""
    local_path = questionary.text(
        "Local file path to upload (max ~2 MB):",
        validate=lambda v: os.path.isfile(os.path.expanduser(clean_path_input(v))) or "File not found",
    ).ask()
    if not local_path:
        return
    local_path = os.path.expanduser(clean_path_input(local_path))

    is_windows = detect_platform(instance) == "Windows"
    default_remote = r"C:\Temp" if is_windows else "/tmp"
    remote_dir = questionary.text("Remote destination directory or full path:", default=default_remote).ask()
    if remote_dir is None:
        return
    remote_dir = clean_path_input(remote_dir) or default_remote
    sep = "\\" if is_windows else "/"
    if remote_dir.endswith(("/", "\\")) or remote_dir == default_remote:
        remote_target = remote_dir.rstrip("/\\") + sep + os.path.basename(local_path)
    else:
        remote_target = remote_dir

    try:
        session = create_session(profile_name=profile, region_name=region)
        res = inband_upload(session, region, instance, local_path, remote_target, profile=profile)
        console.print(
            f"[green]✓ Uploaded {os.path.basename(local_path)} ({format_size(res.bytes)}, "
            f"{res.chunks} chunk(s)) to {instance['name']}:{remote_target}[/]"
        )
    except Exception as exc:
        console.print(f"[red]✗ In-band upload failed: {exc}[/]")


def inband_download_interactive(profile: str, region: str, instance: dict[str, Any]) -> None:
    """Interactively download a small file (~18 KB raw) directly over SSM."""
    remote_path = questionary.text("Remote file path to download (small files, ~18 KB max):").ask()
    if not remote_path or not clean_path_input(remote_path):
        return
    remote_path = clean_path_input(remote_path)

    local_dir = questionary.text(
        "Local destination directory:",
        default=default_download_dir(),
        validate=lambda v: os.path.isdir(os.path.expanduser(clean_path_input(v))) or "Directory not found",
    ).ask()
    if local_dir is None:
        return
    local_dir = os.path.expanduser(clean_path_input(local_dir))

    try:
        session = create_session(profile_name=profile, region_name=region)
        with console.status(f"[cyan]Reading {remote_path} from {instance['name']} via SSM…[/]"):
            res = inband_download(session, region, instance, remote_path, local_dir, profile=profile)
        console.print(f"[green]✓ Saved to {res.destination} ({format_size(res.bytes)})[/]")
    except Exception as exc:
        console.print(f"[red]✗ In-band download failed: {exc}[/]")


def download_archive_s3_interactive(
    config: dict[str, Any],
    profile: str,
    region: str,
    instance: dict[str, Any],
) -> None:
    """Download a file or directory from a remote instance via S3, zipping it first."""
    bucket = _get_s3_bucket(config, profile, region)
    if not bucket:
        return

    remote_path = questionary.text("Remote path to download (file or directory):").ask()
    if not remote_path or not remote_path.strip():
        return
    remote_path = remote_path.strip()

    clean_path = remote_path.rstrip("/\\")
    base_name = os.path.basename(clean_path)
    if not base_name or base_name in (":", ".", "\\", "/"):
        base_name = f"download-{instance.get('name', 'instance')}"
    default_zip_name = base_name if base_name.lower().endswith(".zip") else f"{base_name}.zip"

    local_dir = questionary.text(
        "Local destination directory:",
        default=default_download_dir(),
        validate=lambda v: os.path.isdir(os.path.expanduser(v.strip())) or "Directory not found",
    ).ask()
    if local_dir is None:
        return
    local_dir = os.path.expanduser(local_dir.strip())

    zip_filename = questionary.text("Local zip archive filename:", default=default_zip_name).ask()
    if not zip_filename or not zip_filename.strip():
        return
    zip_filename = zip_filename.strip()
    if not zip_filename.lower().endswith(".zip"):
        zip_filename += ".zip"

    local_path = os.path.join(local_dir, zip_filename)
    if os.path.exists(local_path):
        if not questionary.confirm(f"'{local_path}' already exists. Overwrite?", default=True).ask():
            return

    platform_name = detect_platform(instance)
    is_windows = platform_name == "Windows"

    console.print(
        Panel(
            f"[bold]Remote path:[/]       {remote_path}\n"
            f"[bold]Archive name:[/]      {zip_filename}\n"
            f"[bold]Local destination:[/] {local_path}\n"
            f"[bold]S3 Bucket:[/]         {bucket}\n"
            f"[bold]Platform:[/]          {platform_name or 'Linux'}",
            title="[cyan]Download Transfer Summary[/]",
            border_style="cyan",
        )
    )

    if not questionary.confirm("Start download?", default=True).ask():
        return

    transfer_id = uuid.uuid4().hex[:8]
    s3_key = f"ssm-transfer/{instance['id']}/{transfer_id}/{sanitize_basename(zip_filename)}"

    try:
        session = create_session(profile_name=profile, region_name=region)
        s3 = make_client(session, "s3", region_name=region)
        ssm_client = make_client(session, "ssm", region_name=region)

        log_connection(profile, region, instance, f"download_path:{zip_filename}")

        if is_windows:
            remote_temp_zip = f"$env:TEMP\\ssm-transfer-{transfer_id}-{sanitize_basename(zip_filename)}"
            escaped_path = remote_path.replace("'", "''")
            remote_script = f"""
$ErrorActionPreference = 'Stop'
$src = '{escaped_path}'
$zipOut = "{remote_temp_zip}"
$targetBucket = '{bucket}'
$targetKey = '{s3_key}'

try {{
    if (-not (Test-Path -LiteralPath $src)) {{
        Write-Error "ERROR: Path '$src' does not exist on instance."
        exit 1
    }}
    if (Test-Path -LiteralPath $zipOut) {{
        Remove-Item -LiteralPath $zipOut -Force -ErrorAction SilentlyContinue
    }}
    Compress-Archive -LiteralPath $src -DestinationPath $zipOut -Force
    if (-not (Test-Path -LiteralPath $zipOut)) {{
        Write-Error "ERROR: Zip file was not created."
        exit 1
    }}
    if (Get-Command aws -ErrorAction SilentlyContinue) {{
        & aws s3 cp $zipOut "s3://$targetBucket/$targetKey"
    }} elseif (Get-Command Write-S3Object -ErrorAction SilentlyContinue) {{
        Write-S3Object -BucketName $targetBucket -Key $targetKey -File $zipOut
    }} else {{
        Write-Error "ERROR: Neither aws CLI nor Write-S3Object found on instance."
        exit 1
    }}
    Write-Output 'SSM_TRANSFER_OK'
}} finally {{
    if (Test-Path -LiteralPath $zipOut) {{
        Remove-Item -LiteralPath $zipOut -Force -ErrorAction SilentlyContinue
    }}
}}
"""
            doc_name = "AWS-RunPowerShellScript"
        else:
            remote_temp_zip = f"/tmp/ssm-transfer-{transfer_id}-{sanitize_basename(zip_filename)}"
            escaped_path = remote_path.replace("'", "'\\''")
            remote_script = f"""
set -e
SRC='{escaped_path}'
ZIP_OUT='{remote_temp_zip}'
BUCKET='{bucket}'
S3_KEY='{s3_key}'

cleanup() {{
    rm -f "$ZIP_OUT"
}}
trap cleanup EXIT

if [ ! -e "$SRC" ]; then
    echo "ERROR: Path '$SRC' does not exist on instance." >&2
    exit 1
fi

SRC_REAL="$(realpath "$SRC" 2>/dev/null || readlink -f "$SRC" 2>/dev/null || echo "$SRC")"
SRC_DIR="$(dirname "$SRC_REAL")"
SRC_BASE="$(basename "$SRC_REAL")"

if command -v zip >/dev/null 2>&1; then
    (cd "$SRC_DIR" && zip -r -q "$ZIP_OUT" "$SRC_BASE")
elif command -v python3 >/dev/null 2>&1; then
    python3 -c '
import sys, os, zipfile
src, dst = sys.argv[1], sys.argv[2]
src_real = os.path.realpath(src)
src_dir, src_base = os.path.dirname(src_real), os.path.basename(src_real)
try:
    import zlib  # noqa
    compression = zipfile.ZIP_DEFLATED
except Exception:
    compression = zipfile.ZIP_STORED
with zipfile.ZipFile(dst, "w", compression=compression) as zf:
    if os.path.isdir(src_real):
        for root, dirs, files in os.walk(src_real):
            for f in files:
                fp = os.path.join(root, f)
                zf.write(fp, os.path.relpath(fp, src_dir))
            if not dirs and not files:
                zf.write(root, os.path.relpath(root, src_dir))
    else:
        zf.write(src_real, src_base)
' "$SRC" "$ZIP_OUT"
else
    echo "ERROR: Neither zip nor python3 was found on instance." >&2
    exit 1
fi

if [ ! -s "$ZIP_OUT" ]; then
    echo "ERROR: Zip file was not created or is empty." >&2
    exit 1
fi

aws s3 cp "$ZIP_OUT" "s3://$BUCKET/$S3_KEY"
echo "SSM_TRANSFER_OK"
"""
            doc_name = "AWS-RunShellScript"

        console.print(f"[cyan]→ Initiating remote archiving and S3 upload on {instance['name']}…[/]")
        resp = ssm_client.send_command(
            InstanceIds=[instance["id"]],
            DocumentName=doc_name,
            Parameters={"commands": [remote_script]},
            TimeoutSeconds=600,
        )
        command_id = resp["Command"]["CommandId"]

        result = None
        not_found = getattr(getattr(ssm_client, "exceptions", None), "InvocationDoesNotExist", None)
        with console.status(f"[cyan]Zipping remote path and uploading to S3 on {instance['name']}…[/]"):
            for _ in range(300):
                time.sleep(2)
                try:
                    result = ssm_client.get_command_invocation(
                        CommandId=command_id, InstanceId=instance["id"]
                    )
                    if result["Status"] in ("Success", "Failed", "Cancelled", "TimedOut"):
                        break
                except Exception as exc:
                    if not_found is not None and isinstance(exc, not_found):
                        continue
                    if type(exc).__name__ == "InvocationDoesNotExist":
                        continue
                    raise

        if (
            not result
            or result["Status"] != "Success"
            or "SSM_TRANSFER_OK" not in result.get("StandardOutputContent", "")
        ):
            status_str = result["Status"] if result else "Unknown"
            console.print(f"[red]✗ Failed to archive or upload from instance (status: {status_str})[/]")
            if result:
                stderr = result.get("StandardErrorContent", "")
                if stderr:
                    console.print(Panel(stderr, title="[red]stderr[/]", border_style="red"))
            return

        console.print("[green]✓ Remote archive created and uploaded to S3.[/]")

        total_size = -1
        try:
            head = s3.head_object(Bucket=bucket, Key=s3_key)
            total_size = int(head.get("ContentLength", -1))
        except Exception:
            pass

        console.print(f"[cyan]→ Downloading {zip_filename} from s3://{bucket}/{s3_key}…[/]")
        with transfer_progress(f"Downloading {zip_filename} from S3", total_size) as advance:
            s3.download_file(bucket, s3_key, local_path, Callback=advance)

        size_str = f" ({format_size(os.path.getsize(local_path))})" if os.path.exists(local_path) else ""
        console.print(f"[green]✓ Archive saved to {local_path}{size_str}[/]")

        try:
            s3.delete_object(Bucket=bucket, Key=s3_key)
        except Exception:
            console.print(f"[dim]Note: temp file left at s3://{bucket}/{s3_key}[/]")
    except Exception as exc:
        console.print(f"[red]✗ Download failed: {exc}[/]")
