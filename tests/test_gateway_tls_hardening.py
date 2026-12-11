"""TLS 加固的反例用例：证书指纹钉扎 + 固定可信包 + 不允许跳过校验。

对应预检 critic:safety 的整改要求：
- 指纹钉扎：握手后取对端证书 DER 算 SHA-256，不在允许列表就抛 GatewayError(kind="tls")；
- 固定可信包：ca_bundle 只加载该 PEM，不叠加系统 CA 库，文件不存在直接配置错误；
- 不存在任何跳过校验的开关，stub 模式传 TLS 开关必须报错（不允许静默失效）。

全部用例不联网：TLS 连接用假 socket 走握手后的校验分支，构造器只做本地检查。
"""

from __future__ import annotations

import hashlib
import ssl

import pytest

from ops.evals import gateway as gateway_module
from ops.evals.cli import build_parser
from ops.evals.gateway import (
    GatewayError,
    HttpGateway,
    PinnedHTTPSConnection,
    PinnedHTTPSHandler,
    UrllibTransport,
    certificate_fingerprint,
    normalize_pins,
)
from ops.evals.runner import RunOptions, _build_gateway

PIN_A = "a" * 64
PIN_B = "b" * 64


class FakeSock:
    """只有 getpeercert(binary_form=True) 的假 socket，够 enforce_pin 用。"""

    def __init__(self, der: bytes) -> None:
        self.der = der
        self.closed = False

    def getpeercert(self, binary_form: bool = False) -> bytes:
        return self.der if binary_form else b""

    def close(self) -> None:
        self.closed = True


def pinned_connection(pin, sock) -> PinnedHTTPSConnection:
    connection = PinnedHTTPSConnection("gw.example.com", pin_sha256=pin)
    connection.sock = sock
    return connection


def test_normalize_pins_accepts_prefix_and_uppercase():
    pins = normalize_pins(["SHA256:" + PIN_A.upper(), PIN_B])
    assert pins == (PIN_A, PIN_B)


@pytest.mark.parametrize("bad", ["abc", "z" * 64, "sha256:" + "0" * 63, ""])
def test_normalize_pins_rejects_malformed(bad):
    with pytest.raises(GatewayError) as info:
        normalize_pins([bad])
    assert info.value.kind == "config"


def test_certificate_fingerprint_is_sha256_hex():
    der = b"leaf-certificate-bytes"
    assert certificate_fingerprint(der) == hashlib.sha256(der).hexdigest()


def test_pin_match_passes_and_keeps_connection():
    der = b"leaf-certificate-bytes"
    sock = FakeSock(der)
    connection = pinned_connection([certificate_fingerprint(der)], sock)
    connection.enforce_pin()
    assert sock.closed is False


def test_pin_mismatch_rejects_and_closes():
    sock = FakeSock(b"attacker-certificate")
    connection = pinned_connection([PIN_A], sock)
    with pytest.raises(GatewayError) as info:
        connection.enforce_pin()
    assert info.value.kind == "tls"
    assert "指纹" in str(info.value)
    assert sock.closed is True


def test_no_pin_means_no_check():
    sock = FakeSock(b"whatever")
    connection = pinned_connection(None, sock)
    connection.enforce_pin()
    assert sock.closed is False


def test_transport_installs_pinned_handler_only_with_pin():
    plain = UrllibTransport()
    assert not any(isinstance(h, PinnedHTTPSHandler) for h in plain.opener.handlers)
    pinned = UrllibTransport(pin_sha256=[PIN_A])
    assert any(isinstance(h, PinnedHTTPSHandler) for h in pinned.opener.handlers)
    assert pinned.pin_sha256 == (PIN_A,)


def test_pinned_handler_passes_pin_and_context_to_connection(monkeypatch):
    handler = PinnedHTTPSHandler(context=ssl.create_default_context(), pin_sha256=[PIN_B])
    captured = {}

    def fake_do_open(conn_class, req, **kwargs):
        captured["class"] = conn_class
        captured.update(kwargs)
        return "response"

    monkeypatch.setattr(handler, "do_open", fake_do_open)
    assert handler.https_open(object()) == "response"
    assert captured["class"] is PinnedHTTPSConnection
    assert captured["pin_sha256"] == (PIN_B,)
    assert captured["context"] is handler._context


def test_missing_ca_bundle_is_config_error(tmp_path):
    missing = tmp_path / "nope.pem"
    with pytest.raises(GatewayError) as info:
        UrllibTransport(ca_bundle=str(missing))
    assert info.value.kind == "config"
    assert "CA bundle" in str(info.value)


def test_ca_bundle_is_passed_to_ssl_context(monkeypatch, tmp_path):
    bundle = tmp_path / "trusted.pem"
    bundle.write_text("-----BEGIN CERTIFICATE-----" + chr(10), encoding="utf-8")
    real = ssl.create_default_context
    calls = []

    def spy(*args, **kwargs):
        calls.append(kwargs)
        return real()

    monkeypatch.setattr(gateway_module.ssl, "create_default_context", spy)
    transport = UrllibTransport(ca_bundle=str(bundle))
    assert calls and calls[0].get("cafile") == str(bundle)
    assert transport.ssl_context.verify_mode == ssl.CERT_REQUIRED


def test_stub_mode_rejects_tls_switches():
    with pytest.raises(Exception) as info:
        _build_gateway(RunOptions(function="event_plan", gateway_mode="stub", pin_sha256=(PIN_A,)))
    assert "stub" in str(info.value)
    with pytest.raises(Exception) as info:
        _build_gateway(RunOptions(function="event_plan", gateway_mode="stub", ca_bundle="trusted.pem"))
    assert "stub" in str(info.value)


def test_http_mode_passes_tls_options():
    built = _build_gateway(RunOptions(function="event_plan", gateway_mode="http", gateway_url="https://gw.example.com",
                                     pin_sha256=(PIN_A,), ca_bundle=None))
    assert isinstance(built, HttpGateway)
    assert isinstance(built.transport, UrllibTransport)
    assert built.transport.pin_sha256 == (PIN_A,)


def test_cli_parses_comma_separated_pins():
    parser = build_parser()
    args = parser.parse_args(["run", "--function", "event_plan",
                              "--pin-sha256", PIN_A + "," + PIN_B])
    assert args.pin_sha256 == PIN_A + "," + PIN_B


def test_gateway_source_has_no_skip_verify_switch():
    source = (gateway_module.__file__ and open(gateway_module.__file__, encoding="utf-8").read()) or ""
    for token in ("CERT_NONE", "_create_unverified_context", "verify=False",
                  "check_hostname = False", "check_hostname=False"):
        assert token not in source, token
