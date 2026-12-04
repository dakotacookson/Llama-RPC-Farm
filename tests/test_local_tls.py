"""Loopback self-call TLS helpers trust the farm's own CA."""
import local_tls


def test_http_farm_needs_no_context(monkeypatch):
    monkeypatch.delenv("FARM_TLS_CERT", raising=False)
    monkeypatch.delenv("FARM_TLS_CA", raising=False)
    assert local_tls.https_enabled() is False
    assert local_tls.loopback_base(8199) == "http://127.0.0.1:8199"
    assert local_tls.ssl_context() is None
    assert local_tls.urlopen_kwargs() == {}


def test_https_loopback_without_ca_has_no_context(monkeypatch, tmp_path):
    cert = tmp_path / "server.crt"
    cert.write_text("x", encoding="utf-8")
    monkeypatch.setenv("FARM_TLS_CERT", str(cert))
    monkeypatch.delenv("FARM_TLS_CA", raising=False)
    assert local_tls.https_enabled() is True
    assert local_tls.loopback_base(8199) == "https://127.0.0.1:8199"
    assert local_tls.ssl_context() is None


def test_invalid_ca_degrades(monkeypatch, tmp_path):
    bad = tmp_path / "ca.crt"
    bad.write_text("not-a-cert", encoding="utf-8")
    monkeypatch.setenv("FARM_TLS_CA", str(bad))
    assert local_tls.ssl_context() is None
    monkeypatch.setenv("FARM_TLS_CA", str(tmp_path / "missing.crt"))
    assert local_tls.ssl_context() is None


def test_configured_ca_builds_context(monkeypatch, tmp_path):
    ca = tmp_path / "ca.crt"
    ca.write_text("dummy", encoding="utf-8")
    monkeypatch.setenv("FARM_TLS_CA", str(ca))
    sentinel = object()
    monkeypatch.setattr(local_tls.ssl, "create_default_context",
                        lambda cafile=None: sentinel)
    assert local_tls.ssl_context() is sentinel
    assert local_tls.urlopen_kwargs() == {"context": sentinel}
