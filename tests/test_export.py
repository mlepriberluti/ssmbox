"""Tests for inventory export (CSV, JSON, optional XLSX, sheet sanitization)."""

from __future__ import annotations

import builtins
import json
from pathlib import Path

import pytest

from ssmbox import export


def test_sanitize_excel_sheet_name_strips_forbidden_chars_and_dedupes():
    used: set[str] = set()
    s1 = export.sanitize_excel_sheet_name("org/prod:[us-east-1]*?very-long-profile-name-alpha", used)
    s2 = export.sanitize_excel_sheet_name("org/prod:[us-east-1]*?very-long-profile-name-beta", used)
    assert len(s1) <= 31
    assert len(s2) <= 31
    assert s1 != s2
    for ch in ":\\/?*[]":
        assert ch not in s1
        assert ch not in s2


def test_export_csv_json_and_xlsx(sample_cache, tmp_path: Path):
    csv_out = export.export_inventory("csv", tmp_path / "inv.csv")
    assert csv_out.exists()
    csv_text = csv_out.read_text(encoding="utf-8")
    assert "dev-web-01" in csv_text
    assert "stg-web-db-01" in csv_text

    json_out = export.export_inventory("json", tmp_path / "inv.json")
    rows = json.loads(json_out.read_text(encoding="utf-8"))
    assert len(rows) == 5

    xlsx_out = export.export_inventory("xlsx", tmp_path / "inv.xlsx")
    assert xlsx_out.exists()
    assert xlsx_out.stat().st_size > 100


def test_export_excel_helpful_error_when_xlsxwriter_missing(sample_cache, tmp_path: Path, monkeypatch):
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "xlsxwriter":
            raise ImportError("No module named 'xlsxwriter'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(RuntimeError, match="ssmbox\\[excel\\]"):
        export.export_inventory("xlsx", tmp_path / "missing.xlsx")


def test_export_fails_when_cache_missing(tmp_path: Path):
    with pytest.raises(ValueError, match="missing or empty"):
        export.export_inventory("csv", tmp_path / "empty.csv")
