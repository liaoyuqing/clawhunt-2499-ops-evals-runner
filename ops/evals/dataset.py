"""评测集加载与结构校验。

所有字节都经过 ops/evals/safeload.py：大小上限、重复键、深度/键数、危险键、
字段级 schema（function / dimensions / samples / id / input / expected_points / checks）。
本模块只剩业务语义校验（样例 id 唯一），不做任何裸 json.loads。
"""

from __future__ import annotations

from pathlib import Path

from .errors import DatasetError, InputError
from .models import Dataset, Sample
from .safeload import DATASET_SCHEMA, GuardStats, safe_json_load


def load_dataset(path: Path) -> Dataset:
    """读取 JSON 评测集并做结构校验（样例 id 唯一、字段齐备）。"""
    stats = GuardStats()
    try:
        raw = safe_json_load(Path(path), schema=DATASET_SCHEMA, stats=stats)
    except InputError as exc:
        raise DatasetError(str(exc))

    samples = []
    seen = set()
    for index, item in enumerate(raw["samples"]):
        sample_id = item["id"]
        if sample_id in seen:
            raise DatasetError("样例 id 重复: " + sample_id)
        seen.add(sample_id)
        samples.append(Sample(
            id=sample_id,
            input=dict(item["input"]),
            expected_points=list(item.get("expected_points") or ()),
            checks=dict(item.get("checks") or {}),
        ))

    return Dataset(
        function=raw["function"],
        dataset_version=str(raw.get("dataset_version", "1.0")),
        dimensions=list(raw["dimensions"]),
        samples=samples,
    )
