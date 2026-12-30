"""Tests for dynamic XDG/env path resolution and strict 0700/0600 permissions."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from ssmbox import config, paths


def test_dynamic_paths_honour_env_and_cli_overrides(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    custom_home = tmp_path / "custom-home"
    custom_cache = tmp_path / "custom-cache"
    custom_cfg = tmp_path / "alt" / "custom.yaml"

    monkeypatch.setenv("SSMBOX_HOME", str(custom_home))
    monkeypatch.setenv("SSMBOX_CACHE_DIR", str(custom_cache))
    monkeypatch.setenv("SSMBOX_CONFIG", str(custom_cfg))

    assert paths.state_dir() == custom_home
    assert paths.cache_file() == custom_cache / "instance_cache.json"
    assert paths.config_file() == custom_cfg

    override_cfg = tmp_path / "cli-override.yaml"
    paths.set_config_override(override_cfg)
    assert paths.config_file() == override_cfg
    paths.set_config_override(None)
    assert paths.config_file() == custom_cfg


def test_atomic_write_leaves_no_temp_files_and_sets_0600(tmp_path: Path):
    target = tmp_path / "sub" / "data.json"
    config.write_json_atomic(target, {"a": 1})
    config.write_json_atomic(target, {"a": 2})

    assert json.loads(target.read_text(encoding="utf-8")) == {"a": 2}
    assert os.listdir(target.parent) == ["data.json"]
    if os.name != "nt":
        assert (target.parent.stat().st_mode & 0o777) == 0o700
        assert (target.stat().st_mode & 0o777) == 0o600


def test_state_files_and_audit_log_use_private_permissions(instance):
    cfg = {"profiles": ["dev"], "regions": ["us-east-1"], "cache_expiry_days": 14}
    assert config.save_config(cfg) is True

    srv = instance("dev-web-01", "i-0001")
    config.save_history("dev", "us-east-1", srv)
    config.add_favorite("dev", "us-east-1", srv)
    config.add_port_preset("dev-db", 5432, 5432, "db.internal")
    config.save_search_term("dev-web")
    config.log_connection("dev", "us-east-1", srv, "shell", duration_seconds=12)

    assert paths.log_file().exists()
    log_text = paths.log_file().read_text(encoding="utf-8")
    assert "timestamp,profile,region" in log_text
    assert "dev-web-01" in log_text

    if os.name != "nt":
        assert (paths.state_dir().stat().st_mode & 0o777) == 0o700
        for fpath in (
            paths.config_file(),
            paths.history_file(),
            paths.favorites_file(),
            paths.port_presets_file(),
            paths.search_history_file(),
            paths.log_file(),
        ):
            assert (fpath.stat().st_mode & 0o777) == 0o600, f"expected 0600 on {fpath}"
