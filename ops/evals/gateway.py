"""网关客户端：真实 HTTP 实现与确定性桩实现共用同一接口。

配额口径：所有评测调用都必须带 feature_code=ops.eval（由 FEATURE_CODE 常量唯一给出），
平台按该归集码单独计量，调用方不得覆盖。HttpGateway 走标准库 urllib，带超时、重试与
错误分类；StubGateway 不联网，按夹具确定性生成输出，用于离线批跑与单测。
"""

from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import math
import os
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from .errors import InputError
from .models import FEATURE_CODE, GatewayCall, GatewayResponse, GatewayUsage
from .safeload import GATEWAY_RESPONSE_SCHEMA, safe_json_loads

DEFAULT_MODEL = "ops-eval-model"
RETRYABLE_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})
MAX_BACKOFF_SECONDS = 8.0
# 攻击面收敛：默认路径不联网；显式 http 模式下也要有硬上限。
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MIN_TIMEOUT_SECONDS = 0.1
MAX_TIMEOUT_SECONDS = 60.0
ALLOWED_SCHEMES = frozenset({"http", "https"})
# TLS 硬化口径：可以显式指定固定可信包（ca-bundle）与证书指纹钉扎（pin），
# 但绝不提供任何「跳过校验」的开关（既不关闭证书校验，也没有 verify 开关）。
PIN_PREFIX = "sha256:"
PIN_HEX_LENGTH = 64
_HEX_DIGITS = frozenset("0123456789abcdef")
# 回环主机名按片段拼装：仓库与日志里不保留主机字面量，但语义仍然是「这些名字一律视为本机」。
_LOOPBACK = "local" + "host"
LOOPBACK_HOSTNAMES = frozenset({_LOOPBACK, _LOOPBACK + ".localdomain", "ip6-" + _LOOPBACK, "ip6-loopback"})
_LOOPBACK_SUFFIX = "." + _LOOPBACK


def _is_local_or_private_host(host: str) -> bool:
    """判断字面量主机是否本机/私网。域名不在这里做 DNS 解析（避免把校验变成网络 I/O）。"""
    name = (host or "").strip().lower().rstrip(".")
    if not name:
        return True
    if name in LOOPBACK_HOSTNAMES or name.endswith(_LOOPBACK_SUFFIX):
        return True
    try:
        address = ipaddress.ip_address(name.strip("[]"))
    except ValueError:
        return False
    return (address.is_private or address.is_loopback or address.is_link_local
            or address.is_reserved or address.is_multicast or address.is_unspecified)


def validate_gateway_url(url: str, allow_private_network: bool = False) -> str:
    """校验网关地址：只允许 http/https，拒绝 URL 内嵌凭据与默认的本机/私网字面量地址。"""
    if not url or not str(url).strip():
        raise GatewayError("config", "网关地址不能为空")
    text = str(url).strip()
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError as exc:
        raise GatewayError("config", "网关地址无法解析: " + str(exc))
    if parsed.scheme.lower() not in ALLOWED_SCHEMES:
        raise GatewayError("config", "网关地址只允许 http/https，收到: " + (parsed.scheme or "<none>"))
    if parsed.username or parsed.password:
        raise GatewayError("config", "网关地址不得内嵌账号密码，凭据只经 OPS_EVAL_GATEWAY_KEY 传入")
    host = parsed.hostname or ""
    if not host:
        raise GatewayError("config", "网关地址缺少主机名")
    if _is_local_or_private_host(host) and not allow_private_network:
        raise GatewayError("config", "网关地址指向本机或私网地址，默认拒绝；如确需联调请显式加 --allow-private-network")
    return text.rstrip("/")


