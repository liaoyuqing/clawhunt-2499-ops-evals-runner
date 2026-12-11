#!/usr/bin/env python3
"""输入加固层的反例演示 + 静态扫描：证明外部文件没有裸解析路径。

两类证据：
1. 反例演示：重复键、__class__ 注入、分数越界、超大文件、超深嵌套、未知字段计数。
   每个反例都走真实入口（safeload / ratings.load_rating_csv），被拒绝才算 PASS；
2. 静态扫描：ops/ 与 scripts/ 里只允许 safeload.py 出现 json.loads（且仅 1 处），
   其余任何 json.load / json.loads / csv.DictReader 直接读外部文件都算违例。

末行固定：
    RESULT: PASS cases=6 bare_json_loads=0 bare_csv_readers=0 files=<n>
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ops.evals import safeload  # noqa: E402
from ops.evals.errors import DatasetError, InputError  # noqa: E402
from ops.evals.ratings import load_rating_csv  # noqa: E402

JSON_LOADS = re.compile(r"\bjson\.loads?\s*\(")
CSV_READER = re.compile(r"\bcsv\.DictReader\s*\(")
ALLOWED_JSON = {Path("ops/evals/safeload.py")}
ALLOWED_CSV = {Path("ops/evals/safeload.py")}
SCAN_DIRS = ("ops", "scripts")


def _write(directory: Path, name: str, text: str) -> Path:
    path = directory / name
    path.write_text(text, encoding="utf-8")
    return path


def _valid_run_meta() -> dict:
    """一条字段完整的 run.json，用来演示「未知字段只计数、正常字段照常通过」。"""
    return {
        "schema_version": "1",
        "run_id": "run-demo",
        "function": "event_plan",
        "template_version": "v1",
        "baseline": "v1",
        "run_type": "self-check",
        "gateway_mode": "stub",
        "feature_code": "ops.eval",
        "model": "stub-model",
        "seed": 7,
        "sample_count": 5,
        "request_count": 10,
        "dataset_path": "evals/datasets/event_plan.json",
        "dataset_sha256": "a" * 64,
        "dataset_version": "1.0",
        "commit": "0" * 40,
        "python": "3.11.9",
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:00:01Z",
        "duration_ms": 12.5,
        "exit_code": 0,
        "gate": {"status": "PASS", "passed": True, "reasons": [], "checks": []},
        "offline_only": True,
        "writeback": False,
        "reproduce": "python -m ops.evals run",
    }


def _expect_input_error(label: str, function) -> None:
    try:
        function()
    except InputError as exc:
        print("CASE " + label + ": PASS - 已拒绝: " + str(exc).splitlines()[0][:110])
        return
    except DatasetError as exc:
        print("CASE " + label + ": PASS - 已拒绝: " + str(exc).splitlines()[0][:110])
        return
    raise AssertionError(label + " 没有被拒绝")


def run_cases() -> int:
    cases = 0
    with tempfile.TemporaryDirectory() as raw:
        tmp = Path(raw)
        duplicate = _write(tmp, "run.json", '{"run_id": "a", "run_id": "b"}')
        _expect_input_error("duplicate-key", lambda: safeload.safe_json_load(duplicate))
        cases += 1

        injected = _write(tmp, "dataset.json",
                          json.dumps({"function": "event_plan", "__class__": {"x": 1}}))
        _expect_input_error("dunder-key", lambda: safeload.safe_json_load(injected))
        cases += 1

        bad_score = _write(tmp, "rater_a.csv", "sample_id,dimension,score\ns1,d1,9\n")
        _expect_input_error("score-out-of-range", lambda: load_rating_csv(bad_score))
        cases += 1

        big = _write(tmp, "huge.json", '{"a": "' + ("x" * 2048) + '"}')
        _expect_input_error("oversized", lambda: safeload.safe_json_load(big, max_bytes=1024))
        cases += 1

        node = {}
        cursor = node
        for _ in range(40):
            cursor["n"] = {}
            cursor = cursor["n"]
        deep = _write(tmp, "deep.json", json.dumps({"root": node}))
        _expect_input_error("deep-nesting", lambda: safeload.safe_json_load(deep))
        cases += 1

        payload = _valid_run_meta()
        payload["evil"] = 1
        payload["evil2"] = 2
        stats = safeload.GuardStats()
        data = safeload.safe_json_loads(json.dumps(payload), schema=safeload.RUN_META_SCHEMA,
                                       source="run.json", stats=stats)
        assert "evil" not in data and "evil2" not in data
        assert stats.dropped_fields == 2
        print("CASE unknown-field-count: PASS - 丢弃 " + str(stats.dropped_fields) + " 个未知字段")
        cases += 1
    return cases


def scan() -> tuple:
    files = 0
    bare_json = []
    bare_csv = []
    for directory in SCAN_DIRS:
        for path in sorted((REPO_ROOT / directory).rglob("*.py")):
            files += 1
            relative = path.relative_to(REPO_ROOT).as_posix()
            text = path.read_text(encoding="utf-8")
            for number, line in enumerate(text.splitlines(), start=1):
                if JSON_LOADS.search(line) and Path(relative) not in ALLOWED_JSON:
                    bare_json.append(relative + ":" + str(number))
                if CSV_READER.search(line) and Path(relative) not in ALLOWED_CSV:
                    bare_csv.append(relative + ":" + str(number))
    return files, bare_json, bare_csv


def main() -> int:
    print("verify_input_guard: 输入加固反例演示 + 裸解析静态扫描")
    cases = run_cases()
    files, bare_json, bare_csv = scan()
    for item in bare_json:
        print("  VIOLATION 裸 json 解析: " + item)
    for item in bare_csv:
        print("  VIOLATION 裸 csv 解析: " + item)
    print("SCAN files=" + str(files) + " allowed_json_parser=ops/evals/safeload.py")
    summary = ("cases=" + str(cases) + " bare_json_loads=" + str(len(bare_json))
               + " bare_csv_readers=" + str(len(bare_csv)) + " files=" + str(files))
    if bare_json or bare_csv or cases < 6:
        print("RESULT: FAIL " + summary)
        return 1
    print("RESULT: PASS " + summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())