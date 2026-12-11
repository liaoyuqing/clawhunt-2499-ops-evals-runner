"""外部输入的唯安全载入层：schema 校验 + 安全模式（大小 / 深度 / 键数 / 重复键 / 危险键）。

为什么要有这一层：评测集、模板注册表、评分 CSV、运行元数据与网关响应都是
「仓库外的文件 / 网络字节」。直接用 json.loads 解析会把三件事交给运气：

1. 重复键（{"a":1,"a":2}）：Python 静默取后者，评审看到的与解析到的可能不是同一份；
2. 原型链 / dunder 键（__class__、__proto__、constructor、prototype）：一旦这些键
   被原样写进报告、日志或下游模板，就不再是数据而是可执行面；
3. 无界输入：超大文件、超深嵌套、超多键，足以把一次批跑拖成内存/递归事故。

本模块把它们收成一条路径，并给出字段级 schema。规则：

- 只读字节数不超过 max_bytes（默认 1,000,000 B），超限直接 InputError；
- object_pairs_hook 检测重复键（任意层级），命中即拒绝；
- 嵌套深度 > max_depth（默认 32）、键总数 > max_keys（默认 5000）即拒绝；
- 键名命中 DANGEROUS_KEYS 或形如 __x__ 的 dunder 键即拒绝，任意层级都查；
- schema 校验：必需键、类型（bool 不算 int）、取值范围、字符串长度、枚举白名单、
  数组元素类型与条数、嵌套对象；未知字段按白名单丢弃，只累计计数，不记录键名；
- 所有错误都带字段路径（如 dataset.json:samples[3].checks），便于定位；
- 错误类型统一 InputError（EvalError 子类，CLI 退出码 2）。

调用方负责把 InputError 翻译成自己的错误类别（DatasetError / ConfigError /
GatewayError），本模块不感知业务语义。
"""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field as dc_field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .errors import InputError

MAX_INPUT_BYTES = 1_000_000
MAX_INPUT_DEPTH = 32
MAX_INPUT_KEYS = 5000
MAX_JSONL_LINES = 20_000
MAX_CSV_ROWS = 20_000

FUNCTIONS: Tuple[str, ...] = ("event_plan", "channel_copy", "meeting_summary")
TEMPLATE_VERSIONS: Tuple[str, ...] = ("v1", "v2")

# 原型链 / 反序列化方向的高危键名：出现即拒绝，不区分大小写。
DANGEROUS_KEYS = frozenset({
    "__class__",
    "__proto__",
    "constructor",
    "prototype",
    "__dict__",
    "__globals__",
    "__bases__",
    "__mro__",
    "__subclasses__",
    "__init__",
    "__reduce__",
    "__builtins__",
    "__getattribute__",
    "__setattr__",
    "__code__",
    "__closure__",
})

_DUNDER = re.compile(r"\A__[A-Za-z0-9_]+__\Z")
_IDENTIFIER = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*\Z")

_MISSING = object()

# 属性值只允许「标识符一样的短 token」，报告侧另有白名单，这里只做形状约束。
_SAFE_TOKEN = re.compile(r"\A[A-Za-z0-9_-]{1,64}\Z")


def _path_join(path: str, name: str) -> str:
    if _IDENTIFIER.match(name):
        return path + "." + name
    return path + "[" + json.dumps(name, ensure_ascii=False) + "]"


def _path_index(path: str, index: int) -> str:
    return path + "[" + str(index) + "]"


def is_dangerous_key(name: Any) -> bool:
    """键名是否命中危险集合（dunder / 原型链）。只回布尔，不回显键名。"""
    if not isinstance(name, str):
        return True
    lowered = name.lower()
    if lowered in DANGEROUS_KEYS:
        return True
    return _DUNDER.match(name) is not None


@dataclass
class GuardStats:
    """一次载入的计数：只记数量与字段路径，不记被丢弃的外部键名。"""

    source: str = ""
    bytes_read: int = 0
    keys_seen: int = 0
    max_depth_seen: int = 0
    dropped_fields: int = 0
    dropped_paths: List[str] = dc_field(default_factory=list)

    def drop(self, path: str) -> None:
        self.dropped_fields += 1
        if len(self.dropped_paths) < 64:
            self.dropped_paths.append(path)


