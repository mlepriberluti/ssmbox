"""Hermetic test isolation for ssmbox.

No test can touch the developer's real ~/.aws, ~/.config/ssmbox, or ~/.ssmbox.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

_REAL_HOME = Path.home().resolve()
_REAL_AWS_DIR = (_REAL_HOME / ".aws").resolve()
_REAL_SSMBOX_DIR = (_REAL_HOME / ".ssmbox").resolve()

_AWS_ENV_PREFIXES = ("AWS_",)
_EXTRA_ENV_TO_CLEAR = (
    "SSMBOX_CONFIG",
    "SSMBOX_HOME",
    "SSMBOX_CACHE_DIR",
    "SSMBOX_AWS_DIR",
    "XDG_CONFIG_HOME",
    "REQUESTS_CA_BUNDLE",
    "SSL_CERT_FILE",
)


@pytest.fixture(autouse=True)
def isolate_filesystem_roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in list(os.environ):
        if key.startswith(_AWS_ENV_PREFIXES) or key in _EXTRA_ENV_TO_CLEAR:
            monkeypatch.delenv(key, raising=False)

    home = tmp_path / "home"
    aws_dir = home / ".aws"
    aws_dir.mkdir(parents=True)

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("SSMBOX_HOME", str(home / ".ssmbox"))
    monkeypatch.setenv("SSMBOX_AWS_DIR", str(aws_dir))

    from ssmbox import cache, paths

    paths.set_config_override(None)
    cache.reset_cache_memo()

    assert paths.aws_dir().resolve() != _REAL_AWS_DIR
    assert paths.state_dir().resolve() != _REAL_SSMBOX_DIR

    yield home

    paths.set_config_override(None)
    cache.reset_cache_memo()


@pytest.fixture
def fake_home(isolate_filesystem_roots: Path) -> Path:
    return isolate_filesystem_roots


def make_instance(
    name: str,
    iid: str,
    ip: str = "10.0.0.1",
    **extra: Any,
) -> dict[str, Any]:
    inst: dict[str, Any] = {
        "name": name,
        "id": iid,
        "ip": ip,
        "state": "running",
        "platform": "Linux",
        "tags": {"Name": name},
    }
    inst.update(extra)
    return inst


@pytest.fixture
def instance():
    return make_instance


@pytest.fixture
def sample_cache():
    """A synthetic multi-account cache with 5 EC2 instances across 2 profiles."""
    from ssmbox.cache import write_cache

    data = {
        "last_updated": "2026-10-01T00:00:00+00:00",
        "instances": {
            "dev": {
                "us-east-1": [
                    make_instance("dev-web-01", "i-0000000000000001", "10.0.0.1"),
                    make_instance("dev-api-01", "i-0000000000000002", "10.0.0.2"),
                    make_instance("dev-worker-01", "i-0000000000000003", "10.0.0.3"),
                    make_instance("dev-worker-02", "i-0000000000000004", "10.0.0.4"),
                ]
            },
            "staging": {
                "eu-west-1": [
                    make_instance(
                        "stg-web-db-01",
                        "i-0000000000000005",
                        "10.1.0.5",
                        tags={"Name": "stg-web-db-01", "Role": "database", "Tier": "web"},
                    ),
                ]
            },
        },
    }
    write_cache(data)
    return data