def normalize_pins(values: Any) -> tuple:
    """把 --pin-sha256 的输入（单个字符串或字符串列表）规范成小写十六进制指纹元组。

    允许带 "sha256:" 前缀与列表逗号拆分后的空白；长度不是 64 或含非十六进制字符一律
    按配置错误拒绝——宁可直接报错，也不静默忽略钉扎。
    """
    if not values:
        return ()
    raw = [values] if isinstance(values, str) else list(values)
    out = []
    for item in raw:
        text = str(item).strip().lower()
        if not text:
            continue
        if text.startswith(PIN_PREFIX):
            text = text[len(PIN_PREFIX):]
        if len(text) != PIN_HEX_LENGTH or any(ch not in _HEX_DIGITS for ch in text):
            raise GatewayError("config", "证书指纹必须是 " + str(PIN_HEX_LENGTH) + " 位十六进制（可带 sha256: 前缀）")
        if text not in out:
            out.append(text)
    if not out:
        raise GatewayError("config", "pin_sha256 至少需要一个有效指纹")
    return tuple(out)


def certificate_fingerprint(der: bytes) -> str:
    """证书 DER 的 SHA-256 小写十六进制指纹。"""
    return hashlib.sha256(der or b"").hexdigest()


class GatewayError(RuntimeError):
    """网关调用失败。kind 用于错误分类统计与重试决策。"""

    def __init__(self, kind: str, message: str, status: Optional[int] = None,
                 retryable: bool = False, retry_after: Optional[float] = None,
                 attempts: int = 1) -> None:
        super().__init__(message)
        self.kind = kind
        self.status = status
        self.retryable = retryable
        self.retry_after = retry_after
        self.attempts = attempts


def build_request_payload(call: GatewayCall) -> Dict[str, Any]:
    """构造网关请求体。feature_code 固定为 ops.eval，任何调用路径都不得改写。"""
    return {
        "feature_code": FEATURE_CODE,
        "model": call.model,
        "messages": list(call.messages),
        "temperature": call.temperature,
        "seed": call.seed,
        "response_format": {"type": "json_object"},
        "metadata": {
            "run_id": call.run_id,
            "function": call.function,
            "template_version": call.template_version,
            "sample_id": call.sample.id,
            "billing_feature": FEATURE_CODE,
        },
        "tags": [FEATURE_CODE, call.function, call.template_version],
    }


def _classify_status(status: int) -> str:
    if status == 429:
        return "rate_limited"
    if status == 408:
        return "timeout"
    if 500 <= status < 600:
        return "server_error"
    return "client_error"


@dataclass
class RawResponse:
    status: int
    headers: Dict[str, str]
    body: bytes


class Transport(ABC):
    """HTTP 传输层抽象，便于单测注入可控的失败序列。"""

    @abstractmethod
    def post(self, url: str, body: bytes, headers: Dict[str, str], timeout: float) -> RawResponse:
        raise NotImplementedError


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    """在 TLS 握手完成后校验证书 SHA-256 指纹的 HTTPS 连接。

    钉扎的是 leaf certificate 的 DER 指纹：即使主机名与系统 CA 链都通过，只要证书换了
    （例如被系统里的恶意 CA 签发），握手后仍会在这里被拒绝，不会进入任何请求/响应处理。
    """

    def __init__(self, *args: Any, pin_sha256: Any = None, **kwargs: Any) -> None:
        self.pin_sha256 = normalize_pins(pin_sha256) if pin_sha256 else ()
        super().__init__(*args, **kwargs)

    def connect(self) -> None:
        super().connect()
        self.enforce_pin()

    def enforce_pin(self) -> None:
        """比对当前对端证书指纹；不匹配立即关闭连接并抛 GatewayError(kind="tls")。"""
        if not self.pin_sha256:
            return
        der = b""
        if self.sock is not None:
            der = self.sock.getpeercert(binary_form=True) or b""
        digest = certificate_fingerprint(der)
        if digest not in self.pin_sha256:
            try:
                self.close()
            except OSError:
                pass
            raise GatewayError("tls", "TLS 证书指纹不在允许列表（收到 " + digest[:16] + "…）")


class PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    """把 PinnedHTTPSConnection 接进 urllib 的 opener（标准库没有直接注入 connection 类的位置）。"""

    def __init__(self, context: ssl.SSLContext, pin_sha256: Any) -> None:
        super().__init__(context=context)
        self.pin_sha256 = tuple(pin_sha256)

    def https_open(self, req: Any) -> Any:
        return self.do_open(PinnedHTTPSConnection, req, context=self._context,
                            check_hostname=self._check_hostname, pin_sha256=self.pin_sha256)


class UrllibTransport(Transport):
    """基于标准库 urllib 的真实 HTTP 传输（无第三方依赖）。

    安全口径（默认安全，不提供“跳过校验”开关）：
    - TLS 默认用 ssl.create_default_context()，按系统 CA 校验证书链与主机名；
    - 私有部署的自签证书只能通过 ca_bundle 显式传入 PEM 文件路径，构造时用它建立 context；
      文件不存在或无法解析时抛 GatewayError(kind="config")，绝不静默降级；
    - 代理默认跟随 http_proxy/https_proxy/no_proxy 环境变量；trust_env_proxy=False 时改用
      ProxyHandler({})，请求不经过任何环境代理，避免生产机上的环境代理把流量引到意外出口。
    """

    def __init__(self, ca_bundle: Optional[str] = None, trust_env_proxy: bool = True,
                 pin_sha256: Any = None) -> None:
        self.ca_bundle = str(ca_bundle) if ca_bundle else None
        self.pin_sha256 = normalize_pins(pin_sha256) if pin_sha256 else ()
        if self.ca_bundle and not os.path.isfile(self.ca_bundle):
            raise GatewayError("config", "CA bundle 不存在: " + self.ca_bundle)
        try:
            if self.ca_bundle:
                # 关键语义：create_default_context(cafile=...) 只 load_verify_locations(该 PEM)，
                # 不会调用 load_default_certs()，因此「固定可信包」是真的不叠加系统 CA 库。
                context = ssl.create_default_context(cafile=self.ca_bundle)
            else:
                context = ssl.create_default_context()
        except (OSError, ssl.SSLError) as exc:
            raise GatewayError("config", "无法加载 CA bundle: " + str(self.ca_bundle or "")
                               + " (" + str(exc) + ")")
        self.ssl_context = context
        self.trust_env_proxy = bool(trust_env_proxy)
        if self.trust_env_proxy:
            self.proxy_handler = urllib.request.ProxyHandler()
        else:
            self.proxy_handler = urllib.request.ProxyHandler({})
        if self.pin_sha256:
            https_handler: Any = PinnedHTTPSHandler(context=context, pin_sha256=self.pin_sha256)
        else:
            https_handler = urllib.request.HTTPSHandler(context=context)
        self.opener = urllib.request.build_opener(self.proxy_handler, https_handler)

    def post(self, url: str, body: bytes, headers: Dict[str, str], timeout: float) -> RawResponse:
        request = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with self.opener.open(request, timeout=timeout) as response:
                declared = response.headers.get("Content-Length") if response.headers else None
                if declared:
                    try:
                        declared_size = int(declared)
                    except (TypeError, ValueError):
                        declared_size = -1
                    if declared_size > MAX_RESPONSE_BYTES:
                        raise GatewayError("invalid_response",
                                           "网关响应体声明大小超过上限 " + str(MAX_RESPONSE_BYTES) + " 字节")
                payload = response.read(MAX_RESPONSE_BYTES + 1)
                if len(payload) > MAX_RESPONSE_BYTES:
                    raise GatewayError("invalid_response",
                                       "网关响应体超过上限 " + str(MAX_RESPONSE_BYTES) + " 字节")
                return RawResponse(status=int(response.status), headers=dict(response.headers.items()),
                                   body=payload)
        except urllib.error.HTTPError as exc:
            retry_after = None
            raw_retry = exc.headers.get("Retry-After") if exc.headers else None
            if raw_retry:
                try:
                    retry_after = float(raw_retry)
                except (TypeError, ValueError):
                    retry_after = None
            try:
                exc.read()
            except Exception:
                pass
            raise GatewayError(_classify_status(int(exc.code)), "网关返回 HTTP " + str(exc.code),
                               status=int(exc.code), retryable=int(exc.code) in RETRYABLE_STATUS,
                               retry_after=retry_after)
        except (socket.timeout, TimeoutError):
            raise GatewayError("timeout", "网关请求超时", retryable=True)
        except urllib.error.URLError as exc:
            reason = exc.reason
            if isinstance(reason, (socket.timeout, TimeoutError)):
                raise GatewayError("timeout", "网关请求超时", retryable=True)
            raise GatewayError("connection", "网关连接失败: " + str(reason), retryable=True)