@dataclass(frozen=True)
class Field:
    """一个字段的校验规则。

    types      允许的 Python 类型（float 同时接受 int，bool 必须显式声明）
    required   是否必需（缺省时用 default）
    default    缺省值（必需字段忽略）
    choices    取值白名单
    minimum / maximum  数值上下界（含端点）
    min_items / max_items  数组条数
    item_types 数组元素类型
    item_schema 数组元素的对象 schema
    nested     固定键对象的 schema
    map_values 动态键对象的 value schema
    key_choices 动态键对象的键白名单
    min_length 字符串最短长度
    max_length 字符串最长长度
    """

    types: Tuple[type, ...] = (str,)
    required: bool = True
    default: Any = _MISSING
    choices: Optional[Tuple[Any, ...]] = None
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    min_items: Optional[int] = None
    max_items: Optional[int] = None
    item_types: Optional[Tuple[type, ...]] = None
    item_schema: Optional["Schema"] = None
    nested: Optional["Schema"] = None
    map_values: Optional["Schema"] = None
    key_choices: Optional[Tuple[str, ...]] = None
    min_length: Optional[int] = None
    max_length: Optional[int] = None


@dataclass(frozen=True)
class Schema:
    """对象 schema：字段名 -> Field；allow_extra 时保留未声明字段（仍受安全扫描约束）。"""

    fields: Mapping[str, Field]
    allow_extra: bool = False
    label: str = "object"


def _type_ok(value: Any, types: Sequence[type]) -> bool:
    if isinstance(value, bool):
        return bool in types
    for expected in types:
        if expected is float and isinstance(value, (int, float)):
            return True
        if expected is int and isinstance(value, int) and not isinstance(value, bool):
            return True
        if expected not in (float, int) and isinstance(value, expected):
            return True
    return False


def _type_name(types: Sequence[type]) -> str:
    return "|".join(item.__name__ for item in types)


def _scan_keys(name: str) -> None:
    if is_dangerous_key(name):
        raise InputError("输入含禁止的键名（dunder/原型链），位置 " + name)


def _scan(value: Any, path: str, depth: int, stats: GuardStats,
          max_depth: int, max_keys: int) -> None:
    """结构扫描：深度、键数、危险键。在 schema 校验之前做，覆盖面最广。"""
    if depth > max_depth:
        raise InputError("嵌套层级超过上限 " + str(max_depth) + "，位置 " + path)
    if depth > stats.max_depth_seen:
        stats.max_depth_seen = depth
    if isinstance(value, dict):
        stats.keys_seen += len(value)
        if stats.keys_seen > max_keys:
            raise InputError("键总数超过上限 " + str(max_keys) + "，位置 " + path)
        for key, item in value.items():
            if is_dangerous_key(key):
                # 注意：这里只回显父路径，不回显键名本身。
                raise InputError("输入含禁止的键名（dunder/原型链），位置 " + path)
            _scan(item, _path_join(path, str(key)) if isinstance(key, str) else path, depth + 1,
                  stats, max_depth, max_keys)
    elif isinstance(value, list):
        if len(value) > max_keys:
            raise InputError("数组元素超过上限 " + str(max_keys) + "，位置 " + path)
        if depth + 1 > stats.max_depth_seen:
            stats.max_depth_seen = max(stats.max_depth_seen, depth + 1)
        for index, item in enumerate(value):
            _scan(item, _path_index(path, index), depth + 1, stats, max_depth, max_keys)
    elif isinstance(value, str):
        if "\x00" in value:
            raise InputError("字符串含 NUL 字节，位置 " + path)


