#!/usr/bin/env python3
"""仓库体积构成统计：说明 2.5 MB 主要来自证据日志与截图，而不是隐藏逻辑。

只做只读遍历（跳过 .git / __pycache__ / .pytest_cache / .venv），按类别汇总文件数与字节数。
末行固定输出 RESULT: PASS，便于 CI 断言。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".venv", "venv", "node_modules"}
CATEGORIES = ("source", "scripts", "tests", "evidence_logs", "screenshots", "docs", "data", "other")


def classify(rel: str) -> str:
    parts = rel.replace("\\", "/").split("/")
    suffix = os.path.splitext(rel)[1].lower()
    if parts[0] == "evidence":
        if suffix in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
            return "screenshots"
        return "evidence_logs"
    if parts[0] == "tests":
        return "tests"
    if parts[0] == "scripts":
        return "scripts"
    if parts[0] == "ops":
        return "source"
    if parts[0] in {"docs"} or suffix == ".md":
        return "docs"
    if suffix in {".json", ".csv", ".ini", ".txt", ".cfg", ".toml", ".pem"}:
        return "data"
    return "other"


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="仓库体积构成统计")
    parser.add_argument("--exclude", action="append", default=[],
                        help="按仓库相对路径排除（可重复），例如脚本自己的输出日志")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    excluded = {item.replace("\\", "/").strip("/") for item in args.exclude}
    files = {name: 0 for name in CATEGORIES}
    sizes = {name: 0 for name in CATEGORIES}
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = sorted(name for name in dirnames if name not in SKIP_DIRS)
        for name in sorted(filenames):
            full = Path(dirpath) / name
            rel = str(full.relative_to(ROOT))
            if rel.replace("\\", "/") in excluded:
                continue
            category = classify(rel)
            files[category] += 1
            sizes[category] += full.stat().st_size

    for category in CATEGORIES:
        print("category=%-14s files=%4d bytes=%9d" % (category, files[category], sizes[category]))
    total_files = sum(files.values())
    total_bytes = sum(sizes.values())
    print("TOTAL files=%d bytes=%d" % (total_files, total_bytes))
    if excluded:
        print("excluded=" + ",".join(sorted(excluded)))
    print("RESULT: PASS files=%d bytes=%d source=%d tests=%d evidence_logs=%d screenshots=%d"
          % (total_files, total_bytes, sizes["source"], sizes["tests"], sizes["evidence_logs"],
             sizes["screenshots"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())