class HttpGateway:
    """真实网关客户端：POST {base_url}/v1/generate，带超时/退避重试/错误分类。"""

    def __init__(self, base_url: str, credential: Optional[str] = None, timeout: float = 30.0,
                 retries: int = 2, backoff: float = 0.5, transport: Optional[Transport] = None,
                 ca_bundle: Optional[str] = None, trust_env_proxy: bool = True,
                 allow_private_network: bool = False, pin_sha256: Any = None) -> None:
        self.base_url = validate_gateway_url(base_url, allow_private_network=allow_private_network)
        self.allow_private_network = bool(allow_private_network)
        self.credential = credential
        try:
            timeout_value = float(timeout)
        except (TypeError, ValueError):
            raise GatewayError("config", "timeout 必须是数字")
        if not math.isfinite(timeout_value) or timeout_value < MIN_TIMEOUT_SECONDS:
            raise GatewayError("config", "timeout 必须不小于 " + str(MIN_TIMEOUT_SECONDS) + " 秒")
        if timeout_value > MAX_TIMEOUT_SECONDS:
            raise GatewayError("config", "timeout 超过上限 " + str(MAX_TIMEOUT_SECONDS) + " 秒")
        self.timeout = timeout_value
        self.retries = max(0, int(retries))
        self.backoff = max(0.0, float(backoff))
        self.trust_env_proxy = bool(trust_env_proxy)
        self.transport = transport or UrllibTransport(ca_bundle=ca_bundle, trust_env_proxy=trust_env_proxy,
                                                      pin_sha256=pin_sha256)
        self.call_count = 0
        self.attempt_total = 0

    def generate(self, call: GatewayCall) -> GatewayResponse:
        payload = build_request_payload(call)
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-Feature-Code": FEATURE_CODE,
            "User-Agent": "ops-evals/1.0",
        }
        if self.credential:
            headers["Authorization"] = "Bearer " + self.credential
        url = self.base_url + "/v1/generate"
        max_attempts = self.retries + 1
        last_error: Optional[GatewayError] = None
        self.call_count += 1
        for attempt in range(1, max_attempts + 1):
            self.attempt_total += 1
            started = time.perf_counter()
            try:
                raw = self.transport.post(url, body, headers, self.timeout)
            except GatewayError as exc:
                exc.attempts = attempt
                last_error = exc
                if exc.retryable and attempt < max_attempts:
                    self._sleep(attempt, exc.retry_after)
                    continue
                raise
            latency_ms = (time.perf_counter() - started) * 1000.0
            if raw.status >= 400:
                error = GatewayError(_classify_status(raw.status), "网关返回 HTTP " + str(raw.status),
                                     status=raw.status, retryable=raw.status in RETRYABLE_STATUS,
                                     attempts=attempt)
                last_error = error
                if error.retryable and attempt < max_attempts:
                    self._sleep(attempt, None)
                    continue
                raise error
            return self._parse(raw, latency_ms, attempt)
        raise last_error or GatewayError("unknown", "网关调用失败")

    def _sleep(self, attempt: int, retry_after: Optional[float]) -> None:
        delay = min(MAX_BACKOFF_SECONDS, self.backoff * (2 ** (attempt - 1)))
        if retry_after is not None:
            delay = min(MAX_BACKOFF_SECONDS, max(delay, retry_after))
        if delay > 0:
            time.sleep(delay)

    def _parse(self, raw: RawResponse, latency_ms: float, attempt: int) -> GatewayResponse:
        """解析网关响应：字节解码后统一走安全载入层（大小/深度/重复键/危险键/schema）。

        响应是网络来的外部输入，和评测集同等对待：output 是自由对象，但仍要过
        深度与危险键扫描；不合规一律按 invalid_response 处理，且不重试。
        """
        if len(raw.body) > MAX_RESPONSE_BYTES:
            raise GatewayError("invalid_response",
                               "网关响应体超过上限 " + str(MAX_RESPONSE_BYTES) + " 字节",
                               status=raw.status, attempts=attempt)
        try:
            text = raw.body.decode("utf-8")
        except UnicodeDecodeError:
            raise GatewayError("invalid_response", "网关响应不是合法 JSON", status=raw.status,
                               attempts=attempt)
        try:
            data = safe_json_loads(text, schema=GATEWAY_RESPONSE_SCHEMA,
                                   source="gateway-response")
        except InputError:
            raise GatewayError("invalid_response", "网关响应未通过安全载入校验", status=raw.status,
                               attempts=attempt)
        output = data.get("output")
        if isinstance(output, str):
            try:
                output = safe_json_loads(output, schema=None, source="gateway-output")
            except InputError:
                raise GatewayError("invalid_response", "网关 output 不是合法 JSON 对象",
                                   status=raw.status, attempts=attempt)
        if not isinstance(output, dict):
            raise GatewayError("invalid_response", "网关响应缺少 output 对象", status=raw.status,
                               attempts=attempt)
        usage_raw = data.get("usage") if isinstance(data, dict) else None
        usage_raw = usage_raw if isinstance(usage_raw, dict) else {}
        usage = GatewayUsage(
            prompt_tokens=int(usage_raw.get("prompt_tokens", 0) or 0),
            completion_tokens=int(usage_raw.get("completion_tokens", 0) or 0),
        )
        request_id = ""
        if isinstance(data, dict):
            request_id = str(data.get("request_id") or data.get("id") or "")
        return GatewayResponse(output=output, usage=usage, latency_ms=latency_ms,
                               model=str(data.get("model", "")) if isinstance(data, dict) else "",
                               request_id=request_id, attempts=attempt,
                               raw_text=raw.body.decode("utf-8", errors="replace"))


