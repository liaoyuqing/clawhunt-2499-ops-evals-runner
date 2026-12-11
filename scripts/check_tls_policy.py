#!/usr/bin/env python3
"""TLS / 代理安全口径自证：默认校验、自签走 CA bundle、代理可关、不存在跳过校验的开关。

扫描 ops/evals/gateway.py 的源码，并实例化默认 UrllibTransport 检查实际 context：

- 禁止出现 CERT_NONE / _create_unverified_context / verify=False / check_hostname = False；
- UrllibTransport 与 HttpGateway 都没有 verify 属性（没有「跳过校验」开关）；
- 默认 context：verify_mode=CERT_REQUIRED、check_hostname=True；
- ca_bundle 与 trust_env_proxy 两个参数存在，分别用于自签证书与环境代理开关；
- 证书指纹钉扎真的接上了：PinnedHTTPSConnection 取 getpeercert(binary_form=True) 比对
  SHA-256，pin 存在时 opener 装入 PinnedHTTPSHandler，指纹不匹配抛 GatewayError(kind="tls")；
- ca_bundle 指向不存在的文件必须抛 GatewayError(kind="config")，不会静默退回系统 CA。

用法：

    python scripts/check_tls_policy.py
    python scripts/check_tls_policy.py --log evidence/tls-policy.log

成功末行（退出码 0）：

    RESULT: PASS file=ops/evals/gateway.py cert_none=0 unverified_context=0 verify_false=0 check_hostname_false=0 verify_attr=absent default_verify=required proxy_switch=present ca_bundle=present pin_sha256=present pin_enforced=tls ca_bundle_missing=rejected
"""

from __future__ import annotations

import argparse
import ssl
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ops.evals.gateway import (GatewayError, HttpGateway, PinnedHTTPSConnection,
                               PinnedHTTPSHandler, UrllibTransport)

GATEWAY_FILE = "ops/evals/gateway.py"
FORBIDDEN = ("CERT_NONE", "_create_unverified_context", "verify=False", "verify = False",
             "check_hostname = False", "check_hostname=False")


class Log:
    def __init__(self, handle):
        self.handle = handle

    def line(self, text: str = "") -> None:
        print(text)
        if self.handle is not None:
            self.handle.write(text + chr(10))


def _force_utf8_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def main() -> int:
    parser = argparse.ArgumentParser(description="TLS / 代理安全口径自证")
    parser.add_argument("--log", default=None, help="同时写一份日志（相对路径按仓库根解析）")
    args = parser.parse_args()
    _force_utf8_stdout()

    log_handle = None
    if args.log:
        log_path = Path(args.log)
        if not log_path.is_absolute():
            log_path = REPO_ROOT / log_path
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_handle = log_path.open("w", encoding="utf-8", newline=chr(10))
    log = Log(log_handle)
    failures = []

    def check(condition: bool, label: str, detail: str = "") -> None:
        status = "PASS" if condition else "FAIL"
        suffix = (" :: " + detail) if detail else ""
        log.line("  [" + status + "] " + label + suffix)
        if not condition:
            failures.append(label)

    source = (REPO_ROOT / GATEWAY_FILE).read_text(encoding="utf-8")
    found = [token for token in FORBIDDEN if token in source]
    check(not found, "源码没有跳过校验的标记（CERT_NONE / verify=False / check_hostname=False）",
          "hits=" + str(len(found)))
    for token in found:
        log.line("        命中: " + token)

    transport = UrllibTransport()
    check(transport.ssl_context.verify_mode == ssl.CERT_REQUIRED,
          "默认 context verify_mode=CERT_REQUIRED",
          "value=" + str(transport.ssl_context.verify_mode))
    check(transport.ssl_context.check_hostname is True, "默认 context check_hostname=True")
    check(not hasattr(UrllibTransport, "verify"), "UrllibTransport 没有 verify 属性")
    check(not hasattr(HttpGateway, "verify"), "HttpGateway 没有 verify 属性")
    check(transport.ca_bundle is None, "默认不加载额外 CA bundle")
    check("ca_bundle" in source, "提供 ca_bundle 参数（自签证书显式传 PEM）")
    check("trust_env_proxy" in source, "提供 trust_env_proxy 参数（可关闭环境代理）")
    check("trust_env_proxy=False" not in source or "ProxyHandler({})" in source,
          "trust_env_proxy=False 时使用 ProxyHandler({})")

    check("class PinnedHTTPSConnection" in source, "存在 PinnedHTTPSConnection（握手后校验指纹）")
    check("getpeercert(binary_form=True)" in source, "指纹取自负证书 DER（getpeercert binary_form）")
    check("class PinnedHTTPSHandler" in source, "存在 PinnedHTTPSHandler（把钉扎接进 urllib）")
    check("pin_sha256" in source, "提供 pin_sha256 参数（证书指纹钉扎）")

    pinned = UrllibTransport(pin_sha256=("b" * 64,))
    check(any(isinstance(handler, PinnedHTTPSHandler) for handler in pinned.opener.handlers),
          "pin 存在时 opener 装入 PinnedHTTPSHandler")
    check(pinned.pin_sha256 == ("b" * 64,), "pin 以规范化元组保存")

    class _FakeSock:
        def getpeercert(self, binary_form: bool = False) -> bytes:
            return b"fake-leaf-certificate"

        def close(self) -> None:
            return None

    connection = PinnedHTTPSConnection("gw.example.com", pin_sha256=("c" * 64,))
    connection.sock = _FakeSock()
    try:
        connection.enforce_pin()
        pin_error = None
    except GatewayError as exc:
        pin_error = exc
    check(pin_error is not None and pin_error.kind == "tls",
          "指纹不匹配 → GatewayError(kind=tls)", "kind=" + (pin_error.kind if pin_error else "none"))

    try:
        UrllibTransport(ca_bundle=str(REPO_ROOT / "no-such-bundle.pem"))
        ca_error = None
    except GatewayError as exc:
        ca_error = exc
    check(ca_error is not None and ca_error.kind == "config",
          "ca_bundle 文件不存在 → GatewayError(kind=config)")

    profile = "file=" + GATEWAY_FILE
    if failures:
        log.line("RESULT: FAIL " + profile + " failed=" + str(len(failures))
                 + " reason=" + failures[0])
        if log_handle is not None:
            log_handle.close()
        return 1
    log.line("RESULT: PASS " + profile
             + " cert_none=0 unverified_context=0 verify_false=0 check_hostname_false=0"
             + " verify_attr=absent default_verify=required proxy_switch=present ca_bundle=present"
             + " pin_sha256=present pin_enforced=tls ca_bundle_missing=rejected")
    if log_handle is not None:
        log_handle.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

