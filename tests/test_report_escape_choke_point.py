"""转义唯一入口的静态自证单测：真实 report.py 必须 PASS，改写出的旁路必须 FAIL。"""

from pathlib import Path

from scripts.check_escape_choke_point import check_source

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "ops" / "evals" / "report.py"


def test_real_report_passes():
    text = REPORT.read_text(encoding="utf-8")
    result = check_source(text, "report.py")
    assert result.violations == []
    # _esc 1 处 + _attr 2 处（值与前缀回退），全部位于两个 choke point 内
    assert result.escape_sites == 3
    assert result.attr_slots >= 5
    assert result.dynamic_slots == 0


def _minimal(tmp: str) -> str:
    return '"""x"""\nimport html\n\nCSS = "body{}"\n_ATTRS = frozenset({"a", "b"})\n\n' \
        'def _esc(text):\n    return html.escape(str(text), quote=True)\n\n' \
        'def _attr(value, allowed, fallback="unknown"):\n' \
        '    text = str(value)\n' \
        '    return html.escape(text if text in allowed else fallback, quote=True)\n\n' \
        'def render_html(ctx):\n    parts = []\n    add = parts.append\n' + tmp + \
        '    return "".join(parts)\n'


def test_concatenation_bypass_fails():
    source = _minimal('    add("<div>" + ctx["name"] + "</div>")\n')
    result = check_source(source, "bad.py")
    assert [item[1] for item in result.violations if item[1] == "unescaped"]


def test_fstring_bypass_fails():
    source = _minimal('    add(f"<div>{ctx[\'name\']}</div>")\n')
    result = check_source(source, "bad.py")
    assert any(item[1] == "fstring" for item in result.violations)


def test_escape_outside_choke_point_fails():
    source = _minimal('    add("<div>" + html.escape(ctx["name"]) + "</div>")\n')
    result = check_source(source, "bad.py")
    assert any(item[1] == "escape-entry" for item in result.violations)
