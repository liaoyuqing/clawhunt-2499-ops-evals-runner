"""退出码契约：0=通过、1=闸门 FAIL、2=运行错误（README 第 7 节，cli.py 顶部注释）。

`python -m ops.evals run` 正常跑完时返回的是 run.json 里的 outcome.exit_code（0 或 1）；
cli.py 末尾那句 `return 2` 是「未知子命令」兜底分支：argparse 的 parser.error 会先抛
SystemExit(2)，所以正常路径走不到它——下面四条用例把这三个码钉住。
"""

import pytest

from ops.evals.cli import main
from test_runner_ac import DATASET, RATINGS, TEMPLATES, downgrade_dimension


def cli_args(out_dir, ratings=RATINGS, template_version="v1", run_id="exit-check"):
    return ["run", "--function", "event_plan",
            "--template-version", template_version, "--baseline", "v1",
            "--gateway", "stub", "--seed", "42",
            "--dataset", str(DATASET), "--templates", str(TEMPLATES),
            "--out", str(out_dir), "--run-id", run_id,
            "--ratings-a", str(ratings / "rater_a.csv"),
            "--ratings-b", str(ratings / "rater_b.csv"),
            "--quiet"]


def test_success_returns_zero(tmp_path):
    """闸门通过：退出码 0（不是 2）。"""
    assert main(cli_args(tmp_path / "ok")) == 0


def test_gate_failure_returns_one(tmp_path):
    """某一维度整体降 0.5 导致闸门 FAIL：退出码 1。"""
    ratings = downgrade_dimension(RATINGS, tmp_path / "ratings", "relevance")
    assert main(cli_args(tmp_path / "fail", ratings=ratings, template_version="v2")) == 1


def test_runtime_error_returns_two(tmp_path):
    """评测集缺失这类跑不起来的错误：退出码 2。"""
    code = main(["run", "--function", "event_plan",
                 "--dataset", str(tmp_path / "missing.json"),
                 "--out", str(tmp_path / "err"), "--quiet"])
    assert code == 2


def test_unknown_subcommand_is_rejected_with_two():
    """末尾 `return 2` 的兜底分支：argparse 先抛 SystemExit(2)，进程码同样是 2。"""
    with pytest.raises(SystemExit) as info:
        main(["nope"])
    assert info.value.code == 2