def _validate_field(value: Any, spec_field: Field, path: str, stats: GuardStats) -> Any:
    if not _type_ok(value, spec_field.types):
        raise InputError("字段类型不合法（期望 " + _type_name(spec_field.types) + "），位置 " + path)
    if spec_field.choices is not None and value not in spec_field.choices:
        raise InputError("字段取值不在白名单 " + str(list(spec_field.choices)) + "，位置 " + path)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if spec_field.minimum is not None and float(value) < float(spec_field.minimum):
            raise InputError("数值低于下限 " + str(spec_field.minimum) + "，位置 " + path)
        if spec_field.maximum is not None and float(value) > float(spec_field.maximum):
            raise InputError("数值高于上限 " + str(spec_field.maximum) + "，位置 " + path)
    if isinstance(value, str):
        if spec_field.min_length is not None and len(value) < spec_field.min_length:
            raise InputError("字符串短于下限 " + str(spec_field.min_length) + "，位置 " + path)
        if spec_field.max_length is not None and len(value) > spec_field.max_length:
            raise InputError("字符串超过上限 " + str(spec_field.max_length) + "，位置 " + path)
    if isinstance(value, list):
        if spec_field.min_items is not None and len(value) < spec_field.min_items:
            raise InputError("数组元素少于下限 " + str(spec_field.min_items) + "，位置 " + path)
        if spec_field.max_items is not None and len(value) > spec_field.max_items:
            raise InputError("数组元素超过上限 " + str(spec_field.max_items) + "，位置 " + path)
        for index, item in enumerate(value):
            item_path = _path_index(path, index)
            if spec_field.item_types is not None and not _type_ok(item, spec_field.item_types):
                raise InputError("数组元素类型不合法（期望 " + _type_name(spec_field.item_types)
                                 + "），位置 " + item_path)
            if spec_field.item_schema is not None:
                value[index] = _validate_object(item, spec_field.item_schema, item_path, stats)
    if isinstance(value, dict):
        if spec_field.nested is not None:
            return _validate_object(value, spec_field.nested, path, stats)
        if spec_field.map_values is not None:
            cleaned: Dict[str, Any] = {}
            for key, item in value.items():
                if not isinstance(key, str):
                    raise InputError("对象键必须是字符串，位置 " + path)
                if spec_field.key_choices is not None and key not in spec_field.key_choices:
                    stats.drop(path + ".<unknown>")
                    continue
                cleaned[key] = _validate_object(item, spec_field.map_values, _path_join(path, key), stats)
            return cleaned
    return value


def _validate_object(data: Any, schema: Schema, path: str, stats: GuardStats) -> Dict[str, Any]:
    if not isinstance(data, dict):
        raise InputError("必须是对象（期望 " + schema.label + "），位置 " + path)
    result: Dict[str, Any] = {}
    for name, spec_field in schema.fields.items():
        field_path = _path_join(path, name)
        if name in data:
            result[name] = _validate_field(data[name], spec_field, field_path, stats)
        elif spec_field.required:
            raise InputError("缺少必需字段 " + field_path)
        elif spec_field.default is not _MISSING:
            result[name] = list(spec_field.default) if isinstance(spec_field.default, tuple) \
                else spec_field.default
    for name in data:
        if name in schema.fields:
            continue
        if schema.allow_extra:
            result[name] = data[name]
        else:
            # 只计数，不记录键名（外部键名不进日志/报告）。
            stats.drop(path + ".<extra>")
    return result


