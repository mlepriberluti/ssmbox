"""Tests for `ssmbox doctor` diagnostics (text & JSON, permissions, bad config, TLS)."""

from __future__ import annotations

import json
import os
from pathlib import Path

from ssmbox import config, doctor, paths


def test_doctor_json_passes_on_clean_environment(capsys):
    code = doctor.run_doctor(as_json=True)
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    by_name = {c["name"]: c for c in payload["checks"]}
    assert by_name["Python"]["ok"] is True
    assert by_name["TLS fail-closed"]["ok"] is True
    assert by_name["boto3"]["ok"] is True
    assert by_name["certifi"]["ok"] is True
    assert by_name["prompt_toolkit"]["ok"] is True


def test_doctor_flags_invalid_config(tmp_path: Path, capsys):
    bad_cfg = tmp_path / "bad.yaml"
    bad_cfg.write_text("cache_expiry_days: -5\nprofiles: 123\n", encoding="utf-8")
    code = doctor.run_doctor(config_path=bad_cfg, as_json=True)
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    cfg_check = next(c for c in payload["checks"] if c["name"] == "config.yaml")
    assert cfg_check["ok"] is False


def test_doctor_flags_world_readable_config_permissions(capsys):
    if os.name == "nt":
        return
    config.save_config({"profiles": ["dev"], "regions": ["us-east-1"], "cache_expiry_days": 14})
    capsys.readouterr()
    cfg_path = paths.config_file()
    os.chmod(cfg_path, 0o644)

    code = doctor.run_doctor(config_path=cfg_path, as_json=True)
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    perm_check = [c for c in payload["checks"] if c["name"] == "config.yaml" and "want 0o600" in c["detail"]]
    assert len(perm_check) == 1
    assert perm_check[0]["ok"] is False


def test_doctor_text_output_and_cli_shadowing(sample_cache, monkeypatch, capsys):
    config.save_config({"profiles": ["dev"], "regions": ["us-east-1"], "cache_expiry_days": 14})
    capsys.readouterr()
    monkeypatch.setattr(doctor.shutil, "which", lambda _cmd: None)
    monkeypatch.setattr(doctor, "find_aws_cli_v2", lambda: "/opt/homebrew/bin/aws")
    monkeypatch.setattr(doctor, "find_shadowing_cli", lambda: "/venv/bin/aws")
    monkeypatch.setattr(doctor, "aws_cli_banner", lambda p: "aws-cli/2.15" if "homebrew" in p else "aws-cli/1.32")

    code = doctor.run_doctor(as_json=False)
    assert code == 0
    out = capsys.readouterr().out
    assert "All critical checks passed" in out
    assert "shadows v2" in out
    assert "5 instance(s)" in out
