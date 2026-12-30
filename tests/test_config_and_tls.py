"""Tests for config loading/validation, CA bundle merging, and fail-closed TLS."""

from __future__ import annotations

import os
import warnings
from pathlib import Path

import pytest

from ssmbox import cabundle, config, paths, tls


def test_load_config_zero_config_infers_region_from_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("AWS_REGION", "eu-central-1")
    cfg = config.load_config()
    assert cfg["default_region"] == "eu-central-1"
    assert cfg["regions"] == ["eu-central-1"]
    assert cfg["profiles"] == []


def test_load_config_expands_env_and_validates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TEST_BUCKET", "example-staging-bucket")
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "default_profile: dev\n"
        "default_region: us-east-1\n"
        "profiles:\n  - dev\n"
        "regions:\n  - us-east-1\n"
        "cache_expiry_days: 7\n"
        "s3_buckets:\n  dev/us-east-1: ${TEST_BUCKET}\n",
        encoding="utf-8",
    )
    loaded = config.load_config(cfg_file)
    assert loaded["s3_buckets"]["dev/us-east-1"] == "example-staging-bucket"
    assert config.validate_config(loaded) == []


def test_validate_config_catches_invalid_shapes():
    assert config.validate_config("not-a-dict")
    errs = config.validate_config({
        "profiles": ["", 123],
        "regions": "us-east-1",
        "cache_expiry_days": 0,
        "s3_buckets": ["not-a-dict"],
        "ca_bundle": 42,
    })
    assert len(errs) == 5


def test_tls_fail_closed_arms_insecure_request_warning():
    from urllib3.exceptions import InsecureRequestWarning

    tls.fail_closed_on_unverified_requests()
    with pytest.raises(InsecureRequestWarning):
        warnings.warn("unverified!", InsecureRequestWarning, stacklevel=1)
    assert tls.extract_truststore() is False or tls.extract_truststore() is True


def test_cabundle_merges_custom_ca_with_certifi_and_respects_no_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    custom_ca = tmp_path / "custom-ca.pem"
    custom_ca.write_text(
        "-----BEGIN CERTIFICATE-----\nMIIB_SYNTHETIC_TEST_CERT\n-----END CERTIFICATE-----\n",
        encoding="utf-8",
    )

    trust = cabundle.configure_ca_bundle(bundle_override=str(custom_ca))
    assert trust.kind == "combined-bundle"
    assert trust.bundle is not None
    combined = Path(trust.bundle)
    assert combined == paths.ca_bundle_cache_file()
    assert combined.exists()
    content = combined.read_text(encoding="utf-8", errors="replace")
    assert "MIIB_SYNTHETIC_TEST_CERT" in content
    assert os.environ["AWS_CA_BUNDLE"] == str(combined)
    assert os.environ["REQUESTS_CA_BUNDLE"] == str(combined)
    assert os.environ["SSL_CERT_FILE"] == str(combined)
    if os.name != "nt":
        assert (combined.stat().st_mode & 0o777) == 0o600

    # --no-ca-bundle clears env vars and reverts to standard roots
    trust_none = cabundle.configure_ca_bundle(no_bundle=True)
    assert trust_none.kind in ("certifi", "system-trust-store")
    assert "AWS_CA_BUNDLE" not in os.environ
    assert "certifi" in trust_none.describe() or "truststore" in trust_none.describe()

    # Reuse cached combined bundle on second run and resolve from config.yaml ca_bundle
    cfg_file = tmp_path / "cfg_with_ca.yaml"
    cfg_file.write_text(f"ca_bundle: {custom_ca}\n", encoding="utf-8")
    trust_cfg = cabundle.configure_ca_bundle(config_path=cfg_file)
    assert trust_cfg.kind == "combined-bundle"
    assert "combined CA bundle" in trust_cfg.describe()

    trust_explicit = cabundle.configure_ca_bundle(bundle_override=str(custom_ca), combine_with_certifi=False)
    assert trust_explicit.kind == "explicit-bundle"
    assert "explicit CA bundle" in trust_explicit.describe()


def test_config_history_favorites_regions_and_sftp_defaults(fake_home: Path, instance):
    aws_cfg = fake_home / ".aws" / "config"
    aws_cfg.write_text("[profile dev]\nregion = ap-northeast-1\n", encoding="utf-8")
    assert config.resolve_default_region({}) == "ap-northeast-1"
    assert config.resolve_default_region({"regions": ["eu-west-2"]}) == "eu-west-2"

    # Legacy single-dict history migration
    paths.history_file().parent.mkdir(parents=True, exist_ok=True)
    paths.history_file().write_text('{"profile": "dev", "region": "us-east-1", "instance": {"id": "i-1"}}', encoding="utf-8")
    assert len(config.load_history()) == 1

    srv = instance("dev-web-01", "i-1")
    config.add_favorite("dev", "us-east-1", srv)
    assert config.is_favorite("i-1") is True
    config.remove_favorite("i-1")
    assert config.is_favorite("i-1") is False

    sftp_cfg = config.load_sftp_config({"quick_sftp": {"key_ttl_minutes": 15}})
    assert sftp_cfg["key_ttl_minutes"] == 15
    assert sftp_cfg["ephemeral_sshd"] is True
