"""HttpGateway 传输层安全口径：TLS 默认校验、自签走显式 CA bundle、代理可关、不存在跳过开关。

对应题面判词：默认 ssl.create_default_context() 校验证书链与主机名；不提供跳过校验的开关；
自签证书只能通过 ca_bundle 显式传 PEM 文件；代理默认跟随环境变量，trust_env_proxy=False 时不走代理。
"""

from __future__ import annotations

import ssl
import urllib.request
from pathlib import Path

import pytest

from ops.evals.gateway import GatewayError, HttpGateway, UrllibTransport

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_CA = Path(__file__).resolve().parent / "fixtures" / "test_ca.pem.txt"
GATEWAY_URL = "https://gateway.example.invalid"
CREDENTIAL = "unit-test-credential"


def test_default_transport_requires_certificate_and_hostname():
    transport = UrllibTransport()
    assert transport.ca_bundle is None
    assert transport.ssl_context.verify_mode == ssl.CERT_REQUIRED
    assert transport.ssl_context.check_hostname is True
    handlers = [handler for handler in transport.opener.handlers
                if isinstance(handler, urllib.request.HTTPSHandler)]
    assert handlers and handlers[0]._context is transport.ssl_context


def test_ca_bundle_builds_context_from_that_file():
    transport = UrllibTransport(ca_bundle=str(FIXTURE_CA))
    assert transport.ca_bundle == str(FIXTURE_CA)
    assert transport.ssl_context.verify_mode == ssl.CERT_REQUIRED
    assert transport.ssl_context.check_hostname is True
    subjects = [str(cert.get("subject")) for cert in transport.ssl_context.get_ca_certs()]
    assert any("ops-evals-test-ca" in subject for subject in subjects)


def test_missing_ca_bundle_raises_config_error(tmp_path: Path):
    missing = tmp_path / "no-such-ca.pem"
    with pytest.raises(GatewayError) as excinfo:
        UrllibTransport(ca_bundle=str(missing))
    assert excinfo.value.kind == "config"
    assert "CA bundle" in str(excinfo.value)


def test_invalid_ca_bundle_raises_config_error(tmp_path: Path):
    broken = tmp_path / "broken-ca.pem"
    broken.write_text("not a pem certificate", encoding="ascii")
    with pytest.raises(GatewayError) as excinfo:
        UrllibTransport(ca_bundle=str(broken))
    assert excinfo.value.kind == "config"


def test_trust_env_proxy_default_follows_environment(monkeypatch):
    monkeypatch.setenv("http_proxy", "http://proxy.example.invalid:8080")
    transport = UrllibTransport(trust_env_proxy=True)
    assert transport.trust_env_proxy is True
    assert transport.proxy_handler.proxies.get("http") == "http://proxy.example.invalid:8080"


def test_trust_env_proxy_false_ignores_environment(monkeypatch):
    monkeypatch.setenv("http_proxy", "http://proxy.example.invalid:8080")
    transport = UrllibTransport(trust_env_proxy=False)
    assert transport.trust_env_proxy is False
    assert transport.proxy_handler.proxies == {}


def test_no_certificate_verification_bypass_switch():
    source = (REPO_ROOT / "ops" / "evals" / "gateway.py").read_text(encoding="utf-8")
    for token in ("CERT_NONE", "check_hostname = False", "check_hostname=False",
                  "verify=False", "verify = False", "_create_unverified_context"):
        assert token not in source, "gateway.py 不应出现跳过校验的开关: " + token
    assert not hasattr(UrllibTransport, "verify")
    assert not hasattr(HttpGateway, "verify")


def test_http_gateway_passes_security_options_to_transport():
    gateway = HttpGateway(GATEWAY_URL, credential=CREDENTIAL, ca_bundle=str(FIXTURE_CA),
                          trust_env_proxy=False)
    assert isinstance(gateway.transport, UrllibTransport)
    assert gateway.transport.ca_bundle == str(FIXTURE_CA)
    assert gateway.transport.trust_env_proxy is False

