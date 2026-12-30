"""Filesystem roots for everything ssmbox reads or writes.

Every path is resolved dynamically via environment-variable overrides so tests
stay hermetic and never read or overwrite a user's real ``~/.aws``,
``~/.config/ssmbox``, or ``~/.ssmbox`` files.
"""

from __future__ import annotations

import os
from pathlib import Path

_CONFIG_OVERRIDE: Path | None = None


def set_config_override(path: str | Path | None) -> None:
    """Set or clear the active ``--config`` override for this process."""
    global _CONFIG_OVERRIDE
    _CONFIG_OVERRIDE = Path(path).expanduser() if path else None


def get_config_override() -> Path | None:
    """Return the active ``--config`` override, if set."""
    return _CONFIG_OVERRIDE


def _env_path(name: str) -> Path | None:
    """Return ``$name`` as an expanded Path, or None if unset/empty."""
    value = os.environ.get(name)
    return Path(value).expanduser() if value else None


def config_dir() -> Path:
    """Configuration directory. Honours ``XDG_CONFIG_HOME`` when set."""
    xdg = _env_path("XDG_CONFIG_HOME")
    if xdg is not None:
        return xdg / "ssmbox"
    return Path.home() / ".config" / "ssmbox"


def config_file(override: str | Path | None = None) -> Path:
    """Active ``config.yaml`` path.

    Precedence: explicit ``override`` -> process ``--config`` -> ``SSMBOX_CONFIG``
    -> ``$XDG_CONFIG_HOME/ssmbox/config.yaml`` -> ``~/.config/ssmbox/config.yaml``.
    """
    if override is not None:
        return Path(override).expanduser()
    if _CONFIG_OVERRIDE is not None:
        return _CONFIG_OVERRIDE
    return _env_path("SSMBOX_CONFIG") or config_dir() / "config.yaml"


def state_dir() -> Path:
    """Runtime state directory. ``SSMBOX_HOME`` overrides ``~/.ssmbox``."""
    return _env_path("SSMBOX_HOME") or Path.home() / ".ssmbox"


def cache_dir() -> Path:
    """Cache directory. ``SSMBOX_CACHE_DIR`` overrides ``<state_dir>``."""
    return _env_path("SSMBOX_CACHE_DIR") or state_dir()


def cache_file() -> Path:
    """EC2 instance cache JSON path."""
    return cache_dir() / "instance_cache.json"


def history_file() -> Path:
    """Recent connections JSON path."""
    return state_dir() / "last_session.json"


def favorites_file() -> Path:
    """Saved favorite instances JSON path."""
    return state_dir() / "favorites.json"


def log_file() -> Path:
    """Local CSV connection audit log path."""
    return state_dir() / "connection_log.csv"


def port_presets_file() -> Path:
    """Saved port-forwarding presets JSON path."""
    return state_dir() / "port_presets.json"


def search_history_file() -> Path:
    """Interactive search history JSON path."""
    return state_dir() / "search_history.json"


def grid_history_file() -> Path:
    """Recent multi-terminal grid history JSON path."""
    return state_dir() / "grid_history.json"


def ca_bundle_cache_file() -> Path:
    """Combined CA bundle path inside ``state_dir()``."""
    return state_dir() / "ca-bundle.pem"


def aws_dir() -> Path:
    """AWS configuration root. ``SSMBOX_AWS_DIR`` overrides ``~/.aws``."""
    return _env_path("SSMBOX_AWS_DIR") or Path.home() / ".aws"


def aws_config_file() -> Path:
    """``~/.aws/config``, or ``AWS_CONFIG_FILE`` if redirected."""
    return _env_path("AWS_CONFIG_FILE") or aws_dir() / "config"


def aws_credentials_file() -> Path:
    """``~/.aws/credentials``, or ``AWS_SHARED_CREDENTIALS_FILE`` if redirected."""
    return _env_path("AWS_SHARED_CREDENTIALS_FILE") or aws_dir() / "credentials"
