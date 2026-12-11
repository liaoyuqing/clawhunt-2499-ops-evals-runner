"""评分 CSV 读取与两名评分人的合并规则。

合并口径（与 README 一致）：
1. 行键为 (sample_id, dimension)，template_version 为空表示该行适用于所有版本；
2. 同一 (样例, 维度) 两名评分人分差 > 1 记为分歧，在报告中单列，最终分取两人均分；
3. 一票否决任一人为否决即计否决；只有一名评分人给出分数时按一人分计并在报告中标注。

两种落盘形态都支持：
- 逐功能两份：evals/ratings/<function>/rater_a.csv、rater_b.csv（默认路径，列里不需要 function）；
- 仓库内固定两份：evals/scorers/rater_a.csv、rater_b.csv（合并三个功能，多一列 function，
  运行时按 --function 过滤，避免把别的功能的样例带进分歧表）。
列 note 与 comment 等价（note 优先）；rater 列给出时以列值为准，否则用调用方传入的标签。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from .errors import DatasetError, InputError
from .safeload import FUNCTIONS, TEMPLATE_VERSIONS, safe_csv_rows

REQUIRED_COLUMNS = ("sample_id", "dimension", "score")
OPTIONAL_COLUMNS = ("veto", "comment", "note", "template_version", "function", "rater")
DISAGREEMENT_THRESHOLD = 1.0
# 评分 CSV 的 score 只接受「十进制数字」这一种字符串形态：不收指数、正负号、前导小数点。
_SCORE_RE = re.compile(r"^(?:[0-9]+(?:\.[0-9]+)?)$")


@dataclass(frozen=True)
class RatingRow:
    sample_id: str
    dimension: str
    score: float
    veto: bool
    comment: str
    template_version: Optional[str]
    rater: str
    function: Optional[str] = None


@dataclass(frozen=True)
class MergedRating:
    score: float
    veto: bool
    rater_count: int
    disagreement: bool
    rater_scores: Dict[str, float]


@dataclass(frozen=True)
class RatingTable:
    path: Path
    rater: str
    rows: List[RatingRow]
    # 表头里不在 REQUIRED/OPTIONAL 白名单内的列：已忽略，名字留档供 run.json 记录与测试断言。
    dropped_columns: Tuple[str, ...] = ()


def _parse_bool(value: str) -> bool:
    text = (value or "").strip().lower()
    return text in {"1", "true", "yes", "y", "是", "否决"}


def load_rating_csv(path: Path, rater: str = "rater_a") -> RatingTable:
    """读一份评分 CSV：形状白名单 + 类型/范围 + 语义校验，未知列忽略并留档。

    形状口径（README §6.1）：必需列 sample_id/dimension/score，可选列白名单见
    OPTIONAL_COLUMNS；表头重复列、行比表头宽/窄、缺必需列、score 非十进制数字或
    超出 1-5、veto 非布尔、template_version/function 不在白名单，一律数据错误（退出码 2）。
    未知列不进入结果，记入 RatingTable.dropped_columns；原始字节统一经
    ops/evals/safeload.safe_csv_rows，InputError 在这里翻译成 DatasetError。
    """
    source = Path(path)
    dropped: List[str] = []
    try:
        raw_rows, _ = safe_csv_rows(
            source,
            required=REQUIRED_COLUMNS,
            optional=OPTIONAL_COLUMNS,
            numeric={"score": (1.0, 5.0)},
            choices={
                "template_version": ("",) + TEMPLATE_VERSIONS,
                "function": ("",) + FUNCTIONS,
            },
            bool_fields=("veto",),
            dropped_out=dropped,
        )
    except InputError as exc:
        raise DatasetError(str(exc))

    rows: List[RatingRow] = []
    seen: set = set()
    for index, raw in enumerate(raw_rows, start=2):
        sample_id = (raw.get("sample_id") or "").strip()
        dimension = (raw.get("dimension") or "").strip()
        if not sample_id or not dimension:
            raise DatasetError("评分 CSV 第 " + str(index) + " 行缺少 sample_id/dimension")
        score_text = (raw.get("score") or "").strip()
        if not _SCORE_RE.match(score_text):
            raise DatasetError("评分 CSV 第 " + str(index) + " 行 score 必须是十进制数字: " + score_text)
        score = float(score_text)
        if score < 1.0 or score > 5.0:
            raise DatasetError("评分 CSV 第 " + str(index) + " 行 score 超出 1-5")
        version = (raw.get("template_version") or "").strip() or None
        key = (sample_id, dimension, version)
        if key in seen:
            raise DatasetError("评分 CSV 第 " + str(index) + " 行重复: " + sample_id + "/" + dimension)
        seen.add(key)
        rows.append(RatingRow(
            sample_id=sample_id,
            dimension=dimension,
            score=score,
            veto=_parse_bool(raw.get("veto", "")),
            comment=((raw.get("note") or "").strip() or (raw.get("comment") or "").strip()),
            template_version=version,
            rater=((raw.get("rater") or "").strip() or rater),
            function=((raw.get("function") or "").strip() or None),
        ))
    return RatingTable(path=source, rater=rater, rows=rows, dropped_columns=tuple(dropped))


def merge_ratings(tables: Iterable[RatingTable], version: str,
                  function: Optional[str] = None) -> Tuple[Dict[Tuple[str, str], MergedRating], List[Dict[str, object]]]:
    """按版本过滤后合并所有评分表，返回 (合并结果, 分歧列表)。

    给了 function 时，带 function 列的合并表只保留该功能的行；逐功能文件没有该列，不受影响。

    合并均分的分母口径（报告第 3 节「维度均分」的可复算依据）：
    - 每个 (样例, 维度) 先取所有评分人分数的算术平均（下面 score=round(sum/len, 6)），
      于是每个样例的维度分本身就是 0.5 刻度的均值；
    - 维度均分再对「样例」取平均，等价于把分母写成「评分条数 = 样例数 × 评分人数」，
      总分子是全部评分人原始分之和。20 个样例 × 2 名评分人 = 40 条，
      最小刻度是 0.5 / 40 = 0.0125，所以 139.0 / 40 = 3.475 展示成 3.48 并不矛盾；
    - scripts/check_score_math.py 直接复用本函数与 load_rating_csv 复算，不改写解析。
    """
    grouped: Dict[Tuple[str, str], Dict[str, RatingRow]] = {}
    for table in tables:
        for row in table.rows:
            if row.template_version is not None and row.template_version != version:
                continue
            if row.function is not None and function is not None and row.function != function:
                continue
            key = (row.sample_id, row.dimension)
            bucket = grouped.setdefault(key, {})
            existing = bucket.get(row.rater)
            if existing is not None and abs(existing.score - row.score) > 1e-9:
                raise DatasetError("同一评分人对 " + row.sample_id + "/" + row.dimension + " 给了两个分数")
            bucket[row.rater] = row

    merged: Dict[Tuple[str, str], MergedRating] = {}
    disagreements: List[Dict[str, object]] = []
    for (sample_id, dimension), raters in grouped.items():
        scores = {name: row.score for name, row in raters.items()}
        veto = any(row.veto for row in raters.values())
        values = list(scores.values())
        disagreement = len(values) > 1 and (max(values) - min(values)) > DISAGREEMENT_THRESHOLD
        if disagreement:
            names = sorted(scores)
            disagreements.append({
                "sample_id": sample_id,
                "dimension": dimension,
                "scores": scores,
                "delta": round(max(values) - min(values), 3),
                "raters": names,
            })
        merged[(sample_id, dimension)] = MergedRating(
            score=round(sum(values) / len(values), 6),
            veto=veto,
            rater_count=len(values),
            disagreement=disagreement,
            rater_scores=scores,
        )
    return merged, disagreements
