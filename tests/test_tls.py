import ssl
from pathlib import Path

import certifi
import pytest

from flightfinder import tls
from flightfinder.config import ConfigError


def fake_ca(tmp_path) -> Path:
    # Any PEM certificate works for these tests; reuse the first one from certifi.
    text = Path(certifi.where()).read_text()
    start = text.index("-----BEGIN CERTIFICATE-----")
    end = text.index("-----END CERTIFICATE-----", start) + len("-----END CERTIFICATE-----")
    p = tmp_path / "Corp Root CA.pem"
    p.write_text(text[start:end] + "\n")
    return p


def test_unset_means_default_behaviour(monkeypatch):
    monkeypatch.delenv(tls.ENV_VAR, raising=False)
    assert tls.ca_bundle() is None
    ctx = tls.ssl_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    assert ctx.verify_flags == ssl.create_default_context().verify_flags
    s = tls.make_session()
    assert s.verify is True and not isinstance(s.get_adapter("https://x"), tls._ContextAdapter)


def test_empty_value_is_unset(monkeypatch):
    monkeypatch.setenv(tls.ENV_VAR, "  ")
    assert tls.ca_bundle() is None


def test_set_builds_bundle_and_relaxes_only_strict(monkeypatch, tmp_path):
    ca = fake_ca(tmp_path)
    monkeypatch.setenv(tls.ENV_VAR, f'"{ca}"')  # quoted path with spaces
    bundle = tls.ca_bundle()
    content = Path(bundle).read_text()
    assert content.startswith(Path(certifi.where()).read_text()[:200]) and ca.read_text().strip() in content
    ctx = tls.ssl_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    assert not ctx.verify_flags & getattr(ssl, "VERIFY_X509_STRICT", 0)
    s = tls.make_session()
    assert s.verify == bundle and isinstance(s.get_adapter("https://x"), tls._ContextAdapter)


def test_bad_paths_raise(monkeypatch, tmp_path):
    monkeypatch.setenv(tls.ENV_VAR, str(tmp_path / "missing.pem"))
    with pytest.raises(ConfigError, match="not a file"):
        tls.ca_bundle()
    junk = tmp_path / "junk.pem"
    junk.write_text("hello")
    monkeypatch.setenv(tls.ENV_VAR, str(junk))
    with pytest.raises(ConfigError, match="PEM"):
        tls.ca_bundle()
