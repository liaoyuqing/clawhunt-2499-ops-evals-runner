"""网关单测：请求体归集码、桩确定性、HTTP 客户端重试与错误分类。"""

import json
from pathlib import Path

import pytest

from ops.evals.gateway import (
    GatewayError, HttpGateway, RawResponse, StubGateway, Transport,
    build_request_payload,
)
from ops.evals.models import FEATURE_CODE, GatewayCall, Sample
from ops.evals.templates import build_messages, load_templates, template_spec

REGISTRY = Path(__file__).resolve().parents[1] / "evals" / "templates" / "registry.json"


def make_sample():
    return Sample(
        id="ep-001",
        input={"brief": "连锁咖啡会员日活跃提升", "channel": "私域社群"},
        expected_points=["预算拆分", "风险预案"],
        checks={"required_keys": ["title"], "keywords": ["会员日"]},
    )


def make_call(version="v2", sample=None, run_id="run-001"):
    body = sample or make_sample()
    spec = template_spec(load_templates(REGISTRY), version, "event_plan")
    return GatewayCall(
        function="event_plan",
        template_version=version,
        sample=body,
        model="eval-model",
        messages=build_messages(spec, body),
        seed=42,
        temperature=0.2,
        run_id=run_id,
    )


class FakeTransport(Transport):
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, body, headers, timeout):
        self.calls.append({"url": url, "body": body, "headers": headers, "timeout": timeout})
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def ok_body(output=None, **extra):
    payload = {"output": output or {"title": "t"}, "usage": {"prompt_tokens": 11, "completion_tokens": 7},
               "request_id": "req-1", "model": "eval-model"}
    payload.update(extra)
    return RawResponse(status=200, headers={}, body=json.dumps(payload).encode("utf-8"))


def test_payload_carries_ops_eval_feature_code():
    payload = build_request_payload(make_call())
    assert payload["feature_code"] == FEATURE_CODE == "ops.eval"
    assert payload["metadata"]["billing_feature"] == "ops.eval"
    assert payload["tags"][0] == "ops.eval"
    assert payload["metadata"]["template_version"] == "v2"
    assert payload["metadata"]["run_id"] == "run-001"
    assert payload["seed"] == 42


def test_payload_never_leaks_sample_fixture_or_expectations():
    payload = build_request_payload(make_call())
    text = json.dumps(payload, ensure_ascii=False)
    assert "预算拆分" not in text
    assert "expected_points" not in text
    assert "checks" not in text
    assert payload["messages"][-1]["role"] == "user"


def test_stub_is_deterministic_for_same_seed():
    first = StubGateway(seed=7).generate(make_call())
    second = StubGateway(seed=7).generate(make_call())
    assert first.output == second.output
    assert first.usage == second.usage
    assert first.latency_ms == second.latency_ms
    assert first.request_id == second.request_id


def test_stub_output_changes_with_version():
    v1 = StubGateway(seed=7).generate(make_call("v1")).output
    v2 = StubGateway(seed=7).generate(make_call("v2")).output
    assert v1 != v2
    assert "risks" in v2 and "risks" not in v1


def test_http_client_parses_success_response():
    transport = FakeTransport([ok_body()])
    gateway = HttpGateway("https://gw.example.com", transport=transport)
    response = gateway.generate(make_call())
    assert response.output == {"title": "t"}
    assert response.usage.total_tokens == 18
    assert response.request_id == "req-1"
    assert response.attempts == 1


def test_http_client_parses_json_string_output():
    raw = RawResponse(status=200, headers={},
                      body=json.dumps({"output": json.dumps({"title": "t2"}, ensure_ascii=False)}).encode("utf-8"))
    gateway = HttpGateway("https://gw.example.com", transport=FakeTransport([raw]))
    assert gateway.generate(make_call()).output == {"title": "t2"}


def test_request_url_appends_generate_path():
    transport = FakeTransport([ok_body()])
    HttpGateway("https://gw.example.com/openai/", transport=transport).generate(make_call())
    assert transport.calls[0]["url"] == "https://gw.example.com/openai/v1/generate"


def test_credential_goes_to_header_not_body():
    transport = FakeTransport([ok_body()])
    token = "unit-test-token"
    HttpGateway("https://gw.example.com", credential=token, transport=transport).generate(make_call())
    call = transport.calls[0]
    assert call["headers"]["Authorization"] == "Bearer " + token
    assert call["headers"]["X-Feature-Code"] == "ops.eval"
    assert token.encode() not in call["body"]


def test_missing_credential_sends_no_authorization_header():
    transport = FakeTransport([ok_body()])
    HttpGateway("https://gw.example.com", transport=transport).generate(make_call())
    assert "Authorization" not in transport.calls[0]["headers"]


def test_retryable_status_is_retried_then_succeeds():
    transport = FakeTransport([RawResponse(status=503, headers={}, body=b"busy"), ok_body()])
    gateway = HttpGateway("https://gw.example.com", retries=2, backoff=0.0, transport=transport)
    response = gateway.generate(make_call())
    assert response.attempts == 2
    assert len(transport.calls) == 2
    assert gateway.attempt_total == 2


def test_client_error_is_not_retried():
    transport = FakeTransport([RawResponse(status=400, headers={}, body=b"bad request")])
    gateway = HttpGateway("https://gw.example.com", retries=2, backoff=0.0, transport=transport)
    with pytest.raises(GatewayError) as info:
        gateway.generate(make_call())
    assert info.value.kind == "client_error"
    assert info.value.retryable is False
    assert len(transport.calls) == 1


def test_rate_limit_is_exhausted_after_retries():
    transport = FakeTransport([RawResponse(status=429, headers={"Retry-After": "1"}, body=b"slow down")] * 3)
    gateway = HttpGateway("https://gw.example.com", retries=2, backoff=0.0, transport=transport)
    with pytest.raises(GatewayError) as info:
        gateway.generate(make_call())
    assert info.value.kind == "rate_limited"
    assert info.value.attempts == 3
    assert len(transport.calls) == 3


def test_timeout_error_is_retryable_and_reraised():
    transport = FakeTransport([GatewayError("timeout", "网关请求超时", retryable=True)] * 3)
    gateway = HttpGateway("https://gw.example.com", retries=2, backoff=0.0, transport=transport)
    with pytest.raises(GatewayError) as info:
        gateway.generate(make_call())
    assert info.value.kind == "timeout"
    assert info.value.attempts == 3


def test_invalid_json_response_is_not_retried():
    transport = FakeTransport([RawResponse(status=200, headers={}, body=b"<html>oops</html>")])
    gateway = HttpGateway("https://gw.example.com", retries=2, backoff=0.0, transport=transport)
    with pytest.raises(GatewayError) as info:
        gateway.generate(make_call())
    assert info.value.kind == "invalid_response"
    assert len(transport.calls) == 1


def test_empty_output_object_is_invalid_response():
    raw = RawResponse(status=200, headers={}, body=json.dumps({"output": None}).encode("utf-8"))
    gateway = HttpGateway("https://gw.example.com", retries=0, backoff=0.0, transport=FakeTransport([raw]))
    with pytest.raises(GatewayError) as info:
        gateway.generate(make_call())
    assert info.value.kind == "invalid_response"


def test_base_url_is_required():
    with pytest.raises(GatewayError) as info:
        HttpGateway("")
    assert info.value.kind == "config"
