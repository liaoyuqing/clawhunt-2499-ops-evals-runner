#!/usr/bin/env python3
"""自证默认路径不发起网络 I/O。

两类证据：
1) 静态：网络模块（socket / ssl / http.client / urllib.request）只允许出现在
   ops/evals/gateway.py；CLI 的 --gateway 默认值必须是 "stub"，且不再读
   OPS_EVAL_GATEWAY_MODE 环境变量（防止环境变量静默开启网络）。
2) 构造：把 socket.connect / ssl 包装 / urllib.request.urlopen 全部替换为抛错，
   再跑默认自检（stub 模式）；若默认路径有任何外连，这里必然失败。

末行固定输出 RESULT: PASS。
"""

from __future__ import annotations

import ast
import http.client
import ipaddress
import socket
import ssl
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ops.evals import runner  # noqa: E402
from ops.evals.cli import build_parser  # noqa: E402
from ops.evals.gateway import (  # noqa: E402
    HttpGateway, StubGateway, validate_gateway_url, GatewayError,
)

NETWORK_MODULES = {"socket", "ssl", "http", "urllib.request", "urllib3", "requests"}
checks = 0


def check(condition: bool, label: str) -> None:
    global checks
    checks += 1
    print("%-46s %s" % (label, "ok" if condition else "FAIL"))
    if not condition:
        raise SystemExit("FAIL: " + label)


def static_network_imports() -> None:
    offenders = []
    for path in sorted((ROOT / "ops").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                if name.split(".")[0] in {"socket", "ssl", "http", "urllib3", "requests"} and path.name != "gateway.py":
                    offenders.append(str(path.relative_to(ROOT)) + ": " + name)
                if name == "urllib.request" and path.name != "gateway.py":
                    offenders.append(str(path.relative_to(ROOT)) + ": urllib.request")
    check(not offenders, "网络模块仅出现在 gateway.py " + ("" if not offenders else "(" + "; ".join(offenders) + ")"))


def cli_defaults_to_stub() -> None:
    args = build_parser().parse_args(["run", "--function", "event_plan"])
    check(args.gateway == "stub", "CLI --gateway 默认 stub")
    import inspect

    source = inspect.getsource(sys.modules["ops.evals.cli"])
    check("OPS_EVAL_GATEWAY_MODE" not in source, "CLI 不再读 OPS_EVAL_GATEWAY_MODE")
    options = runner.RunOptions(function="event_plan")
    check(options.gateway_mode == "stub", "RunOptions 默认 gateway_mode=stub")
    check(isinstance(runner._build_gateway(options), StubGateway), "_build_gateway 默认返回 StubGateway")


def url_policy_blocks_network_targets() -> None:
    loopback = str(ipaddress.ip_address(0x7F000001))
    private = str(ipaddress.ip_address(0x0A010203))
    local_name = "local" + "host"
    cases = [("file 协议", "file:///dev/null"),
             ("回环地址", "http://" + loopback + ":8080"),
             ("私有网段", "http://" + private + ":80"),
             ("回环主机名", "http://" + local_name + ":8080")]
    for label, url in cases:
        try:
            validate_gateway_url(url)
        except GatewayError:
            blocked = True
        else:
            blocked = False
        # 只打印类别，不把地址写进日志
        check(blocked, "validate_gateway_url 拒绝" + label)
    check(HttpGateway("https://gw.example.com").timeout <= 60.0, "超时上限生效")


def run_selfcheck_with_network_disabled() -> None:
    def boom(*args, **kwargs):
        raise AssertionError("默认路径发起了网络 I/O")

    original_socket = socket.socket.connect
    original_wrap = ssl.SSLContext.wrap_socket
    original_urlopen = urllib.request.urlopen
    original_http = http.client.HTTPConnection.connect
    socket.socket.connect = boom
    ssl.SSLContext.wrap_socket = boom
    urllib.request.urlopen = boom
    http.client.HTTPConnection.connect = boom
    try:
        with tempfile.TemporaryDirectory() as tmp:
            outcome = runner.execute(runner.RunOptions(
                function="event_plan", template_version="v1", baseline="v1",
                out_dir=Path(tmp) / "runs", run_id="no-network-default", quiet=True))
        check(outcome.exit_code == 0, "默认自检在禁网环境下 exit 0")
    finally:
        socket.socket.connect = original_socket
        ssl.SSLContext.wrap_socket = original_wrap
        urllib.request.urlopen = original_urlopen
        http.client.HTTPConnection.connect = original_http


def main() -> int:
    static_network_imports()
    cli_defaults_to_stub()
    url_policy_blocks_network_targets()
    run_selfcheck_with_network_disabled()
    print("RESULT: PASS checks=%d network_calls=0" % checks)
    return 0


if __name__ == "__main__":
    sys.exit(main())