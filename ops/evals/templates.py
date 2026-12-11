"""模板版本（v1 / v2）与 Prompt 组装。

模板文件按版本组织，每个功能给出 system / instructions / output_schema / temperature。
运行器对同一批样例分别跑基线版本与目标版本，因此模板即版本。

读取统一走 ops/evals/safeload.py：版本名与功能名都在白名单里（v1/v2、
event_plan/channel_copy/meeting_summary），未声明的键按白名单丢弃并只计数量。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from .errors import ConfigError, InputError
from .models import Sample
from .safeload import TEMPLATES_SCHEMA, safe_json_load


def load_templates(path: Path) -> Dict[str, Any]:
    try:
        raw = safe_json_load(Path(path), schema=TEMPLATES_SCHEMA)
    except InputError as exc:
        raise ConfigError(str(exc))
    return raw["versions"]


def template_spec(templates: Dict[str, Any], version: str, function: str) -> Dict[str, Any]:
    if version not in templates:
        raise ConfigError("未知模板版本: " + version + "（可选: " + ", ".join(sorted(templates)) + "）")
    spec = templates[version].get("functions", {}).get(function)
    if not isinstance(spec, dict):
        raise ConfigError("模板版本 " + version + " 未定义功能 " + function)
    for key in ("system", "instructions", "output_schema"):
        if key not in spec:
            raise ConfigError("模板 " + version + "/" + function + " 缺少 " + key)
    return spec


def build_messages(spec: Dict[str, Any], sample: Sample) -> List[Dict[str, str]]:
    """system 说明职责与输出契约，user 只给输入上下文（期望要点是评分依据，不进 Prompt）。"""
    schema_lines = []
    for field, field_type in spec["output_schema"].items():
        schema_lines.append("- " + field + ": " + field_type)
    system = spec["system"] + chr(10) + chr(10) + spec["instructions"] + chr(10) + chr(10) + "输出字段（JSON 对象，必须全部给出）：" + chr(10) + chr(10).join(schema_lines)
    user = "输入上下文（JSON）：" + chr(10) + json.dumps(sample.input, ensure_ascii=False, indent=2)
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]