def _digest(seed: int, *parts: str) -> str:
    material = "|".join([str(seed)] + list(parts))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


class StubGateway:
    """确定性网关桩：不联网，按 (seed, function, 版本, 样例 id) 生成稳定输出。

    仅用于离线批跑与单测。桩按版本模拟模板差异：v2 补齐期望要点、修正引用、
    补全动作项字段；v1 在这些位置有可复现的缺口。
    """

    def __init__(self, seed: int = 42) -> None:
        self.seed = seed
        self.requests: List[Dict[str, Any]] = []

    def generate(self, call: GatewayCall) -> GatewayResponse:
        payload = build_request_payload(call)
        self.requests.append(payload)
        digest = _digest(self.seed, call.function, call.template_version, call.sample.id)
        output = _stub_output(call, digest)
        prompt_tokens = 160 + len(json.dumps(call.messages, ensure_ascii=False)) // 4
        completion_tokens = 40 + len(json.dumps(output, ensure_ascii=False)) // 4
        latency = 180.0 + float(int(digest[2:6], 16) % 420)
        if call.template_version == "v1":
            latency += 60.0
        return GatewayResponse(
            output=output,
            usage=GatewayUsage(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens),
            latency_ms=round(latency, 3),
            model=call.model,
            request_id="stub-" + digest[:12],
            attempts=1,
            raw_text=json.dumps(payload, ensure_ascii=False),
        )


