"""评分均分的可复算性：分母口径、展示值一致、对分数变化敏感。

这些用例直接复用 ops/evals/ratings 的读取与合并函数，和 scripts/check_score_math.py
走同一条代码路径；「均分对分数敏感」一条把 rater_b 的 relevance 全部下调 0.5，
合并均分必须精确下降 0.25（证明 3.55 / 3.48 / 3.50 是算出来的，不是写死的常量）。
"""

import dataclasses
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_score_math.py"
SCORERS = ROOT / "evals" / "scorers"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ops.evals.ratings import RatingTable, load_rating_csv, merge_ratings  # noqa: E402

EXPECTED = ("RESULT: PASS dimensions=3 samples=20 raters=2 scores=40 "
            "means=3.55,3.48,3.50 report=match")


def _tables():
    return [load_rating_csv(SCORERS / "rater_a.csv", "rater_a"),
            load_rating_csv(SCORERS / "rater_b.csv", "rater_b")]


def _dimension_mean(merged, dimension):
    keys = [key for key in merged if key[1] == dimension]
    scores = sum(sum(merged[key].rater_scores.values()) for key in keys)
    ratings = sum(merged[key].rater_count for key in keys)
    return scores / ratings, ratings


def test_score_math_script_reports_match():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run([sys.executable, str(SCRIPT)], cwd=str(ROOT), env=env,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    last = proc.stdout.strip().splitlines()[-1]
    assert last == EXPECTED
    assert "sum=142.0" in proc.stdout
    assert "sum=139.0" in proc.stdout
    assert "sum=140.0" in proc.stdout


def test_denominator_is_samples_times_raters():
    merged, _ = merge_ratings(_tables(), "v1", "event_plan")
    mean, ratings = _dimension_mean(merged, "relevance")
    assert ratings == 20 * 2
    assert abs(mean - 3.55) < 1e-9
    assert abs(0.5 / ratings - 0.0125) < 1e-12


def test_mean_drops_when_rater_b_scores_drop():
    tables = _tables()
    before, _ = merge_ratings(tables, "v1", "event_plan")
    lowered = []
    for table in tables:
        rows = []
        for row in table.rows:
            if table.rater == "rater_b" and row.dimension == "relevance" \
                    and (row.template_version in (None, "v1")):
                rows.append(dataclasses.replace(row, score=row.score - 0.5))
            else:
                rows.append(row)
        lowered.append(RatingTable(path=table.path, rater=table.rater, rows=rows))
    after, _ = merge_ratings(lowered, "v1", "event_plan")
    old, _ = _dimension_mean(before, "relevance")
    new, _ = _dimension_mean(after, "relevance")
    assert abs((old - new) - 0.25) < 1e-9
