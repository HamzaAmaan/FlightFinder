"""Optional corporate TLS support (e.g. Zscaler or other HTTPS-inspecting proxies).

Set CORPORATE_CA_CERT to the path of your corporate root CA (PEM). When set:
  * the CA is trusted in addition to the normal public roots (certifi), and
  * Python 3.13+'s VERIFY_X509_STRICT flag is turned off, because many corporate root CAs
    (Zscaler included) don't mark Basic Constraints as critical and fail that check.
    Hostname and certificate-chain verification stay on.
When CORPORATE_CA_CERT is unset or empty (e.g. on GitHub Actions), nothing changes: every
client uses its normal default TLS settings.
"""
from __future__ import annotations

import hashlib
import os
import ssl
import tempfile
from functools import lru_cache
from pathlib import Path

import certifi
import requests
from requests.adapters import HTTPAdapter

from flightfinder.config import ConfigError

ENV_VAR = "CORPORATE_CA_CERT"


def corporate_ca_path() -> Path | None:
    """The configured corporate CA file, or None when not configured."""
    raw = os.environ.get(ENV_VAR, "").strip().strip('"').strip("'")
    if not raw:
        return None
    path = Path(raw).expanduser()
    if not path.is_file():
        raise ConfigError(f"{ENV_VAR} points to '{path}', which is not a file")
    if b"-----BEGIN CERTIFICATE-----" not in path.read_bytes():
        raise ConfigError(f"{ENV_VAR} file '{path}' does not contain a PEM certificate")
    return path


@lru_cache(maxsize=4)
def _bundle_for(ca_path: str, mtime: float) -> str:
    """Write certifi's public roots plus the corporate CA to a cached temp file."""
    data = Path(certifi.where()).read_bytes() + b"\n" + Path(ca_path).read_bytes() + b"\n"
    digest = hashlib.sha256(data).hexdigest()[:16]
    out = Path(tempfile.gettempdir()) / f"flightfinder-ca-{digest}.pem"
    if not out.exists():
        tmp = out.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(out)
    return str(out)


def ca_bundle() -> str | None:
    """Path to a CA bundle including the corporate CA, or None when not configured."""
    ca = corporate_ca_path()
    if ca is None:
        return None
    return _bundle_for(str(ca), ca.stat().st_mtime)


def ssl_context() -> ssl.SSLContext:
    """Default context, or one that trusts the corporate CA with strict mode relaxed."""
    bundle = ca_bundle()
    if bundle is None:
        return ssl.create_default_context()
    ctx = ssl.create_default_context(cafile=bundle)
    ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
    return ctx


class _ContextAdapter(HTTPAdapter):
    def __init__(self, context: ssl.SSLContext, **kwargs) -> None:
        self._context = context
        super().__init__(**kwargs)

    def init_poolmanager(self, *args, **kwargs):
        kwargs["ssl_context"] = self._context
        return super().init_poolmanager(*args, **kwargs)

    def proxy_manager_for(self, *args, **kwargs):
        kwargs["ssl_context"] = self._context
        return super().proxy_manager_for(*args, **kwargs)


def make_session() -> requests.Session:
    """A requests Session that honours CORPORATE_CA_CERT when it is set."""
    session = requests.Session()
    bundle = ca_bundle()
    if bundle is not None:
        session.mount("https://", _ContextAdapter(ssl_context()))
        session.verify = bundle
    return session
