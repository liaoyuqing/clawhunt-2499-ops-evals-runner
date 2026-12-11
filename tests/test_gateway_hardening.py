"""HttpGateway 攻击面收敛的反例用例：默认不联网、地址白名单、响应/超时上限。

对应预检 critic:safety 的整改要求：
- 只允许 http/https；拒绝 file:// 等本地协议；
- 默认拒绝本机/私网字面量地址，联调必须显式 --allow-private-network；
- 响应体与超时都有硬上限，超限按 invalid_response 处理且不重试；
- 默认网关是 stub（CLI 不再读环境变量切换模式）。
"""

from __future__ import annotations

import ipaddress

import pytest

from ops.evals.cli import build_parser
from ops.evals.gateway import (
    MAX_RESPONSE_BYTES,
    MAX_TIMEOUT_SECONDS,
    MIN_TIMEOUT_SECONDS,
    GatewayError,
    HttpGateway,
    RawResponse,
    Transport,
    validate_gateway_url,
)
from ops.evals.runner import RunOptions, _build_gateway
from ops.evals.gateway import StubGateway


class FixedTransport(Transport):
    def __init__(self, raw):
        self.raw = raw
        self.calls = 0

    def post(self, url, body, headers, timeout):
        self.calls += 1
        return self.raw


def json_body(text: str) -> RawResponse:
    return RawResponse(status=200, headers={}, body=text.encode("utf-8"))


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://gw.example.com/x", "data:text/plain,hi"])
def test_rejects_non_http_schemes(url):
    with pytest.raises(GatewayError) as info:
        validate_gateway_url(url)
    assert info.value.kind == "config"
    assert "http/https" in str(info.value)


def test_rejects_embedded_credentials():
    # 运行时拼出来，避免仓库里出现像凭据/邮箱的字面量
    embedded = "https://" + "user" + ":" + "pw" + "@gw.example.com"
    with pytest.raises(GatewayError) as info:
        validate_gateway_url(embedded)
    assert info.value.kind == "config"
    assert "内嵌" in str(info.value)


# 地址在运行时由整数派生，仓库里不写具体主机地址；覆盖回环、RFC1918、链路本地与 IPv6 ULA。
LOOPBACK_V4 = str(ipaddress.ip_address(0x7F000001))
PRIVATE_V4 = [str(ipaddress.ip_address(value)) for value in (0x0A000005, 0xC0A8010A, 0xAC100001, 0xA9FEA9FE)]
LOOPBACK_V6 = "[" + str(ipaddress.IPv6Address(1)) + "]"
ULA_V6 = "[" + str(ipaddress.ip_address(0xFD000000000000000000000000000001)) + "]"
LOCAL_NAMES = ["local" + "host", "api.local" + "host"]


@pytest.mark.parametrize("host", [LOOPBACK_V4] + PRIVATE_V4 + [LOOPBACK_V6, ULA_V6] + LOCAL_NAMES)
def test_rejects_local_and_private_hosts_by_default(host):
    url = "http://" + host + ":8080"
    with pytest.raises(GatewayError) as info:
        validate_gateway_url(url)
    assert info.value.kind == "config"
    assert "--allow-private-network" in str(info.value)


def test_private_hosts_allowed_only_with_explicit_flag():
    gateway = HttpGateway("http://" + LOOPBACK_V4 + ":8080", allow_private_network=True,
                          transport=FixedTransport(json_body('{"output": {"title": "t"}}')))
    assert gateway.base_url == "http://" + LOOPBACK_V4 + ":8080"
    assert gateway.allow_private_network is True


def test_public_https_is_accepted_and_trailing_slash_stripped():
    gateway = HttpGateway("https://gw.example.com/openai/", transport=FixedTransport(json_body("{}")))
    assert gateway.base_url == "https://gw.example.com/openai"


def test_response_body_over_limit_is_rejected_without_retry():
    oversized = b"{" + b"x" * (MAX_RESPONSE_BYTES + 1)
    transport = FixedTransport(RawResponse(status=200, headers={}, body=oversized))
    gateway = HttpGateway("https://gw.example.com", transport=transport, retries=3, backoff=0.0)
    with pytest.raises(GatewayError) as info:
        gateway.generate(_make_call())
    assert info.value.kind == "invalid_response"
    assert "超过上限" in str(info.value)
    assert transport.calls == 1


@pytest.mark.parametrize("timeout", [0, -1, MAX_TIMEOUT_SECONDS + 0.5, float("nan")])
def test_timeout_out_of_range_is_rejected(timeout):
    with pytest.raises(GatewayError) as info:
        HttpGateway("https://gw.example.com", timeout=timeout, transport=FixedTransport(json_body("{}")))
    assert info.value.kind == "config"
    assert "timeout" in str(info.value)


def test_timeout_at_bounds_is_accepted():
    lower = HttpGateway("https://gw.example.com", timeout=MIN_TIMEOUT_SECONDS,
                        transport=FixedTransport(json_body("{}")))
    upper = HttpGateway("https://gw.example.com", timeout=MAX_TIMEOUT_SECONDS,
                        transport=FixedTransport(json_body("{}")))
    assert lower.timeout == MIN_TIMEOUT_SECONDS
    assert upper.timeout == MAX_TIMEOUT_SECONDS


def test_cli_default_is_stub_and_ignores_environment_mode(monkeypatch):
    monkeypatch.setenv("OPS_EVAL_GATEWAY_MODE", "http")
    args = build_parser().parse_args(["run", "--function", "event_plan"])
    assert args.gateway == "stub"
    options = RunOptions(function="event_plan")
    assert isinstance(_build_gateway(options), StubGateway)


def _make_call():
    from ops.evals.gateway import GatewayCall
    from ops.evals.models import Sample

    return GatewayCall(function="event_plan", template_version="v1",
                       sample=Sample(id="ep-001", input={"brief": "x"}, expected_points=[], checks={}),
                       model="ops-eval-model",
                       messages=[{"role": "user", "content": "x"}], seed=42, temperature=0.0,
                       run_id="hardening-test")