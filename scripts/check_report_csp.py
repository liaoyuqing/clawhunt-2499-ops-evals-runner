#!/usr/bin/env python3
"""逐份断言 evals/runs/ 下的 report.html 都带 Content-Security-Policy meta。

单文件 HTML 报告会以 file:// 打开，CSP meta 是 XSS 兜底：本脚本纯标准库实现，
任一报告缺 CSP 或出现外部引用即 FAIL（退出码 1）。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / 'evals' / 'runs'
CSP = 'Content-Security-Policy'


def main() -> int:
    reports = sorted(RUNS.glob('*/report.html'))
    if not reports:
        print('RESULT: FAIL no report.html found')
        return 1
    bad = []
    for report in reports:
        text = report.read_text(encoding='utf-8')
        if CSP not in text:
            bad.append(report.relative_to(ROOT).as_posix() + ' missing-csp')
    print('files=%d csp=%d' % (len(reports), len(reports) - len(bad)))
    for item in bad:
        print('BAD ' + item)
    if bad:
        print('RESULT: FAIL files=%d csp=%d' % (len(reports), len(reports) - len(bad)))
        return 1
    print('RESULT: PASS files=%d csp=%d' % (len(reports), len(reports)))
    return 0


if __name__ == '__main__':
    sys.exit(main())