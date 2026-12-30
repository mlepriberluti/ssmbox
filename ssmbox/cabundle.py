"""Custom & corporate TLS CA bundle support.

Behind TLS-inspecting proxies, botocore and the AWS CLI need the custom root CA
merged with standard public roots (``certifi``) so both intercepted and direct
AWS endpoints validate cleanly without disabling TLS verification.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

import yaml

from ssmbox import paths, tls


@dataclass(frozen=True)
class TrustSource:
    """How TLS certificates will be verified for this run."""

    kind: str  # "explicit-bundle" | "combined-bundle" | "system-trust-store" | "certifi"
    bundle: str | None = None
    source_cert: str | None = None

    def describe(self) -> str:
        if self.kind == "combined-bundle":
            return f"combined CA bundle ({self.bundle}, source: {self.source_cert})"
        if self.kind == "explicit-bundle":
            return f"explicit CA bundle ({self.bundle})"
        if self.kind == "system-trust-store":
            return "system trust store (truststore injected)"
        return "certifi (botocore default)"


def _chmod_private(path: Path, mode: int) -> None:
    if os.name == "nt":
        return
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def get_or_create_combined_bundle(custom_bundle_path: Path) -> Path:
    """Merge a custom PEM certificate with standard roots from ``certifi``."""
    if not custom_bundle_path.exists():
        return custom_bundle_path

    try:
        import certifi

        certifi_path = Path(certifi.where())
    except ImportError:
        return custom_bundle_path

    try:
        if custom_bundle_path.resolve() == certifi_path.resolve():
            return custom_bundle_path

        custom_bytes = custom_bundle_path.read_bytes()
        certifi_bytes = certifi_path.read_bytes()

        if certifi_bytes in custom_bytes:
            return custom_bundle_path

        combined_file = paths.ca_bundle_cache_file()
        combined_file.parent.mkdir(parents=True, exist_ok=True)
        _chmod_private(combined_file.parent, 0o700)

        if combined_file.exists():
            combined_mtime = combined_file.stat().st_mtime
            if (
                combined_mtime >= custom_bundle_path.stat().st_mtime
                and combined_mtime >= certifi_path.stat().st_mtime
            ):
                return combined_file

        content = (
            certifi_bytes
            + b"\n\n# Custom CA bundle merged by ssmbox\n"
            + custom_bytes
        )
        fd, tmp = tempfile.mkstemp(dir=combined_file.parent, prefix=".ca-bundle.", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            _chmod_private(Path(tmp), 0o600)
            os.replace(tmp, combined_file)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

        return combined_file
    except Exception:
        return custom_bundle_path


def _resolve_bundle(
    config_path: Path | None = None,
    bundle_override: str | None = None,
    no_bundle: bool = False,
) -> str | None:
    """Resolve the CA bundle path from CLI flags, env, or ``config.yaml``.

    Precedence:
    1. ``no_bundle=True`` -> None (forces standard system/certifi trust)
    2. ``bundle_override`` -> explicit CLI ``--ca-bundle`` path
    3. ``AWS_CA_BUNDLE`` environment variable
    4. Optional ``ca_bundle`` key in ``config.yaml``
    """
    if no_bundle:
        return None

    if bundle_override:
        bundle = os.path.expandvars(os.path.expanduser(str(bundle_override)))
        if os.path.exists(bundle):
            return bundle
        return None

    env_bundle = os.environ.get("AWS_CA_BUNDLE")
    if env_bundle and os.path.exists(env_bundle):
        return env_bundle

    cfg = config_path if config_path is not None else paths.config_file()
    if not cfg.exists():
        return None

    try:
        with open(cfg, encoding="utf-8") as handle:
            data = yaml.safe_load(handle) or {}
        if not isinstance(data, dict):
            return None
        raw_bundle = data.get("ca_bundle")
    except Exception:
        return None

    if not raw_bundle:
        return None

    resolved = os.path.normpath(os.path.expandvars(os.path.expanduser(str(raw_bundle))))
    return resolved if os.path.exists(resolved) else None


def configure_ca_bundle(
    config_path: Path | None = None,
    bundle_override: str | None = None,
    no_bundle: bool = False,
    combine_with_certifi: bool = True,
) -> TrustSource:
    """Decide and apply how TLS certificates are verified for AWS SDK & CLI."""
    tls.fail_closed_on_unverified_requests()

    if no_bundle:
        os.environ.pop("AWS_CA_BUNDLE", None)
        os.environ.pop("REQUESTS_CA_BUNDLE", None)
        os.environ.pop("SSL_CERT_FILE", None)
        if tls.truststore_is_injected():
            return TrustSource("system-trust-store")
        return TrustSource("certifi")

    raw_bundle = _resolve_bundle(
        config_path=config_path,
        bundle_override=bundle_override,
        no_bundle=no_bundle,
    )

    if raw_bundle:
        bundle_path = Path(raw_bundle)
        if combine_with_certifi:
            combined_path = get_or_create_combined_bundle(bundle_path)
            bundle_to_use = str(combined_path)
            kind = "combined-bundle" if str(combined_path) != raw_bundle else "explicit-bundle"
        else:
            bundle_to_use = raw_bundle
            kind = "explicit-bundle"

        os.environ["AWS_CA_BUNDLE"] = bundle_to_use
        os.environ["REQUESTS_CA_BUNDLE"] = bundle_to_use
        os.environ["SSL_CERT_FILE"] = bundle_to_use
        tls.extract_truststore()
        return TrustSource(kind, bundle_to_use, raw_bundle)

    if tls.truststore_is_injected():
        return TrustSource("system-trust-store")
    return TrustSource("certifi")