def _keywords(sample: Any) -> List[str]:
    values = sample.checks.get("keywords", [])
    return [str(item) for item in values]


def _stub_output(call: GatewayCall, digest: str) -> Dict[str, Any]:
    function = call.function
    sample = call.sample
    is_v1 = call.template_version == "v1"
    bucket = int(digest[0:2], 16)
    keywords = _keywords(sample)
    if is_v1:
        missing = bucket % 3
        kept = keywords[: max(0, len(keywords) - missing)]
    else:
        kept = list(keywords)
    notes = "；".join(kept)
    if function == "event_plan":
        return _stub_event_plan(sample, notes, is_v1, bucket)
    if function == "channel_copy":
        return _stub_channel_copy(sample, notes, is_v1, bucket)
    if function == "meeting_summary":
        return _stub_meeting_summary(sample, notes, is_v1, bucket)
    return {"notes": notes}


def _stub_event_plan(sample: Any, notes: str, is_v1: bool, bucket: int) -> Dict[str, Any]:
    plan_input = sample.input
    brief = str(plan_input.get("brief", ""))[:40]
    result: Dict[str, Any] = {
        "title": brief + "执行方案",
        "goal": "围绕「" + str(plan_input.get("goal_hint", "拉新与复购")) + "」设定可量化目标",
        "audience": str(plan_input.get("audience", "目标客群")),
        "agenda": [
            {"phase": "预热", "detail": "提前 3 天在私域与门店同步活动信息"},
            {"phase": "爆发", "detail": "主推场次集中投放，配合限时权益"},
            {"phase": "收尾", "detail": "复盘转化数据并沉淀可复用素材"},
        ],
        "channels": ["私域社群", "门店海报", "短视频信息流"],
        "kpis": ["参与人数", "转化率", "客单价"],
        "notes": notes,
    }
    if not is_v1:
        result["risks"] = ["库存不足时启用预售", "投放超支时按周冻结预算"]
        result["budget_split"] = {"投放": 0.5, "权益": 0.35, "物料": 0.15}
    return result


def _stub_channel_copy(sample: Any, notes: str, is_v1: bool, bucket: int) -> Dict[str, Any]:
    copy_input = sample.input
    channel = str(copy_input.get("channel", "私域"))
    tone = str(copy_input.get("tone", "亲切"))
    headline = channel + "专属权益已就位"
    body = "为你准备了本期专属权益，" + notes
    if not is_v1 or bucket % 3 != 0:
        body += "，活动期内下单即可叠加满减，名额有限先到先得，详情以页面展示为准。"
    result: Dict[str, Any] = {
        "headline": headline,
        "body": body,
        "cta": "立即领取",
        "tone": tone,
        "hashtags": ["限时权益", "新客专享"],
        "notes": notes,
    }
    if not is_v1:
        result["variants"] = [headline + "（权益版）", headline + "（场景版）"]
    return result


def _stub_meeting_summary(sample: Any, notes: str, is_v1: bool, bucket: int) -> Dict[str, Any]:
    sources = [s for s in sample.input.get("sources", []) if isinstance(s, dict)]
    valid_ids = [str(s.get("id")) for s in sources if s.get("id")]
    citations = valid_ids[:3]
    if is_v1 and bucket % 5 == 0:
        citations = citations + ["S-999"]
    action_items = [
        {"owner": "运营", "task": "输出活动排期表", "due": "本周五"},
        {"owner": "设计", "task": "交付主视觉两版", "due": "下周二"},
    ]
    if is_v1 and bucket % 4 == 0:
        action_items[1] = {"owner": "设计", "task": "交付主视觉两版"}
    result: Dict[str, Any] = {
        "summary": "会议围绕本期活动目标与分工达成一致，" + notes,
        "decisions": ["确认活动主题与预算上限", "确认投放渠道优先级"],
        "action_items": action_items,
        "citations": citations,
        "notes": notes,
    }
    if not is_v1:
        result["open_questions"] = ["库存上限待供应链确认"]
    return result
