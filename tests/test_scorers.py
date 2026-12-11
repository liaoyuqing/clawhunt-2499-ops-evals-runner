"""评分 CSV 固定包（evals/scorers）的一致性单测。

固定包是三个功能各自两份评分 CSV 的合并版，多一列 function；这里断言它与逐功能文件同源、
与 SHA256SUMS 清单一致，并且按 function 过滤后不会把别的功能的样例带进合并结果。
"""

import csv
import hashlib
from pathlib import Path

from ops.evals.ratings import load_rating_csv, merge_ratings

ROOT = Path(__file__).resolve().parents[1]
SCORERS = ROOT / "evals" / "scorers"
RATINGS = ROOT / "evals" / "ratings"
FUNCTIONS = ("event_plan", "channel_copy", "meeting_summary")
HEADER = "sample_id,function,template_version,dimension,score,veto,rater,note"


def read_rows(path):
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def test_header_is_documented_shape():
    text = (SCORERS / "rater_a.csv").read_text(encoding="utf-8").splitlines()
    assert text[0] == HEADER
    assert (SCORERS / "rater_b.csv").read_text(encoding="utf-8").splitlines()[0] == HEADER


def test_bundle_matches_per_function_files():
    for rater in ("rater_a", "rater_b"):
        bundle = read_rows(SCORERS / (rater + ".csv"))
        expected = []
        for function in FUNCTIONS:
            for row in read_rows(RATINGS / function / (rater + ".csv")):
                expected.append((row["sample_id"], function, row["template_version"], row["dimension"],
                                 row["score"], row["veto"], row["comment"]))
        actual = [(row["sample_id"], row["function"], row["template_version"], row["dimension"],
                   row["score"], row["veto"], row["note"]) for row in bundle]
        assert actual == expected
        assert sum(1 for row in bundle if row["rater"] != rater) == 0


def test_sha256_manifest_matches_files():
    lines = [line for line in (SCORERS / "SHA256SUMS").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 2
    listed = {}
    for line in lines:
        digest, name = line.split("  ")
        listed[name] = digest
    assert sorted(listed) == ["rater_a.csv", "rater_b.csv"]
    for name, digest in listed.items():
        actual = hashlib.sha256((SCORERS / name).read_bytes()).hexdigest()
        assert actual == digest


def test_function_column_filters_merge():
    tables = [load_rating_csv(SCORERS / "rater_a.csv", "rater_a"),
              load_rating_csv(SCORERS / "rater_b.csv", "rater_b")]
    merged, disagreements = merge_ratings(tables, "v1", "event_plan")
    assert merged
    assert all(sample_id.startswith("ep-") for sample_id, _ in merged)
    assert len(merged) == 20 * 3
    assert all(item["sample_id"].startswith("ep-") for item in disagreements)
    other, _ = merge_ratings(tables, "v1", "meeting_summary")
    assert all(sample_id.startswith("ms-") for sample_id, _ in other)


def test_note_column_is_comment():
    table = load_rating_csv(SCORERS / "rater_a.csv", "rater_a")
    assert table.rows[0].comment == "ok"
    assert table.rows[0].function == "event_plan"
    assert table.rows[0].rater == "rater_a"


def test_notes_and_raters_are_anonymized_enums():
    """rater 只允许代号，note/comment 只允许预定义枚举，避免夹带个人信息。"""
    allowed_notes = {"ok", "borderline", "missing_citation"}
    allowed_raters = {"rater_a", "rater_b"}
    paths = sorted(RATINGS.glob("*/rater_*.csv")) + [SCORERS / "rater_a.csv", SCORERS / "rater_b.csv"]
    assert len(paths) == 8
    for path in paths:
        rows = read_rows(path)
        assert len(rows) in (120, 360), path
        notes = {row.get("note") or row.get("comment") for row in rows}
        assert notes <= allowed_notes, (path, notes)
        raters = {row.get("rater") or path.stem for row in rows}
        assert raters <= allowed_raters, (path, raters)

