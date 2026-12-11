"""报告渲染：Markdown 与单文件 HTML（内联 CSS、无外链、无脚本）。

两种格式共用同一份上下文：版本指标、闸门结论、差异最大 5 个样例的并排内容、
评分人分歧与逐例明细，保证报告与 results.jsonl 同源。
"""

from __future__ import annotations

import html
import json
import re
from typing import Any, Dict, List, Optional

CSS = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
body { margin: 0; padding: 32px 24px 56px; background: #f5f6f8; color: #1f2933;
  font-family: "PingFang SC", "Microsoft YaHei", "Segoe UI", sans-serif; line-height: 1.6; }
main { max-width: 1180px; margin: 0 auto; }
h1, h2, h3, h4 { color: #102a43; margin: 0 0 8px; }
h1 { font-size: 26px; }
h2 { font-size: 19px; margin-top: 36px; padding-left: 10px; border-left: 4px solid #2f6feb; }
h3 { font-size: 16px; }
p { margin: 6px 0; }
.hero { max-width: 1180px; margin: 0 auto 20px; padding: 22px 26px; border-radius: 12px;
  background: #ffffff; box-shadow: 0 2px 10px rgba(15, 42, 68, 0.08); border-top: 6px solid #2f6feb; }
.hero.pass { border-top-color: #1f9d55; }
.hero.fail { border-top-color: #d64545; }
.verdict { font-size: 22px; font-weight: 700; }
.verdict.pass { color: #1f9d55; }
.verdict.fail { color: #d64545; }
.meta-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 10px 24px; margin-top: 12px; }
.meta-item { font-size: 13px; color: #52606d; }
.meta-item b { display: block; color: #102a43; font-size: 14px; font-weight: 600; }
table { width: 100%; border-collapse: collapse; background: #ffffff; border-radius: 10px; overflow: hidden;
  box-shadow: 0 1px 6px rgba(15, 42, 68, 0.06); font-size: 14px; }
th, td { padding: 9px 12px; text-align: left; border-bottom: 1px solid #e6e9ee; vertical-align: top; }
th { background: #eef2f7; color: #334e68; font-weight: 600; white-space: nowrap; }
tr:last-child td { border-bottom: none; }
td.num { font-variant-numeric: tabular-nums; }
.up { color: #1f9d55; font-weight: 600; }
.down { color: #d64545; font-weight: 600; }
.flat { color: #7b8794; }
.tag { display: inline-block; padding: 1px 8px; border-radius: 10px; font-size: 12px; background: #eef2f7; color: #334e68; }
.diff-card { background: #ffffff; border-radius: 12px; padding: 18px 20px; margin: 16px 0;
  box-shadow: 0 2px 10px rgba(15, 42, 68, 0.08); }
.diff-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; margin-top: 10px; }
.col h4 { font-size: 13px; color: #52606d; margin-bottom: 4px; }
.col pre { max-height: 560px; }
.col.baseline pre { border-left: 3px solid #97a5b3; }
.col.target pre { border-left: 3px solid #2f6feb; }
pre { margin: 0; padding: 10px 12px; background: #f8fafc; border: 1px solid #e6e9ee; border-radius: 8px;
  font-family: "Cascadia Mono", Consolas, "Courier New", monospace; font-size: 12px; line-height: 1.45;
  white-space: pre-wrap; word-break: break-word; max-height: 320px; overflow: auto; }
.input-summary { background: #fffbea; border: 1px solid #f6e3a1; border-radius: 8px; padding: 8px 12px;
  font-size: 13px; color: #5c4813; margin-top: 4px; }
ul.points { margin: 6px 0 0 18px; padding: 0; font-size: 13px; }
.pill { display: inline-block; margin: 2px 6px 2px 0; padding: 1px 8px; border-radius: 10px;
  font-size: 12px; background: #e8f0fe; color: #1a4f9c; }
.note { background: #ffffff; border-left: 4px solid #97a5b3; padding: 10px 14px; border-radius: 0 8px 8px 0;
  font-size: 13px; color: #52606d; margin: 12px 0; }
footer { max-width: 1180px; margin: 28px auto 0; font-size: 12px; color: #7b8794; }
@media print { body { background: #ffffff; } table, .diff-card, .hero { box-shadow: none; } }
"""

# 单文件 HTML 的最小 CSP：默认全禁，只放行页内样式与 data: 图片。
# 报告不含脚本、外链与表单，所以 script-src / connect-src / frame-src 全部 'none'；
# 即使将来某个字段漏走转义，浏览器也不会执行注入的脚本或外链资源（纵深防御）。
CSP_POLICY = ("default-src 'none'; script-src 'none'; style-src 'unsafe-inline'; "
              "img-src data:; font-src data:; connect-src 'none'; frame-src 'none'; "
              "object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")

HIGHER_BETTER = ("schema_pass_rate",)
LOWER_BETTER = ("checker_error_rate", "reference_issue_count", "latency_avg_ms", "latency_p95_ms", "tokens_avg", "veto_count")


def _fmt(value: Any, digits: int = 2, suffix: str = "") -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        return format(float(value), "." + str(digits) + "f") + suffix
    return str(value)


def _fmt_rate(value: Optional[float]) -> str:
    if value is None:
        return "—"
    return format(float(value) * 100.0, ".2f") + "%"


def _delta_text(delta: Optional[float]) -> str:
    if delta is None:
        return "—"
    if abs(delta) < 1e-9:
        return "0.00"
    return ("+" if delta > 0 else "") + format(delta, ".2f")


def _direction(delta: Optional[float], higher_better: bool) -> str:
    if delta is None or abs(delta) < 1e-9:
        return "flat"
    improved = (delta > 0) == higher_better
    return "up" if improved else "down"


def _arrow(delta: Optional[float], higher_better: bool) -> str:
    kind = _direction(delta, higher_better)
    if kind == "flat":
        return "→ 持平"
    return "↑ 提升" if kind == "up" else "↓ 下降"


_MD_SPECIALS = frozenset("\\`*_[]|!#()~")
_MD_SCHEME = re.compile(r"(?i)\b(javascript|vbscript|data|file|https?):")


def _md_text(value: Any) -> str:
    """唯一的 Markdown 文本净化入口：所有进入 report.md 的动态文本都必须经过它。

    威胁模型：样例 id、输入摘要、差异点、输出正文、评分人显示名、run 元数据
    都可能来自外部数据集或模型输出，若原样拼进 Markdown，攻击者可以用
    `<script>`、`![x](url)`、`[x](javascript:...)` 构造裸 HTML/图片/链接，
    或在 `~~~` 围栏里塞更长的波浪线提前闭合代码块。这里采取「主动中和」而不是
    过滤：Markdown/HTML 的构造字符统一加反斜杠，换行压成空格，URL scheme 的
    冒号也加反斜杠（javascript: / http:// 都不再是连续字面量）。合法中文、emoji、
    普通标点原样保留；不做白名单，避免新增字段漏网。
    """
    if value is None:
        return ""
    text = str(value).replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    text = re.sub(r"\s+", " ", text).strip()
    text = text.replace("<", "&lt;").replace(">", "&gt;")
    escaped = []
    for char in text:
        if char in _MD_SPECIALS:
            escaped.append(chr(92) + char)
        else:
            escaped.append(char)
    text = "".join(escaped)
    text = _MD_SCHEME.sub(lambda match: match.group(1) + chr(92) + ":", text)
    return text.replace("://", ":" + chr(92) + "/" + chr(92) + "/")


def _md_cell(value: Any) -> str:
    """表格单元：先走 _md_text（已转义 | 与换行），不再保留第二条裸拼接路径。"""
    return _md_text(value)


def _fence(text: str) -> str:
    """按内容里最长的连续 ~ 计算围栏长度：至少 3，且比内容最长序列多 1。"""
    longest = 0
    for match in re.finditer(r"~+", text or ""):
        longest = max(longest, len(match.group(0)))
    return "~" * max(3, longest + 1)


def _json_block(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=False)


def _run_type(run: Dict[str, Any]) -> str:
    value = run.get("run_type")
    if value in ("self-check", "comparison"):
        return value
    return "self-check" if run.get("baseline") == run.get("template_version") else "comparison"


def _run_type_text(run: Dict[str, Any]) -> str:
    if _run_type(run) == "self-check":
        return "自检（基线=目标，" + run["baseline"] + "）"
    return "对比（" + run["baseline"] + " → " + run["template_version"] + "）"


def _metric_rows(ctx: Dict[str, Any]) -> List[Dict[str, Any]]:
    baseline = ctx["baseline"]
    target = ctx["target"]
    rows = [
        {"name": "Schema 合格率", "key": "schema_pass_rate", "fmt": "rate", "higher": True},
        {"name": "检查器 error 率", "key": "checker_error_rate", "fmt": "rate", "higher": False},
        {"name": "引用校验问题数", "key": "reference_issue_count", "fmt": "num", "higher": False},
        {"name": "平均延迟 (ms)", "key": "latency_avg_ms", "fmt": "num", "higher": False},
        {"name": "P95 延迟 (ms)", "key": "latency_p95_ms", "fmt": "num", "higher": False},
        {"name": "平均 token", "key": "tokens_avg", "fmt": "num", "higher": False},
        {"name": "一票否决", "key": "veto_count", "fmt": "int", "higher": False},
        {"name": "评分人分歧", "key": "disagreement_count", "fmt": "int", "higher": False},
    ]
    for row in rows:
        left = baseline.get(row["key"])
        right = target.get(row["key"])
        row["baseline"] = left
        row["target"] = right
        row["delta"] = None
        if isinstance(left, (int, float)) and isinstance(right, (int, float)) and not isinstance(left, bool):
            row["delta"] = float(right) - float(left)
        row["direction"] = _direction(row["delta"], row["higher"])
        if row["fmt"] == "rate":
            row["baseline_text"] = _fmt_rate(left)
            row["target_text"] = _fmt_rate(right)
            row["delta_text"] = (_fmt_rate(row["delta"]).replace("%", " pt") if row["delta"] is not None else "—")
        elif row["fmt"] == "int":
            row["baseline_text"] = "—" if left is None else str(int(left))
            row["target_text"] = "—" if right is None else str(int(right))
            row["delta_text"] = "—" if row["delta"] is None else format(row["delta"], "+.0f")
        else:
            row["baseline_text"] = _fmt(left)
            row["target_text"] = _fmt(right)
            row["delta_text"] = _delta_text(row["delta"])
        row["arrow"] = _arrow(row["delta"], row["higher"])
    return rows


def _dimension_rows(ctx: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = []
    target_means = ctx["target"].get("dimension_means") or {}
    baseline_means = ctx["baseline"].get("dimension_means") or {}
    for dimension in ctx["dimensions"]:
        left = baseline_means.get(dimension)
        right = target_means.get(dimension)
        delta = None
        if left is not None and right is not None:
            delta = float(right) - float(left)
        rows.append({
            "dimension": dimension,
            "baseline": left,
            "target": right,
            "delta": delta,
            "baseline_text": _fmt(left),
            "target_text": _fmt(right),
            "delta_text": _delta_text(delta),
            "arrow": _arrow(delta, True),
            "direction": _direction(delta, True),
            "count": ctx["target"].get("dimension_counts", {}).get(dimension, 0),
        })
    return rows


def render_markdown(ctx: Dict[str, Any]) -> str:
    run = ctx["run"]
    gate = ctx["gate"]
    lines: List[str] = []
    lines.append("# 运营辅助评测报告 · " + _md_text(run["function"]))
    lines.append("")
    lines.append("结论：**" + _md_text(gate["status"]) + "** ｜ 运行类型：" + _md_text(_run_type_text(run))
                 + " ｜ 运行 ID：" + _md_text(run["run_id"]) + " ｜ 生成时间：" + _md_text(run["finished_at"]))
    lines.append("")
    lines.append("## 1. 运行元数据")
    lines.append("")
    lines.append("| 项 | 值 |")
    lines.append("| --- | --- |")
    meta_rows = [
        ("评测功能", run["function"]),
        ("运行类型", _run_type_text(run)),
        ("目标模板 / 基线模板", run["template_version"] + " / " + run["baseline"]),
        ("样例数", str(run["sample_count"])),
        ("随机种子", str(run["seed"])),
        ("模型", run["model"]),
        ("网关模式", run["gateway_mode"] + "（归集码 " + run["feature_code"] + "）"),
        ("请求数", str(run["request_count"])),
        ("数据集", run["dataset_path"] + "（sha256 " + run["dataset_sha256"][:12] + "）"),
        ("代码版本", run["commit"]),
        ("运行耗时", _fmt(run["duration_ms"], 3, " ms")),
        ("启动 / 结束 (UTC)", run["started_at"] + " / " + run["finished_at"]),
    ]
    for name, value in meta_rows:
        lines.append("| " + _md_cell(name) + " | " + _md_cell(value) + " |")
    lines.append("")
    lines.append("## 2. 指标总览（基线 vs 目标）")
    lines.append("")
    lines.append("| 指标 | 基线 " + _md_text(run["baseline"]) + " | 目标 " + _md_text(run["template_version"]) + " | 差值 | 方向 |")
    lines.append("| --- | --- | --- | --- | --- |")
    for row in _metric_rows(ctx):
        lines.append("| " + _md_text(row["name"]) + " | " + row["baseline_text"] + " | " + row["target_text"] + " | "
                     + row["delta_text"] + " | " + row["arrow"] + " |")
    lines.append("")
    lines.append("## 3. 维度均分对比")
    lines.append("")
    lines.append("| 维度 | 基线 " + _md_text(run["baseline"]) + " | 目标 " + _md_text(run["template_version"]) + " | 差值 | 方向 | 目标评分样例数 |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for row in _dimension_rows(ctx):
        lines.append("| " + _md_text(row["dimension"]) + " | " + row["baseline_text"] + " | " + row["target_text"] + " | "
                     + row["delta_text"] + " | " + row["arrow"] + " | " + str(row["count"]) + " |")
    lines.append("")
    self_check = _run_type(run) == "self-check"
    if self_check:
        lines.append("## 4. 自检并排样例（前 " + str(len(ctx["diffs"])) + " 个，基线=目标）")
    else:
        lines.append("## 4. 差异最大的 " + str(len(ctx["diffs"])) + " 个样例（并排）")
    lines.append("")
    if not ctx["diffs"]:
        lines.append("本次运行没有可并排展示的样例。")
        lines.append("")
    for index, diff in enumerate(ctx["diffs"], start=1):
        if self_check:
            lines.append("### 样例 " + str(index) + " · " + _md_text(diff["sample_id"])
                         + " · 自检 · 基线=目标 · 差异分 0.00")
        else:
            lines.append("### 样例 " + str(index) + " · " + _md_text(diff["sample_id"]) + " · 差异分 "
                         + _fmt(diff["diff_score"], 2))
        lines.append("")
        lines.append("输入摘要：" + _md_text(diff["input_summary"]))
        lines.append("")
        if self_check:
            lines.append("差异点：")
            lines.append("")
            lines.append("- （同版本，无差异点）")
            lines.append("")
        elif diff["points"]:
            lines.append("差异点：")
            lines.append("")
            for point in diff["points"]:
                lines.append("- " + _md_text(point))
            lines.append("")
        lines.append("**基线 " + _md_text(run["baseline"]) + " 输出**")
        lines.append("")
        baseline_json = _json_block(diff["baseline_output"])
        baseline_fence = _fence(baseline_json)
        lines.append(baseline_fence + "json")
        lines.append(baseline_json)
        lines.append(baseline_fence)
        lines.append("")
        lines.append("**目标 " + _md_text(run["template_version"]) + " 输出**")
        lines.append("")
        target_json = _json_block(diff["target_output"])
        target_fence = _fence(target_json)
        lines.append(target_fence + "json")
        lines.append(target_json)
        lines.append(target_fence)
        lines.append("")
    lines.append("## 5. 评分人分歧（分差 > 1）")
    lines.append("")
    if ctx["disagreements"]:
        lines.append("| 样例 | 维度 | " + _md_cell(ctx["raters"]["a"]) + " | " + _md_cell(ctx["raters"]["b"]) + " | 分差 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for item in ctx["disagreements"]:
            scores = item["scores"]
            lines.append("| " + _md_cell(item["sample_id"]) + " | " + _md_cell(item["dimension"]) + " | "
                         + _fmt(scores.get(ctx["raters"]["a"])) + " | " + _fmt(scores.get(ctx["raters"]["b"]))
                         + " | " + _fmt(item["delta"]) + " |")
    else:
        lines.append("本次运行没有触发分歧阈值（同一 (样例, 维度) 两人分差 > 1）的评分。")
    lines.append("")
    lines.append("## 6. 逐例结果")
    lines.append("")
    lines.append("| 版本 | 样例 | Schema | 检查器 error | 引用问题 | 维度分（均值） | 否决 | 延迟 ms | token |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for item in ctx["results"]:
        scores = item.get("scores") or {}
        rated = [value for value in scores.values() if value is not None]
        score_text = _fmt(sum(rated) / len(rated)) if rated else "—"
        lines.append("| " + _md_cell(item["version"]) + " | " + _md_cell(item["sample_id"]) + " | "
                     + ("通过" if item.get("schema_ok") else "失败") + " | "
                     + str(len(item.get("checker_errors", []))) + " | "
                     + str(len(item.get("reference_issues", []))) + " | " + score_text + " | "
                     + ("否决" if item.get("veto") else "—") + " | "
                     + _fmt(item.get("latency_ms"), 1) + " | "
                     + str(int(item.get("prompt_tokens", 0)) + int(item.get("completion_tokens", 0))) + " |")
    lines.append("")
    lines.append("## 7. 闸门判定")
    lines.append("")
    lines.append("| 规则 | 明细 | 结论 |")
    lines.append("| --- | --- | --- |")
    for check in gate["checks"]:
        if check["rule"] == "dimension_drop":
            detail = "维度 " + _md_text(check["dimension"]) + " 降幅 " + _fmt(check.get("drop"), 3) + "（阈值 0.3）"
        elif check["rule"] == "veto":
            detail = "一票否决 " + str(check.get("count", 0)) + " 例（要求 0）"
        else:
            detail = "Schema 合格率 " + _fmt_rate(check.get("rate")) + "（下限 98%）"
        lines.append("| " + check["rule"] + " | " + detail + " | "
                     + ("通过" if check["status"] == "pass" else ("跳过" if check["status"] == "skip" else "不通过")) + " |")
    lines.append("")
    if gate["reasons"]:
        lines.append("FAIL 原因：")
        lines.append("")
        for reason in gate["reasons"]:
            lines.append("- " + _md_text(reason))
        lines.append("")
    lines.append("退出码：" + str(run["exit_code"]) + "（0=PASS / 1=FAIL / 2=运行错误）")
    lines.append("")
    lines.append("## 8. 网关调用归集与离线口径")
    lines.append("")
    lines.append("- 归集码：" + _md_text(run["feature_code"]) + "（每次请求体顶层字段与 tags 都带该值，平台按此单独计量配额）。")
    lines.append("- 网关模式：" + _md_text(run["gateway_mode"]) + "；请求数 " + str(run["request_count"])
                 + "；请求日志 gateway_requests.jsonl 逐行记录请求体（不含任何凭据）。")
    lines.append("- 本运行器只写 evals/runs/<run_id>/ 下的离线文件，不连接也不写入任何业务库；"
                 "评测结论不能直接回流业务，业务使用须重新生成并进入复核队列。")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("报告由 python -m ops.evals run 生成，数据源：results.jsonl / run.json / gateway_requests.jsonl。")
    lines.append("")
    return chr(10).join(lines)


_ATTR_TOKEN = re.compile(r"\A[A-Za-z0-9_-]{1,64}\Z")
_DIRECTION_CLASSES = frozenset({"up", "down", "flat"})
_VERDICT_CLASSES = frozenset({"pass", "fail"})
_RUN_TYPE_VALUES = frozenset({"self-check", "comparison"})
_ATTR_FALLBACK = "unknown"


def _esc(value: Any) -> str:
    """唯一的 HTML 转义入口：所有进入 HTML 的文本都必须经过它。

    统一调用 html.escape(..., quote=True)，把 & < > " ' 五个字符全部转成实体；
    <pre> 里的 JSON 同样走这里（先 json.dumps 再转义），不因为「在 pre 里」
    就放行裸文本。不做白名单过滤，因此 emoji、中文引号等合法字符原样保留。
    """
    if value is None:
        return ""
    return html.escape(str(value), quote=True)


def _attr(value: Any, allowed: frozenset, fallback: str = _ATTR_FALLBACK) -> str:
    """属性值（class / data-*）只接受白名单常量，越界一律回退固定常量。

    属性值不承载业务文本，所以这里比「转义后拼接」更严格：不认识的取值
    直接丢弃，只输出常量或已转义的白名单值，杜绝 onmouseover= 一类注入。
    """
    text = "" if value is None else str(value)
    if text in allowed and _ATTR_TOKEN.match(text) is not None:
        return html.escape(text, quote=True)
    return html.escape(fallback, quote=True)


def _int_text(value: Any) -> str:
    """整数型插槽（计数、序号、token 数）统一走这里：只产出纯数字。"""
    try:
        return str(int(value))
    except (TypeError, ValueError):
        return "0"


def _verdict_class(gate: Dict[str, Any]) -> str:
    """闸门状态 -> CSS class 候选；只有 pass / fail 能落在白名单里。"""
    status = gate.get("status")
    return status.lower() if isinstance(status, str) else ""


def render_html(ctx: Dict[str, Any]) -> str:
    run = ctx["run"]
    gate = ctx["gate"]
    parts: List[str] = []
    add = parts.append
    add("<!DOCTYPE html>")
    add('<html lang="zh-CN">')
    add("<head>")
    add('<meta charset="utf-8">')
    add('<meta http-equiv="Content-Security-Policy" content="' + CSP_POLICY + '">')
    add('<meta name="viewport" content="width=device-width, initial-scale=1">')
    add("<title>运营辅助评测报告 · " + _esc(run["function"]) + "</title>")
    add("<style>" + CSS + "</style>")
    add("</head>")
    self_check = _run_type(run) == "self-check"
    add('<body data-run-type="' + _attr(_run_type(run), _RUN_TYPE_VALUES) + '">')
    add('<div class="hero ' + _attr(_verdict_class(gate), _VERDICT_CLASSES) + '">')
    add('<div class="verdict ' + _attr(_verdict_class(gate), _VERDICT_CLASSES) + '">闸门结论：'
        + _esc(gate["status"]) + "</div>")
    add('<div class="meta-grid">')
    meta_items = [
        ("评测功能", run["function"]),
        ("运行类型", _run_type_text(run)),
        ("版本对比", run["baseline"] + " → " + run["template_version"]),
        ("样例数", _int_text(run["sample_count"])),
        ("模型 / 种子", run["model"] + " / " + _int_text(run["seed"])),
        ("网关 / 归集码", run["gateway_mode"] + " / " + run["feature_code"]),
        ("运行 ID", run["run_id"]),
        ("生成时间 (UTC)", run["finished_at"]),
        ("退出码", _int_text(run["exit_code"])),
    ]
    for name, value in meta_items:
        add('<div class="meta-item"><b>' + _esc(value) + "</b>" + _esc(name) + "</div>")
    add("</div>")
    if gate["reasons"]:
        add('<div class="note">FAIL 原因：' + _esc("；".join(gate["reasons"])) + "</div>")
    add("</div>")
    add("<main>")

    add('<section id="metrics"><h2>1. 指标总览</h2><table>')
    add("<thead><tr><th>指标</th><th>基线 " + _esc(run["baseline"]) + "</th><th>目标 "
        + _esc(run["template_version"]) + "</th><th>差值</th><th>方向</th></tr></thead><tbody>")
    for row in _metric_rows(ctx):
        add("<tr><td>" + _esc(row["name"]) + '</td><td class="num">' + _esc(row["baseline_text"])
            + '</td><td class="num">' + _esc(row["target_text"]) + '</td><td class="num">'
            + _esc(row["delta_text"]) + '</td><td class="' + _attr(row["direction"], _DIRECTION_CLASSES) + '">'
            + _esc(row["arrow"]) + "</td></tr>")
    add("</tbody></table></section>")

    add('<section id="dimensions"><h2>2. 维度均分对比</h2><table>')
    add("<thead><tr><th>维度</th><th>基线</th><th>目标</th><th>差值</th><th>方向</th><th>评分样例数</th></tr></thead><tbody>")
    for row in _dimension_rows(ctx):
        add("<tr><td>" + _esc(row["dimension"]) + '</td><td class="num">' + _esc(row["baseline_text"])
            + '</td><td class="num">' + _esc(row["target_text"]) + '</td><td class="num">'
            + _esc(row["delta_text"]) + '</td><td class="' + _attr(row["direction"], _DIRECTION_CLASSES) + '">'
            + _esc(row["arrow"])
            + '</td><td class="num">' + _int_text(row["count"]) + "</td></tr>")
    add("</tbody></table></section>")

    if self_check:
        add('<section id="diffs"><h2>3. 自检并排样例（前 ' + _int_text(len(ctx["diffs"]))
            + " 个，基线=目标）</h2>")
    else:
        add('<section id="diffs"><h2>3. 差异最大的 ' + _int_text(len(ctx["diffs"])) + " 个样例（并排对比）</h2>")
    if not ctx["diffs"]:
        add('<p class="note">本次运行没有可并排展示的样例。</p>')
    for index, diff in enumerate(ctx["diffs"], start=1):
        add('<article class="diff-card" data-diff-card="' + _int_text(index) + '">')
        if self_check:
            add("<h3>样例 " + _int_text(index) + " · " + _esc(diff["sample_id"])
                + ' <span class="tag">自检 · 基线=目标 · 差异分 0.00</span></h3>')
        else:
            add("<h3>样例 " + _int_text(index) + " · " + _esc(diff["sample_id"]) + ' <span class="tag">差异分 '
                + _esc(_fmt(diff["diff_score"], 2)) + "</span></h3>")
        add('<div class="input-summary">输入摘要：' + _esc(diff["input_summary"]) + "</div>")
        if self_check:
            add('<ul class="points"><li>（同版本，无差异点）</li></ul>')
        elif diff["points"]:
            add('<ul class="points">')
            for point in diff["points"]:
                add("<li>" + _esc(point) + "</li>")
            add("</ul>")
        add('<div class="diff-grid">')
        add('<div class="col baseline"><h4>基线 ' + _esc(run["baseline"]) + "</h4><pre>"
            + _esc(_json_block(diff["baseline_output"])) + "</pre></div>")
        add('<div class="col target"><h4>目标 ' + _esc(run["template_version"]) + "</h4><pre>"
            + _esc(_json_block(diff["target_output"])) + "</pre></div>")
        add("</div></article>")
    add("</section>")

    add('<section id="disagreements"><h2>4. 评分人分歧（分差 &gt; 1）</h2>')
    if ctx["disagreements"]:
        add("<table><thead><tr><th>样例</th><th>维度</th><th>" + _esc(ctx["raters"]["a"]) + "</th><th>"
            + _esc(ctx["raters"]["b"]) + "</th><th>分差</th></tr></thead><tbody>")
        for item in ctx["disagreements"]:
            scores = item["scores"]
            add("<tr><td>" + _esc(item["sample_id"]) + "</td><td>" + _esc(item["dimension"]) + '</td><td class="num">'
                + _esc(_fmt(scores.get(ctx["raters"]["a"]))) + '</td><td class="num">'
                + _esc(_fmt(scores.get(ctx["raters"]["b"]))) + '</td><td class="num">'
                + _esc(_fmt(item["delta"])) + "</td></tr>")
        add("</tbody></table>")
    else:
        add('<p class="note">没有触发分歧阈值（同一 (样例, 维度) 两人分差 &gt; 1）的评分。</p>')
    add("</section>")

    add('<section id="samples"><h2>5. 逐例结果</h2><table>')
    add("<thead><tr><th>版本</th><th>样例</th><th>Schema</th><th>检查器 error</th><th>引用问题</th>"
        "<th>维度均分</th><th>否决</th><th>延迟 ms</th><th>token</th></tr></thead><tbody>")
    for item in ctx["results"]:
        scores = item.get("scores") or {}
        rated = [value for value in scores.values() if value is not None]
        score_text = _fmt(sum(rated) / len(rated)) if rated else "—"
        add("<tr><td>" + _esc(item["version"]) + "</td><td>" + _esc(item["sample_id"]) + "</td><td>"
            + ("通过" if item.get("schema_ok") else "失败") + "</td><td>"
            + _int_text(len(item.get("checker_errors", []))) + "</td><td>"
            + _int_text(len(item.get("reference_issues", []))) + '</td><td class="num">' + _esc(score_text)
            + "</td><td>" + ("否决" if item.get("veto") else "—") + '</td><td class="num">'
            + _esc(_fmt(item.get("latency_ms"), 1)) + '</td><td class="num">'
            + _int_text(int(item.get("prompt_tokens", 0)) + int(item.get("completion_tokens", 0)))
            + "</td></tr>")
    add("</tbody></table></section>")

    add('<section id="gate"><h2>6. 闸门判定</h2><table>')
    add("<thead><tr><th>规则</th><th>明细</th><th>结论</th></tr></thead><tbody>")
    for check in gate["checks"]:
        if check["rule"] == "dimension_drop":
            detail = "维度 " + check["dimension"] + " 降幅 " + _fmt(check.get("drop"), 3) + "（阈值 0.3）"
        elif check["rule"] == "veto":
            detail = "一票否决 " + _int_text(check.get("count", 0)) + " 例（要求 0）"
        else:
            detail = "Schema 合格率 " + _fmt_rate(check.get("rate")) + "（下限 98%）"
        verdict = "通过" if check["status"] == "pass" else ("跳过" if check["status"] == "skip" else "不通过")
        add("<tr><td>" + _esc(check["rule"]) + "</td><td>" + _esc(detail) + "</td><td>"
            + _esc(verdict) + "</td></tr>")
    add("</tbody></table></section>")

    add('<section id="gateway"><h2>7. 网关调用归集（feature_code）</h2>')
    add("<p>本运行共发起 " + _int_text(run["request_count"]) + " 次模型调用，全部归入归集码 <b>"
        + _esc(run["feature_code"]) + "</b>；请求体样本（已隐去消息内容与凭据）：</p>")
    add('<pre id="feature-code-sample">' + _esc(_json_block(ctx["request_sample"])) + "</pre>")
    add("</section>")

    add('<section id="offline"><h2>8. 离线口径</h2>')
    add('<p class="note">评测输出只作离线文件（results.jsonl / report.md / report.html / run.json），'
        "运行器不持有任何业务库连接、不回写业务表；业务使用必须重新生成并进入复核队列。</p>")
    add("</section>")
    add("</main>")
    add("<footer>报告由 python -m ops.evals run 生成 ｜ 运行 ID " + _esc(run["run_id"])
        + " ｜ 数据源 results.jsonl / run.json / gateway_requests.jsonl</footer>")
    add("</body>")
    add("</html>")
    return chr(10).join(parts)
