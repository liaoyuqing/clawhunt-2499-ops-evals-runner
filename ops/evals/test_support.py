"""单测 / 演示脚本专用夹具：假 Transport、派生降分评分 CSV。

运行期（``python -m ops.evals``）不会 import 本模块；它只服务 tests/ 与 scripts/，
让「真实网关主链」与「降分闸门」两类用例复用同一份夹具代码，避免测试里各写一套。
"""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List

from .dataset import load_dataset
from .gateway import RawResponse, Transport
from .safeload import safe_csv_rows, safe_json_loads

DIMENSION = "relevance"
DOWNGRADE = 0.5
RATING_COLUMNS = ("sample_id", "template_version", "dimension", "score", "veto", "comment")


def keywords_by_sample(dataset_path: Path) -> Dict[str, List[str]]:
    """读评测集，返回 {sample_id: 期望要点列表}，供假网关把要点写进输出。"""
    dataset = load_dataset(Path(dataset_path))
    return {sample.id: [str(item) for item in sample.checks.get("keywords", [])]
            for sample in dataset.samples}


def build_output(sample_id: str, template_version: str, keywords: List[str]) -> Dict[str, Any]:
    """构造 event_plan 的合法输出；v2 比 v1 多 risks / budget_split 两个字段。"""
    output: Dict[str, Any] = {
        "title": "样例活动方案 " + sample_id,
        "goal": "围绕拉新与复购设定可量化目标",
        "audience": "示例客群",
        "agenda": [
            {"phase": "预热", "detail": "提前三天在私域与门店同步活动信息"},
            {"phase": "爆发", "detail": "主推场次集中投放并叠加限时权益"},
            {"phase": "收尾", "detail": "复盘转化数据并沉淀可复用素材"},
        ],
        "channels": ["私域社群", "门店海报"],
        "kpis": ["参与人数", "转化率"],
        "notes": "；".join(keywords),
    }
    if template_version == "v2":
        output["risks"] = ["库存不足时启用预售", "投放超支时按周冻结预算"]
        output["budget_split"] = {"投放": 0.5, "权益": 0.35, "物料": 0.15}
    return output


class FakeTransport(Transport):
    """假 Transport：只替换 socket 层，HttpGateway.generate() 的请求体与解析照常执行。

    响应体是合法的网关 JSON（output 对象 + usage），不是 StubGateway 的返回结构。
    对同一 (sample_id, template_version) 返回固定内容；v1 与 v2 内容不同。
    """

    def __init__(self, keywords: Dict[str, List[str]], model: str = "fake-gateway-model") -> None:
        self.keywords = keywords
        self.model = model
        self.requests: List[Dict[str, Any]] = []
        self.responses: List[Dict[str, Any]] = []

    def post(self, url: str, body: bytes, headers: Dict[str, str], timeout: float) -> RawResponse:
        payload = safe_json_loads(body.decode("utf-8"), schema=None, source="fake-transport-request")
        metadata = payload.get("metadata") or {}
        function = str(metadata.get("function", ""))
        if function != "event_plan":
            raise AssertionError("FakeTransport 只覆盖 event_plan 夹具，收到: " + function)
        sample_id = str(metadata.get("sample_id", ""))
        version = str(metadata.get("template_version", ""))
        output = build_output(sample_id, version, self.keywords.get(sample_id, []))
        digest = hashlib.sha256((sample_id + "|" + version).encode("utf-8")).hexdigest()
        raw = {
            "request_id": "fake-" + digest[:12],
            "model": self.model,
            "output": output,
            "usage": {"prompt_tokens": 160, "completion_tokens": 80},
        }
        self.requests.append({"url": url, "headers": dict(headers), "payload": payload})
        self.responses.append(raw)
        return RawResponse(status=200, headers={"Content-Type": "application/json"},
                           body=json.dumps(raw, ensure_ascii=False).encode("utf-8"))


def _read_rating(path: Path) -> tuple[List[Dict[str, str]], List[str]]:
    rows, fields = safe_csv_rows(Path(path), required=RATING_COLUMNS,
                                 optional=("function", "rater", "note"))
    return rows, list(fields)


def _write_rating(path: Path, rows: List[Dict[str, str]], fieldnames: List[str]) -> None:
    with Path(path).open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({name: row.get(name, "") for name in fieldnames})


def downgrade_ratings(source_dir: Path, target_dir: Path, dimension: str = DIMENSION,
                      delta: float = DOWNGRADE) -> int:
    """把 v2 的某维度分数改成「同一样例 v1 分数 - delta」，返回改动的行数（两份评分人合计）。"""
    source_dir = Path(source_dir)
    target_dir = Path(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    changed = 0
    for name in ("rater_a.csv", "rater_b.csv"):
        rows, fieldnames = _read_rating(source_dir / name)
        baseline = {row["sample_id"]: float(row["score"]) for row in rows
                    if row.get("template_version") == "v1" and row.get("dimension") == dimension}
        for row in rows:
            if row.get("template_version") != "v2" or row.get("dimension") != dimension:
                continue
            if row["sample_id"] not in baseline:
                continue
            row["score"] = format(baseline[row["sample_id"]] - float(delta), ".2f")
            changed += 1
        _write_rating(target_dir / name, rows, fieldnames)
    return changed

