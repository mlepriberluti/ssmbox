"""Export cached EC2 instance inventory to CSV, JSON, or optional Excel (.xlsx).

Excel export requires the optional ``[excel]`` extra (``xlsxwriter``). Sheet names
are sanitized for Excel's forbidden characters (``: \\ / ? * [ ]``) and deduplicated
within Excel's 31-character limit.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ssmbox.cache import load_cache
from ssmbox.helpers import export_instances_csv, sort_instances

_INVALID_SHEET_CHARS_RE = re.compile(r"[:\\/?*\[\]]")


def sanitize_excel_sheet_name(raw_name: str, used: set[str]) -> str:
    """Return a valid, unique Excel sheet name (<= 31 chars, no forbidden characters)."""
    cleaned = _INVALID_SHEET_CHARS_RE.sub("_", (raw_name or "Sheet").strip()).strip("'")
    if not cleaned:
        cleaned = "Sheet"
    base = cleaned[:31]
    candidate = base
    suffix = 2
    while candidate.lower() in used:
        tag = f"-{suffix}"
        candidate = f"{base[: 31 - len(tag)]}{tag}"
        suffix += 1
    used.add(candidate.lower())
    return candidate


def flatten_cached_instances(cache_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten nested ``{profile: {region: [inst, ...]}}`` cache data into a sorted list."""
    flat: list[dict[str, Any]] = []
    for profile, regions in (cache_data.get("instances") or {}).items():
        for region, instances in (regions or {}).items():
            for inst in instances:
                flat.append({**inst, "profile": profile, "region": region})
    return sort_instances(flat)


def export_to_csv(cache_data: dict[str, Any], output_path: str | Path) -> Path:
    """Write all cached instances to a CSV file."""
    target = Path(output_path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    instances = flatten_cached_instances(cache_data)
    target.write_text(export_instances_csv(instances, show_account=True), encoding="utf-8", newline="")
    return target


def export_to_json(cache_data: dict[str, Any], output_path: str | Path) -> Path:
    """Write all cached instances to a pretty-printed JSON file."""
    target = Path(output_path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    instances = flatten_cached_instances(cache_data)
    target.write_text(json.dumps(instances, indent=2, default=str) + "\n", encoding="utf-8")
    return target


def export_to_excel(cache_data: dict[str, Any], output_path: str | Path) -> Path:
    """Write cached inventory to a formatted Excel workbook (requires ``xlsxwriter``)."""
    try:
        import xlsxwriter
    except ImportError as exc:
        raise RuntimeError(
            "Excel export requires the optional 'xlsxwriter' dependency. "
            "Install it with: pip install 'ssmbox[excel]' (or `uv tool install --with xlsxwriter ssmbox`)."
        ) from exc

    instances_by_account = cache_data.get("instances") or {}
    if not instances_by_account:
        raise ValueError("No instance data found in cache.")

    all_rows: list[dict[str, Any]] = []
    all_tags: set[str] = set()

    for account_name, regions in instances_by_account.items():
        for region_name, instances in (regions or {}).items():
            for inst in instances:
                tags = inst.get("tags") or {}
                if isinstance(tags, dict):
                    all_tags.update(str(k) for k in tags)
                flat_inst: dict[str, Any] = {
                    "Account": account_name,
                    "Region": region_name,
                    "Name": inst.get("name", ""),
                    "Instance ID": inst.get("id", ""),
                    "IP": inst.get("ip", ""),
                    "Platform": inst.get("platform", ""),
                    "Instance Type": inst.get("instance_type", ""),
                    "Launch Time": inst.get("launch_time", ""),
                    "Creation Time": inst.get("create_time", ""),
                    "AZ Name": inst.get("az_name", ""),
                    "AZ ID": inst.get("az_id", ""),
                    "State": inst.get("state", ""),
                    "SSM Agent": inst.get("agent_version", ""),
                }
                if isinstance(tags, dict):
                    for tag_key, tag_value in tags.items():
                        flat_inst[f"Tag: {tag_key}"] = tag_value
                all_rows.append(flat_inst)

    if not all_rows:
        raise ValueError("No instance data found in cache.")

    sorted_tags = sorted(all_tags)
    all_servers_headers = [
        "Account",
        "Region",
        "Name",
        "Instance ID",
        "IP",
        "Platform",
        "Instance Type",
        "Launch Time",
        "Creation Time",
        "AZ Name",
        "AZ ID",
        "State",
        "SSM Agent",
    ]
    account_headers = [
        "Region",
        "Name",
        "Instance ID",
        "IP",
        "Platform",
        "Instance Type",
        "Launch Time",
        "Creation Time",
        "AZ Name",
        "AZ ID",
        "State",
        "SSM Agent",
        *(f"Tag: {t}" for t in sorted_tags),
    ]

    target = Path(output_path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    workbook = xlsxwriter.Workbook(str(target))

    header_format = workbook.add_format({
        "bold": True,
        "bg_color": "#4F81BD",
        "font_color": "white",
        "border": 1,
    })
    cell_format = workbook.add_format({"border": 1})
    used_sheets: set[str] = set()

    def _write_sheet(sheet_name: str, headers: list[str], rows: list[dict[str, Any]]) -> Any:
        valid_name = sanitize_excel_sheet_name(sheet_name, used_sheets)
        worksheet = workbook.add_worksheet(valid_name)
        worksheet.hide_gridlines(2)
        worksheet.freeze_panes(1, 0)

        for col_num, header in enumerate(headers):
            worksheet.write(0, col_num, header, header_format)

        col_widths = {i: len(header) for i, header in enumerate(headers)}
        for row_num, row_data in enumerate(rows, start=1):
            for col_num, header in enumerate(headers):
                val = row_data.get(header, "")
                val_str = "" if val is None else str(val)
                worksheet.write(row_num, col_num, val_str, cell_format)
                if len(val_str) > col_widths[col_num]:
                    col_widths[col_num] = len(val_str)

        for col_num, width in col_widths.items():
            worksheet.set_column(col_num, col_num, min(width + 2, 50))

        if rows:
            worksheet.autofilter(0, 0, len(rows), len(headers) - 1)
        return worksheet

    ws_all = _write_sheet("All Servers", all_servers_headers, all_rows)
    for account_name in sorted(instances_by_account.keys()):
        account_rows = [row for row in all_rows if row["Account"] == account_name]
        if account_rows:
            _write_sheet(account_name, account_headers, account_rows)

    ws_all.activate()
    workbook.close()
    return target


def export_inventory(
    fmt: str = "xlsx",
    output_path: str | Path | None = None,
    cache_data: dict[str, Any] | None = None,
) -> Path:
    """Export cached inventory to ``xlsx``, ``csv``, or ``json``."""
    data = cache_data if cache_data is not None else load_cache()
    if not data or not data.get("instances"):
        raise ValueError("Instance cache is missing or empty. Run `ssmbox cache refresh` first.")

    norm_fmt = (fmt or "xlsx").strip().lower()
    if norm_fmt not in ("xlsx", "csv", "json"):
        raise ValueError(f"unsupported export format {fmt!r}: expected xlsx, csv, or json")

    default_names = {
        "xlsx": "server_inventory.xlsx",
        "csv": "server_inventory.csv",
        "json": "server_inventory.json",
    }
    target = Path(output_path) if output_path else Path.cwd() / default_names[norm_fmt]

    if norm_fmt == "xlsx":
        return export_to_excel(data, target)
    if norm_fmt == "csv":
        return export_to_csv(data, target)
    return export_to_json(data, target)
