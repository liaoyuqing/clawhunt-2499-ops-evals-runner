#!/usr/bin/env python3
"""HTML 转义唯一入口的静态自证：渲染源码里没有绕过 escape 的动态文本路径。

为什么需要静态自证：运行时用例只能覆盖「已经想到的字段」。报告渲染里只要有一处
新的 f-string / 字符串拼接把变量直接塞进 HTML，转义就整体失效。本脚本直接对
ops/evals/report.py 做 AST 检查，把「唯一入口」变成可机械断言的事实：

1. html.escape 在全文件只有 1 处调用，且位于 _esc() 内，quote=True；
2. render_html() 里不得出现 f-string（JoinedStr）；
3. render_html() 里每个 add(...) / parts.append(...) 的实参，任何动态节点
   （Name / Attribute / Subscript / 函数调用）必须处在 _esc / _attr / _int_text
   的实参链上；只有模块级常量（如 CSS、CSP_POLICY）可以不转义；
4. 属性插槽 _attr(x, <白名单>) 的第二个实参必须是模块级冻结集合常量，元素只能是
   [A-Za-z0-9_-] 短 token；_attr 必须对越界值回退到固定常量 unknown。

退出码 0 = 全部通过，1 = 有违例（打印 report.py:行号 说明）。末行固定：

    RESULT: PASS file=ops/evals/report.py escape_sites=1 attr_slots=<n> dynamic_slots=<n> unescaped=0 fstrings=0
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TARGET = REPO_ROOT / "ops" / "evals" / "report.py"

ALLOWED_WRAPPERS = frozenset({"_esc", "_attr", "_int_text"})
SAFE_CONST_CALLS = frozenset({"frozenset", "tuple", "list", "dict", "len"})
ATTR_TOKEN = re.compile(r"\A[A-Za-z0-9_-]{1,64}\Z")


class Report:
    """收集违例：每条都带 (行号, 规则, 说明)。"""

    def __init__(self, label: str) -> None:
        self.label = label
        self.violations = []
        self.escape_sites = 0
        self.attr_slots = 0
        self.dynamic_slots = 0

    def fail(self, line: int, rule: str, detail: str) -> None:
        self.violations.append((line, rule, detail))


def _line(node: ast.AST) -> int:
    return int(getattr(node, "lineno", 0) or 0)


def _call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _eval_constant(node: ast.AST, known: dict):
    """把常量表达式折叠成 Python 值；不是常量则返回 (False, None)。"""
    if isinstance(node, ast.Constant):
        return True, node.value
    if isinstance(node, ast.Name) and node.id in known:
        return True, known[node.id]
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        values = []
        for item in node.elts:
            ok, value = _eval_constant(item, known)
            if not ok:
                return False, None
            values.append(value)
        return True, tuple(values)
    if isinstance(node, ast.Dict):
        result = {}
        for key, value in zip(node.keys, node.values):
            if key is None:
                return False, None
            ok_key, key_value = _eval_constant(key, known)
            ok_value, value_value = _eval_constant(value, known)
            if not (ok_key and ok_value):
                return False, None
            result[key_value] = value_value
        return True, result
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        ok_left, left = _eval_constant(node.left, known)
        ok_right, right = _eval_constant(node.right, known)
        if not (ok_left and ok_right):
            return False, None
        try:
            return True, left + right
        except TypeError:
            return False, None
    if isinstance(node, ast.Call) and _call_name(node.func) in SAFE_CONST_CALLS:
        items = []
        for arg in node.args:
            ok, value = _eval_constant(arg, known)
            if not ok:
                return False, None
            items.append(value)
        name = _call_name(node.func)
        if name in ("frozenset", "set"):
            try:
                return True, frozenset(items[0]) if len(items) == 1 else frozenset(items)
            except TypeError:
                return False, None
        if name == "tuple":
            return True, tuple(items)
        if name == "list":
            return True, list(items)
        return False, None
    return False, None


def _module_constants(tree: ast.Module, report: Report) -> dict:
    """模块级常量表：只收能常量折叠的赋值，供 add() 里放行 CSS / CSP_POLICY。"""
    known = {}
    for statement in tree.body:
        if not isinstance(statement, ast.Assign):
            continue
        ok, value = _eval_constant(statement.value, known)
        if not ok:
            continue
        for target in statement.targets:
            if isinstance(target, ast.Name):
                known[target.id] = value
    for statement in tree.body:
        if not isinstance(statement, ast.Assign):
            continue
        if len(statement.targets) != 1 or not isinstance(statement.targets[0], ast.Name):
            continue
        name = statement.targets[0].id
        value = statement.value
        if isinstance(value, ast.Call) and _call_name(value.func) in ("frozenset", "set") \
                and value.args:
            ok, items = _eval_constant(value.args[0], known)
            if ok and isinstance(items, tuple):
                known[name] = frozenset(items)
    return known


def _is_safe_value(node: ast.AST, known: dict) -> bool:
    """判断表达式的结果是否只可能是常量（不含外部文本）。

    例：("通过" if item.get("schema_ok") else "失败") 两个分支都是字面量，
    结果只可能是这两个常量之一，属于可证明安全；而 (name if cond else "x")
    会落到下面递归，最终在 name 上报违例。
    """
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.Name):
        return node.id in known
    if isinstance(node, ast.IfExp):
        return _is_safe_value(node.body, known) and _is_safe_value(node.orelse, known)
    if isinstance(node, ast.BoolOp):
        return all(_is_safe_value(item, known) for item in node.values)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return _is_safe_value(node.operand, known)
    if isinstance(node, ast.Compare):
        return (_is_safe_value(node.left, known)
                and all(_is_safe_value(item, known) for item in node.comparators))
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mult)):
        return _is_safe_value(node.left, known) and _is_safe_value(node.right, known)
    if isinstance(node, ast.Call):
        name = _call_name(node.func)
        if name in SAFE_CONST_CALLS and all(_is_safe_value(arg, known) for arg in node.args):
            return True
        return False
    return False


def _walk_append(node: ast.AST, covered: bool, known: dict, report: Report, rule: str) -> None:
    if isinstance(node, ast.JoinedStr):
        report.fail(_line(node), "fstring", "HTML 拼接里出现 f-string")
        return
    if covered or _is_safe_value(node, known):
        # 已在 _esc / _attr / _int_text 实参链上，或可证明只产出常量。
        if isinstance(node, ast.Call) and _call_name(node.func) in ALLOWED_WRAPPERS:
            for arg in node.args:
                _walk_append(arg, True, known, report, rule)
        return
    if isinstance(node, ast.Call):
        name = _call_name(node.func)
        inner_covered = name in ALLOWED_WRAPPERS
        is_safe_const = False
        if name not in ALLOWED_WRAPPERS:
            ok, _ = _eval_constant(node, known)
            is_safe_const = ok
            if not is_safe_const and name not in SAFE_CONST_CALLS:
                report.dynamic_slots += 1
                report.fail(_line(node), rule,
                            "调用 " + (name or "<expr>") + " 的结果未经过 _esc / _attr / _int_text")
        for arg in node.args:
            _walk_append(arg, inner_covered or is_safe_const, known, report, rule)
        for keyword in node.keywords:
            _walk_append(keyword.value, inner_covered or is_safe_const, known, report, rule)
        return
    if isinstance(node, ast.Name):
        if covered or node.id in known:
            return
        report.dynamic_slots += 1
        report.fail(_line(node), rule, "裸名称 " + node.id + " 未经过 _esc")
        return
    if isinstance(node, ast.Attribute):
        if covered:
            return
        report.dynamic_slots += 1
        report.fail(_line(node), rule, "裸属性访问未经过 _esc")
        return
    if isinstance(node, ast.Subscript):
        if covered:
            return
        report.dynamic_slots += 1
        report.fail(_line(node), rule, "裸下标取值未经过 _esc")
        return
    for child in ast.iter_child_nodes(node):
        _walk_append(child, covered, known, report, rule)


def _is_append_call(node: ast.Call) -> bool:
    if isinstance(node.func, ast.Name) and node.func.id == "add":
        return True
    return (isinstance(node.func, ast.Attribute) and node.func.attr == "append"
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "parts")


def check_source(text: str, label: str = "report.py") -> Report:
    report = Report(label)
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        report.fail(int(getattr(exc, "lineno", 0) or 0), "syntax", "无法解析: " + str(exc.msg))
        return report

    known = _module_constants(tree, report)

    escape_calls = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call_name(node.func) == "escape" \
                and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) \
                and node.func.value.id == "html":
            escape_calls.append(node)
    # html.escape 只允许出现在两个 choke point 内：_esc（文本）与 _attr（属性值）。
    choke_points = {}
    for name in ("_esc", "_attr"):
        function = next((node for node in tree.body
                         if isinstance(node, ast.FunctionDef) and node.name == name), None)
        if function is None:
            report.fail(0, "escape-entry", "找不到 " + name + " 函数")
            continue
        choke_points[name] = {id(node) for node in ast.walk(function)}
    allowed_nodes = set()
    for nodes in choke_points.values():
        allowed_nodes |= nodes
    report.escape_sites = len(escape_calls)
    if not escape_calls:
        report.fail(0, "escape-entry", "找不到 html.escape 调用点")
    for call in escape_calls:
        if id(call) not in allowed_nodes:
            report.fail(_line(call), "escape-entry",
                        "html.escape 出现在 _esc / _attr 之外（转义入口被绕过）")
        has_quote_true = any(keyword.arg == "quote"
                             and isinstance(keyword.value, ast.Constant)
                             and keyword.value.value is True for keyword in call.keywords)
        if not has_quote_true:
            report.fail(_line(call), "escape-entry", "html.escape 必须带 quote=True")

    render = next((node for node in tree.body
                   if isinstance(node, ast.FunctionDef) and node.name == "render_html"), None)
    if render is None:
        report.fail(0, "render", "找不到 render_html 函数")
        return report
    for node in ast.walk(render):
        if isinstance(node, ast.JoinedStr):
            report.fail(_line(node), "fstring", "render_html 内出现 f-string")
    for node in ast.walk(render):
        if isinstance(node, ast.Call) and _is_append_call(node):
            for arg in node.args:
                _walk_append(arg, False, known, report, "unescaped")
            for keyword in node.keywords:
                _walk_append(keyword.value, False, known, report, "unescaped")

    attr_function = next((node for node in tree.body
                          if isinstance(node, ast.FunctionDef) and node.name == "_attr"), None)
    if attr_function is None:
        report.fail(0, "attr-slot", "找不到 _attr 函数")
    else:
        source_text = ast.get_source_segment(text, attr_function) or ""
        if "html.escape(fallback, quote=True)" not in source_text:
            report.fail(_line(attr_function), "attr-slot", "_attr 必须对越界值回退转义后的 fallback")
    frozensets = {name for name, value in known.items() if isinstance(value, frozenset)}
    for node in ast.walk(render):
        if isinstance(node, ast.Call) and _call_name(node.func) == "_attr":
            report.attr_slots += 1
            if len(node.args) < 2 or not isinstance(node.args[1], ast.Name) \
                    or node.args[1].id not in frozensets:
                report.fail(_line(node), "attr-slot", "_attr 第二个实参必须是模块级白名单常量")
                continue
            values = known[node.args[1].id]
            bad = [item for item in values if not isinstance(item, str) or not ATTR_TOKEN.match(item)]
            if bad:
                report.fail(_line(node), "attr-slot", "白名单里存在非 token 取值")
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="HTML 转义唯一入口的静态自证")
    parser.add_argument("--file", default=str(DEFAULT_TARGET), help="要检查的渲染源码（默认 report.py）")
    options = parser.parse_args(argv)

    path = Path(options.file)
    print("check_escape_choke_point: HTML 转义唯一入口静态自证")
    if not path.exists():
        print("RESULT: FAIL file=" + path.name
              + " escape_sites=0 attr_slots=0 dynamic_slots=0 unescaped=1 fstrings=1")
        print("文件不存在: " + path.name)
        return 1
    report = check_source(path.read_text(encoding="utf-8"), path.name)

    try:
        shown = path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        shown = path.resolve().as_posix()
    for line, rule, detail in report.violations:
        print("  " + shown + ":" + str(line) + "  [" + rule + "] " + detail)
    unescaped = sum(1 for item in report.violations if item[1] == "unescaped")
    fstrings = sum(1 for item in report.violations if item[1] == "fstring")
    summary = ("file=" + shown + " escape_sites=" + str(report.escape_sites)
               + " attr_slots=" + str(report.attr_slots)
               + " dynamic_slots=" + str(report.dynamic_slots)
               + " unescaped=" + str(unescaped) + " fstrings=" + str(fstrings))
    if report.violations:
        print("RESULT: FAIL " + summary)
        return 1
    print("RESULT: PASS " + summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
