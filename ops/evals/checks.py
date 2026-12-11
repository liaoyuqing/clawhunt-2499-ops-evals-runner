"""检查器：Schema 校验、期望要点覆盖、结构完整性、引用校验。

Schema 与检查器分开计数：Schema 合格率进闸门；检查器 error 率只做趋势观察；
引用校验只对 meeting_summary 生效，按问题条数统计。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List

TYPE_VALIDATORS = {
    "str": lambda value: isinstance(value, str) and bool(value.strip()),
    "int": lambda value: isinstance(value, int) and not isinstance(value, bool),
    "float": lambda value: isinstance(value, (int, float)) and not isinstance(value, bool),
    "list": lambda value: isinstance(value, list) and bool(value),
    "list[str]": lambda value: isinstance(value, list) and bool(value) and all(
        isinstance(item, str) and item.strip() for item in value),
    "list[obj]": lambda value: isinstance(value, list) and bool(value) and all(
        isinstance(item, dict) for item in value),
}


@dataclass
class CheckResult:
    schema_errors: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    reference_issues: List[str] = field(default_factory=list)

    @property
    def schema_ok(self) -> bool:
        return not self.schema_errors


def check_schema(output: Any, schema: Dict[str, str]) -> List[str]:
    """按模板的 output_schema 校验必填字段与类型/非空。"""
    if not isinstance(output, dict):
        return ["输出不是 JSON 对象"]
    errors: List[str] = []
    for key, type_name in schema.items():
        if key not in output:
            errors.append("缺少字段 " + key)
            continue
        validator = TYPE_VALIDATORS.get(type_name)
        if validator is not None and not validator(output[key]):
            errors.append("字段 " + key + " 不满足 " + type_name)
    return errors


def check_expectations(output: Dict[str, Any], sample: Any, function: str) -> List[str]:
    """期望要点覆盖 + 功能级结构要求（空章节、过短文案、动作项缺字段）。"""
    errors: List[str] = []
    text = json.dumps(output, ensure_ascii=False)
    missing = [str(keyword) for keyword in sample.checks.get("keywords", []) if str(keyword) not in text]
    if missing:
        errors.append("期望要点缺失: " + "、".join(missing))

    if function == "event_plan":
        if isinstance(output.get("agenda"), list) and len(output["agenda"]) < 3:
            errors.append("议程少于 3 个阶段")
        if isinstance(output.get("channels"), list) and len(output["channels"]) < 2:
            errors.append("渠道少于 2 个")
    elif function == "channel_copy":
        body = output.get("body")
        min_chars = int(sample.checks.get("min_body_chars", 60))
        if not isinstance(body, str) or len(body) < min_chars:
            errors.append("正文短于 " + str(min_chars) + " 字")
        if isinstance(output.get("hashtags"), list) and len(output["hashtags"]) < 2:
            errors.append("话题标签少于 2 个")
    elif function == "meeting_summary":
        if isinstance(output.get("decisions"), list) and not output["decisions"]:
            errors.append("决议为空")
        items = output.get("action_items")
        if isinstance(items, list):
            if len(items) < 2:
                errors.append("动作项少于 2 条")
            for item in items:
                if not isinstance(item, dict):
                    continue
                for key in ("owner", "task", "due"):
                    if not isinstance(item.get(key), str) or not item.get(key, "").strip():
                        errors.append("动作项缺少 " + key)
    return errors


def check_references(output: Dict[str, Any], sample: Any) -> List[str]:
    """引用校验（仅 meeting_summary）：id 必须存在、去重；给了片段就必须能对上来源。

    兼容既有只给 id 的模板输出：没有 citation_quotes 时只做 id 级校验（限制见
    README §13）。若输出带 citation_quotes（{来源 id: 原文片段}），则每条引用都必须
    给出片段，且片段必须是该来源 title/excerpt 的精确子串，防止「引用 id 对、内容错」。
    """
    sources = sample.input.get("sources") or []
    valid_ids = {str(item.get("id")) for item in sources if isinstance(item, dict) and item.get("id")}
    source_text = {}
    for item in sources:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        parts = [str(item.get(key)).strip() for key in ("title", "excerpt")
                 if isinstance(item.get(key), str) and str(item.get(key)).strip()]
        source_text[str(item.get("id"))] = chr(10).join(parts)
    citations = output.get("citations")
    issues: List[str] = []
    if not isinstance(citations, list) or not citations:
        return ["未给出引用"]
    seen = set()
    for citation in citations:
        if not isinstance(citation, str):
            issues.append("引用格式非法")
            continue
        if citation in seen:
            issues.append("引用重复: " + citation)
        seen.add(citation)
        if citation not in valid_ids:
            issues.append("引用不存在的来源: " + citation)
    quotes = output.get("citation_quotes")
    if quotes is not None:
        if not isinstance(quotes, dict):
            issues.append("引用片段格式非法")
        else:
            for citation in sorted(seen):
                quote = quotes.get(citation)
                if not isinstance(quote, str) or not quote.strip():
                    issues.append("引用缺少可核验片段: " + citation)
                    continue
                if citation in source_text and quote.strip() not in source_text[citation]:
                    issues.append("引用片段与来源不一致: " + citation)
            for key in quotes:
                if not isinstance(key, str):
                    issues.append("引用片段格式非法")
                elif key not in seen:
                    issues.append("引用片段指向未引用来源: " + key)
    return issues


def evaluate(output: Dict[str, Any], sample: Any, function: str, schema: Dict[str, str]) -> CheckResult:
    result = CheckResult()
    result.schema_errors = check_schema(output, schema)
    result.errors = check_expectations(output, sample, function)
    if function == "meeting_summary":
        result.reference_issues = check_references(output, sample)
    return result
