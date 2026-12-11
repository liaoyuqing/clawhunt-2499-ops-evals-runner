"""命令行入口：python -m ops.evals run --function ... --template-version ... --baseline ...

退出码约定（供 CI 直接使用）：0=PASS，1=FAIL（闸门不通过），2=运行错误。
"""

from __future__ import annotations

import argparse
import os
import sys
import traceback
from pathlib import Path
from typing import List, Optional, Tuple

from .errors import EvalError
from .gateway import DEFAULT_MODEL
from .paths import project_path
from .runner import RunOptions, execute

FUNCTIONS = ("event_plan", "channel_copy", "meeting_summary")
GATEWAY_MODES = ("stub", "http")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m ops.evals",
        description="运营辅助功能模板评测运行器（离线批跑 + 版本闸门）",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser("run", help="跑一个功能的版本对比评测并生成报告")
    run_parser.add_argument("--function", required=True, choices=FUNCTIONS, help="评测功能")
    run_parser.add_argument("--template-version", default="v2", help="目标模板版本（默认 v2）")
    run_parser.add_argument("--baseline", default="v1", help="基线模板版本（默认 v1）")
    run_parser.add_argument("--dataset", default=None, help="评测集 JSON 路径")
    run_parser.add_argument("--templates", default=None, help="模板注册表路径")
    run_parser.add_argument("--out", default=None, help="输出根目录（默认 evals/runs）")
    run_parser.add_argument("--gateway", default="stub",
                            choices=GATEWAY_MODES,
                            help="网关模式：stub（默认，离线桩，不联网）/ http（显式开启真实客户端）")
    run_parser.add_argument("--gateway-url", default=os.environ.get("OPS_EVAL_GATEWAY_URL"),
                            help="真实网关地址（http 模式必填，也可用环境变量）")
    run_parser.add_argument("--model", default=os.environ.get("OPS_EVAL_MODEL", DEFAULT_MODEL))
    run_parser.add_argument("--seed", type=int, default=42)
    run_parser.add_argument("--timeout", type=float, default=float(os.environ.get("OPS_EVAL_TIMEOUT", "30")))
    run_parser.add_argument("--retries", type=int, default=int(os.environ.get("OPS_EVAL_RETRIES", "2")))
    run_parser.add_argument("--allow-private-network", action="store_true",
                            help="允许 http 网关指向本机/私网地址（仅本地联调，默认拒绝）")
    run_parser.add_argument("--ca-bundle", default=os.environ.get("OPS_EVAL_CA_BUNDLE"),
                            help="固定可信包 PEM（只用这一包，不叠加系统 CA；仅 http 模式）")
    run_parser.add_argument("--pin-sha256", default=os.environ.get("OPS_EVAL_PIN_SHA256"),
                            help="证书 SHA-256 指纹（逗号分隔，可带 sha256: 前缀；仅 http 模式）")
    run_parser.add_argument("--ratings-a", default=None, help="评分人 A 的 CSV")
    run_parser.add_argument("--ratings-b", default=None, help="评分人 B 的 CSV")
    run_parser.add_argument("--run-id", default=None, help="自定义运行 ID（默认按功能/版本/时间生成）")
    run_parser.add_argument("--quiet", action="store_true", help="不打印运行摘要")
    return parser


def _split_pins(raw: Optional[str]) -> Tuple[str, ...]:
    """把逗号分隔的指纹串拆成元组；空值与逗号空段都丢掉，具体格式由 Gateway 层校验。"""
    if not raw:
        return ()
    return tuple(item.strip() for item in str(raw).split(",") if item.strip())


def _options_from_args(args: argparse.Namespace) -> RunOptions:
    dataset = Path(args.dataset) if args.dataset else project_path("evals", "datasets", args.function + ".json")
    templates = Path(args.templates) if args.templates else project_path("evals", "templates", "registry.json")
    out_dir = Path(args.out) if args.out else project_path("evals", "runs")
    return RunOptions(
        function=args.function,
        template_version=args.template_version,
        baseline=args.baseline,
        dataset_path=dataset,
        templates_path=templates,
        out_dir=out_dir,
        gateway_mode=args.gateway,
        gateway_url=args.gateway_url,
        gateway_key=os.environ.get("OPS_EVAL_GATEWAY_KEY"),
        model=args.model,
        seed=args.seed,
        timeout=args.timeout,
        retries=args.retries,
        allow_private_network=args.allow_private_network,
        ca_bundle=args.ca_bundle,
        pin_sha256=_split_pins(args.pin_sha256),
        ratings_a=Path(args.ratings_a) if args.ratings_a else None,
        ratings_b=Path(args.ratings_b) if args.ratings_b else None,
        run_id=args.run_id,
        quiet=args.quiet,
    )


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            outcome = execute(_options_from_args(args))
            return outcome.exit_code
        parser.error("未知子命令: " + str(args.command))
    except EvalError as exc:
        sys.stderr.write("[ops.evals] runtime error: " + str(exc) + chr(10))
        return 2
    except KeyboardInterrupt:
        sys.stderr.write("[ops.evals] interrupted" + chr(10))
        return 2
    except Exception as exc:
        sys.stderr.write("[ops.evals] unexpected error: " + str(exc) + chr(10))
        traceback.print_exc()
        return 2
    return 2
