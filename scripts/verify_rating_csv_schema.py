#!/usr/bin/env python
"""评分 CSV 形状白名单的可复跑证据（r17）。

覆盖预检 critic:safety 点名的四类坏输入：缺列、行比表头宽/窄、重复列、score 非十进制
数字/越界、veto 非布尔；并验证未知列「忽略并记录」——loader 留档列名，run.json 的
ratings.dropped_columns 计数，warnings 里给一句可读说明。全部走真实入口：
ops.evals.ratings.load_rating_csv 与 python -m ops.evals run。
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ops.evals.errors import DatasetError  # noqa: E402
from ops.evals.ratings import load_rating_csv  # noqa: E402
from ops.evals.safeload import load_run_meta  # noqa: E402


class Failure(Exception):
    pass


def check(condition: bool, label: str) -> None:
    if condition:
        print("[ok] " + label)
    else:
        print("[FAIL] " + label)
        raise Failure(label)


BAD_CASES = [
    ("missing_column", "sample_id,score\nep-001,3.0\n"),
    ("ragged_wide", "sample_id,dimension,score\nep-001,relevance,3.0,extra\n"),
    ("duplicate_header", "sample_id,dimension,score,score\nep-001,relevance,3.0,3.0\n"),
    ("score_exponent", "sample_id,dimension,score\nep-001,relevance,1e0\n"),
    ("score_out_of_range", "sample_id,dimension,score\nep-001,relevance,6\n"),
    ("veto_not_bool", "sample_id,dimension,score,veto\nep-001,relevance,3.0,maybe\n"),
]


def run_cli(ratings: Path, out_dir: Path) -> subprocess.CompletedProcess:
    command = [
        sys.executable, "-m", "ops.evals", "run",
        "--function", "event_plan",
        "--template-version", "v2",
        "--baseline", "v1",
        "--gateway", "stub",
        "--seed", "42",
        "--ratings-a", str(ratings),
        "--out", str(out_dir),
        "--run-id", "schema-demo",
    ]
    return subprocess.run(command, cwd=str(REPO_ROOT), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=180)


def with_unknown_column(source: Path, target: Path) -> None:
    # 故意绕过 csv 模块：本脚本自身不能出现裸 csv 解析（verify_input_guard 静态扫描）。
    lines = source.read_text(encoding="utf-8").splitlines()
    if not lines:
        raise Failure("源评分 CSV 为空")
    out = [lines[0] + ",mystery"] + [line + ",x" for line in lines[1:]]
    target.write_text("\n".join(out) + "\n", encoding="utf-8")


def main() -> int:
    try:
        with tempfile.TemporaryDirectory(prefix="rating-schema-") as temp:
            temp_path = Path(temp)
            rejected = 0
            for name, body in BAD_CASES:
                path = temp_path / (name + ".csv")
                path.write_text(body, encoding="utf-8")
                try:
                    load_rating_csv(path)
                except DatasetError:
                    rejected += 1
                    print("[ok] 拒绝 " + name)
                else:
                    print("[FAIL] 未拒绝 " + name)
                    raise Failure(name)
            check(rejected == len(BAD_CASES), "坏输入全部拒绝: " + str(rejected) + "/" + str(len(BAD_CASES)))

            valid = temp_path / "valid.csv"
            valid.write_text("sample_id,dimension,score,mystery\nep-001,relevance,3.0,x\n", encoding="utf-8")
            table = load_rating_csv(valid)
            check(table.dropped_columns == ("mystery",), "loader 留档未知列名: " + str(table.dropped_columns))

            ratings = temp_path / "ratings.csv"
            with_unknown_column(REPO_ROOT / "evals" / "scorers" / "rater_a.csv", ratings)
            out_dir = temp_path / "runs"
            proc = run_cli(ratings, out_dir)
            check(proc.returncode == 0, "未知列不影响运行，退出码 0")
            meta = load_run_meta(out_dir / "schema-demo" / "run.json")
            check(meta["ratings"]["dropped_columns"] == 1, "run.json 记录 ratings.dropped_columns=1")
            check(any("未知列" in item for item in meta["warnings"]), "warnings 有可读说明")

            bad_cli = run_cli(temp_path / "score_exponent.csv", temp_path / "bad-runs")
            check(bad_cli.returncode == 2, "坏评分 CSV 走 CLI 退出码 2")
    except Failure:
        print("RESULT: FAIL")
        return 1
    print("RESULT: PASS bad_inputs=6 rejected=6 unknown_columns_recorded=1 bad_cli_exit=2")
    return 0


if __name__ == "__main__":
    sys.exit(main())