def _pairs_hook(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    seen = set()
    for key, _ in pairs:
        if key in seen:
            # 不回显键名：重复键本身就是攻击面的一部分。
            raise InputError("JSON 存在重复键（对象内第 " + str(len(seen) + 1) + " 个键重复）")
        seen.add(key)
    return dict(pairs)


def _read_bytes(path: Path, max_bytes: int) -> bytes:
    source = Path(path)
    try:
        size = source.stat().st_size
    except FileNotFoundError:
        raise InputError("文件不存在: " + source.name)
    except OSError as exc:
        raise InputError("无法读取文件 " + source.name + ": " + str(exc))
    if size > max_bytes:
        raise InputError("文件超过大小上限 " + str(max_bytes) + " B（实际 " + str(size) + " B）: "
                         + source.name)
    try:
        raw = source.read_bytes()
    except OSError as exc:
        raise InputError("无法读取文件 " + source.name + ": " + str(exc))
    if len(raw) > max_bytes:
        raise InputError("文件超过大小上限 " + str(max_bytes) + " B（实际 " + str(len(raw))
                         + " B）: " + source.name)
    return raw


def safe_json_loads(text: str, *, schema: Optional[Schema] = None,
                    source: str = "<memory>", max_bytes: int = MAX_INPUT_BYTES,
                    max_depth: int = MAX_INPUT_DEPTH, max_keys: int = MAX_INPUT_KEYS,
                    stats: Optional[GuardStats] = None) -> Dict[str, Any]:
    """解析一段 JSON 文本并做安全扫描 + schema 校验。"""
    encoded = text.encode("utf-8")
    if len(encoded) > max_bytes:
        raise InputError("JSON 超过大小上限 " + str(max_bytes) + " B（实际 " + str(len(encoded))
                         + " B）: " + source)
    guard = stats if stats is not None else GuardStats()
    guard.source = source
    guard.bytes_read += len(encoded)
    try:
        data = json.loads(text, object_pairs_hook=_pairs_hook)
    except InputError as exc:
        # 重复键发生在解析阶段，钩子拿不到字段路径，这里补上来源文件便于定位。
        raise InputError(str(exc) + "，来源 " + source)
    except json.JSONDecodeError as exc:
        raise InputError("不是合法 JSON（第 " + str(exc.lineno) + " 行第 " + str(exc.colno)
                         + " 列）: " + source)
    _scan(data, source, 0, guard, max_depth, max_keys)
    if schema is None:
        if not isinstance(data, dict):
            raise InputError("顶层必须是 JSON 对象: " + source)
        return data
    return _validate_object(data, schema, source, guard)


def safe_json_load(path: Path, *, schema: Optional[Schema] = None,
                   max_bytes: int = MAX_INPUT_BYTES, max_depth: int = MAX_INPUT_DEPTH,
                   max_keys: int = MAX_INPUT_KEYS,
                   stats: Optional[GuardStats] = None) -> Dict[str, Any]:
    """唯一的 JSON 文件入口：大小上限 -> 解析（拒重复键）-> 深度/键数/危险键 -> schema。"""
    source = Path(path)
    raw = _read_bytes(source, max_bytes)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise InputError("不是 UTF-8 文本: " + source.name)
    guard = stats if stats is not None else GuardStats()
    guard.source = source.name
    return safe_json_loads(text, schema=schema, source=source.name, max_bytes=max_bytes,
                           max_depth=max_depth, max_keys=max_keys, stats=guard)


def safe_jsonl_load(path: Path, *, schema: Optional[Schema] = None,
                    max_bytes: int = MAX_INPUT_BYTES, max_lines: int = MAX_JSONL_LINES,
                    max_depth: int = MAX_INPUT_DEPTH, max_keys: int = MAX_INPUT_KEYS,
                    stats: Optional[GuardStats] = None) -> List[Dict[str, Any]]:
    """逐行 JSONL 入口：整体字节上限 + 行数上限 + 每行同一套安全校验。"""
    source = Path(path)
    raw = _read_bytes(source, max_bytes)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise InputError("不是 UTF-8 文本: " + source.name)
    guard = stats if stats is not None else GuardStats()
    guard.source = source.name
    guard.bytes_read = len(raw)
    records: List[Dict[str, Any]] = []
    lines = text.splitlines()
    if len(lines) > max_lines:
        raise InputError("JSONL 行数超过上限 " + str(max_lines) + "，位置 " + source.name)
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        record = safe_json_loads(line, schema=schema, source=source.name + ":" + str(number),
                                 max_bytes=max_bytes, max_depth=max_depth,
                                 max_keys=max_keys, stats=guard)
        records.append(record)
    return records


def safe_csv_rows(path: Path, *, required: Sequence[str], optional: Sequence[str] = (),
                  max_bytes: int = MAX_INPUT_BYTES, max_rows: int = MAX_CSV_ROWS,
                  numeric: Optional[Mapping[str, Tuple[Optional[float], Optional[float]]]] = None,
                  choices: Optional[Mapping[str, Sequence[str]]] = None,
                  bool_fields: Sequence[str] = (),
                  stats: Optional[GuardStats] = None,
                  dropped_out: Optional[List[str]] = None) -> Tuple[List[Dict[str, str]], List[str]]:
    """CSV 入口：字节/行数上限、表头校验、未知列丢弃、数值区间与枚举白名单。

    返回 (rows, kept_fieldnames)。rows 只含 required + optional 里出现过的列；
    未知列不进入结果，只累计 stats.dropped_fields；给了 dropped_out 时把未知列名追加进去，
    调用方（评分 CSV）据此把「忽略并记录」落到 run.json。
    """
    source = Path(path)
    raw = _read_bytes(source, max_bytes)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise InputError("不是 UTF-8 文本: " + source.name)
    if "\x00" in text:
        raise InputError("CSV 含 NUL 字节: " + source.name)
    guard = stats if stats is not None else GuardStats()
    guard.source = source.name
    guard.bytes_read = len(raw)
    if len(text.splitlines()) > max_rows + 1:
        raise InputError("CSV 行数超过上限 " + str(max_rows) + "，位置 " + source.name)

    reader = csv.DictReader(io.StringIO(text, newline=""))
    header = list(reader.fieldnames or [])
    if len(header) != len(set(header)):
        raise InputError("CSV 表头存在重复列: " + source.name)
    for name in header:
        if is_dangerous_key(name):
            raise InputError("CSV 表头含禁止的列名（dunder/原型链）: " + source.name)
    missing = [name for name in required if name not in header]
    if missing:
        raise InputError("CSV 缺少列 " + ", ".join(missing) + ": " + source.name)
    kept = [name for name in header if name in required or name in optional]
    dropped = [name for name in header if name not in kept]
    for name in dropped:
        guard.drop(source.name + ".<column>")
    if dropped_out is not None:
        dropped_out.extend(dropped)

    rows: List[Dict[str, str]] = []
    for number, raw_row in enumerate(reader, start=2):
        if None in raw_row:
            raise InputError("CSV 第 " + str(number) + " 行列数多于表头: " + source.name)
        row: Dict[str, str] = {}
        for name in kept:
            value = raw_row.get(name)
            if value is None:
                raise InputError("CSV 第 " + str(number) + " 行列数少于表头: " + source.name)
            row[name] = value
        _validate_csv_row(row, number, source, numeric or {}, choices or {}, bool_fields)
        rows.append(row)
        if len(rows) > max_rows:
            raise InputError("CSV 行数超过上限 " + str(max_rows) + "，位置 " + source.name)
    return rows, kept


def _validate_csv_row(row: Dict[str, str], number: int, source: Path,
                      numeric: Mapping[str, Tuple[Optional[float], Optional[float]]],
                      choices: Mapping[str, Sequence[str]],
                      bool_fields: Sequence[str]) -> None:
    for name, bounds in numeric.items():
        if name not in row:
            continue
        try:
            value = float((row.get(name) or "").strip())
        except ValueError:
            raise InputError("CSV 第 " + str(number) + " 行 " + name + " 不是数字: " + source.name)
        low, high = bounds
        if low is not None and value < low:
            raise InputError("CSV 第 " + str(number) + " 行 " + name + " 低于下限 "
                             + str(low) + ": " + source.name)
        if high is not None and value > high:
            raise InputError("CSV 第 " + str(number) + " 行 " + name + " 高于上限 "
                             + str(high) + ": " + source.name)
    for name, allowed in choices.items():
        if name not in row:
            continue
        value = (row.get(name) or "").strip()
        if value not in allowed:
            raise InputError("CSV 第 " + str(number) + " 行 " + name + " 取值不在白名单 "
                             + str(list(allowed)) + ": " + source.name)
    for name in bool_fields:
        if name not in row:
            continue
        value = (row.get(name) or "").strip().lower()
        if value and value not in CSV_TRUE and value not in CSV_FALSE:
            raise InputError("CSV 第 " + str(number) + " 行 " + name + " 不是布尔取值: "
                             + source.name)


CSV_TRUE = frozenset({"1", "true", "yes", "y", "是", "否决"})
CSV_FALSE = frozenset({"0", "false", "no", "n", "否", ""})


# ---------------------------------------------------------------------------
# 仓库内四类外部输入的 schema（字段级白名单）
# ---------------------------------------------------------------------------

CHECKS_SCHEMA = Schema(label="checks", fields={
    "required_keys": Field(types=(list,), required=False, default=(), item_types=(str,),
                           max_items=200),
    "keywords": Field(types=(list,), required=False, default=(), item_types=(str,), max_items=200),
    "forbidden": Field(types=(list,), required=False, default=(), item_types=(str,), max_items=200),
    "min_body_chars": Field(types=(int,), required=False, default=None, minimum=1, maximum=100_000),
})

SAMPLE_SCHEMA = Schema(label="sample", fields={
    "id": Field(types=(str,), min_length=1, max_length=128),
    "input": Field(types=(dict,)),
    "expected_points": Field(types=(list,), required=False, default=(), item_types=(str,),
                             max_items=200),
    "checks": Field(types=(dict,), required=False, default=None, nested=CHECKS_SCHEMA),
})

DATASET_SCHEMA = Schema(label="dataset", fields={
    "function": Field(types=(str,), choices=FUNCTIONS),
    "dataset_version": Field(types=(str,), required=False, default="1.0", max_length=32),
    "dimensions": Field(types=(list,), item_types=(str,), min_items=1, max_items=32,
                        item_schema=None),
    "samples": Field(types=(list,), item_types=(dict,), item_schema=SAMPLE_SCHEMA,
                     min_items=1, max_items=10_000),
})

OUTPUT_SCHEMA_FIELD = Field(types=(dict,), map_values=None)  # 输出字段名 -> 类型名

FUNCTION_SPEC_SCHEMA = Schema(label="template", fields={
    "system": Field(types=(str,), min_length=1, max_length=20_000),
    "instructions": Field(types=(str,), min_length=1, max_length=20_000),
    "output_schema": Field(types=(dict,), map_values=None, key_choices=None),
    "temperature": Field(types=(float, int), required=False, default=0.0,
                         minimum=0.0, maximum=2.0),
})

VERSION_SCHEMA = Schema(label="template-version", fields={
    "functions": Field(types=(dict,), map_values=FUNCTION_SPEC_SCHEMA, key_choices=FUNCTIONS),
})

TEMPLATES_SCHEMA = Schema(label="templates", fields={
    "versions": Field(types=(dict,), map_values=VERSION_SCHEMA, key_choices=TEMPLATE_VERSIONS),
})

GATE_CHECK_SCHEMA = Schema(label="gate-check", allow_extra=True, fields={
    "rule": Field(types=(str,), choices=("dimension_drop", "veto", "schema_pass_rate")),
    "status": Field(types=(str,), choices=("pass", "fail", "skip")),
    "dimension": Field(types=(str,), required=False, default="", max_length=128),
    "drop": Field(types=(float, int), required=False, default=None),
    "limit": Field(types=(float, int), required=False, default=None),
    "count": Field(types=(int,), required=False, default=None),
    "rate": Field(types=(float, int), required=False, default=None),
    "floor": Field(types=(float, int), required=False, default=None),
})

GATE_SCHEMA = Schema(label="gate", fields={
    "status": Field(types=(str,), choices=("PASS", "FAIL")),
    "passed": Field(types=(bool,)),
    "reasons": Field(types=(list,), item_types=(str,), max_items=100),
    "checks": Field(types=(list,), item_types=(dict,), item_schema=GATE_CHECK_SCHEMA,
                    max_items=100),
    "thresholds": Field(types=(dict,), required=False, default=None),
})

RUN_META_SCHEMA = Schema(label="run-meta", fields={
    "schema_version": Field(types=(str,), max_length=16),
    "run_id": Field(types=(str,), min_length=1, max_length=200),
    "function": Field(types=(str,), choices=FUNCTIONS),
    "template_version": Field(types=(str,), choices=TEMPLATE_VERSIONS),
    "baseline": Field(types=(str,), choices=TEMPLATE_VERSIONS),
    "run_type": Field(types=(str,), choices=("self-check", "comparison")),
    "gateway_mode": Field(types=(str,), choices=("stub", "http", "jitter")),
    "gateway": Field(types=(str,), required=False, default="", max_length=16),
    "feature_code": Field(types=(str,), max_length=64),
    "model": Field(types=(str,), max_length=200),
    "seed": Field(types=(int,), minimum=-2_147_483_648, maximum=2_147_483_647),
    "sample_count": Field(types=(int,), minimum=0, maximum=100_000),
    "request_count": Field(types=(int,), minimum=0, maximum=1_000_000),
    "dataset_path": Field(types=(str,), max_length=512),
    "dataset_sha256": Field(types=(str,), min_length=64, max_length=64),
    "dataset_version": Field(types=(str,), max_length=32),
    "ratings": Field(types=(dict,), required=False, default=None),
    "commit": Field(types=(str,), max_length=64),
    "python": Field(types=(str,), max_length=32),
    "started_at": Field(types=(str,), max_length=64),
    "finished_at": Field(types=(str,), max_length=64),
    "duration_ms": Field(types=(float, int), minimum=0),
    "exit_code": Field(types=(int,), choices=(0, 1, 2)),
    "gate": Field(types=(dict,), nested=GATE_SCHEMA),
    "offline_only": Field(types=(bool,)),
    "writeback": Field(types=(bool,)),
    "reproduce": Field(types=(str,), max_length=2_000),
    "warnings": Field(types=(list,), required=False, default=(), item_types=(str,), max_items=200),
})

GATEWAY_RESPONSE_SCHEMA = Schema(label="gateway-response", allow_extra=True, fields={
    "output": Field(types=(dict, str)),
    "usage": Field(types=(dict,), required=False, default=None),
    "request_id": Field(types=(str,), required=False, default="", max_length=200),
    "id": Field(types=(str,), required=False, default="", max_length=200),
    "model": Field(types=(str,), required=False, default="", max_length=200),
})

GATEWAY_LOG_LINE_SCHEMA = Schema(label="gateway-log-line", allow_extra=True, fields={
    "seq": Field(types=(int,), minimum=1, maximum=1_000_000),
    "feature_code": Field(types=(str,), max_length=64),
    "function": Field(types=(str,), choices=FUNCTIONS),
    "template_version": Field(types=(str,), choices=TEMPLATE_VERSIONS),
    "sample_id": Field(types=(str,), max_length=128),
    "request": Field(types=(dict,)),
    "response": Field(types=(dict,)),
})


def load_run_meta(path: Path, stats: Optional[GuardStats] = None) -> Dict[str, Any]:
    """读 run.json（运行元数据）：schema 校验 + 安全模式，消费方统一走这里。"""
    return safe_json_load(path, schema=RUN_META_SCHEMA, stats=stats)


def load_dataset_json(path: Path, stats: Optional[GuardStats] = None) -> Dict[str, Any]:
    return safe_json_load(path, schema=DATASET_SCHEMA, stats=stats)


def load_templates_json(path: Path, stats: Optional[GuardStats] = None) -> Dict[str, Any]:
    return safe_json_load(path, schema=TEMPLATES_SCHEMA, stats=stats)


def safe_token(value: Any, allowed: Iterable[str], fallback: str = "unknown") -> str:
    """属性/类名一类插槽的取值约束：只接受白名单里的短 token，越界回退常量。"""
    text = "" if value is None else str(value)
    if text in set(allowed) and _SAFE_TOKEN.match(text) is not None:
        return text
    return fallback
