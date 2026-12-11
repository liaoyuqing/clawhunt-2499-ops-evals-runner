#!/usr/bin/env python3
"""核对 evidence/shots 里的验收 PNG：尺寸、字节数、哈希都要和清单一致。

清单 `evidence/shots/MANIFEST.txt` 由 `scripts/render_screenshots.py --write-manifest` 生成，
每行 `<文件名> <宽>x<高> <字节数> sha256=<hex>`。本脚本只用标准库读 PNG 头（IHDR），逐项核对：

- 文件存在且是合法 PNG（签名 + IHDR 可解析）；
- 宽高与清单一致，且宽 >= 1400（并排卡片要看得清）；
- 字节数与清单一致；
- sha256 与清单一致（防止图片被替换或损坏）；
- 清单里的每一项都在仓库里，仓库里没有清单外的多余 PNG。

    python scripts/check_screenshots.py

末行固定为：

    RESULT: PASS pngs=<n> min_width=<最小实际宽度> total_bytes=<合计字节数> manifest=ok
"""

from __future__ import annotations

import argparse
import hashlib
import re
import struct
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SHOTS_DIR = REPO_ROOT / "evidence" / "shots"
MANIFEST = SHOTS_DIR / "MANIFEST.txt"
MIN_WIDTH = 1400
LINE_RE = re.compile(r"^(\S+) (\d+)x(\d+) (\d+) sha256=([0-9a-f]{64})$")


def parse_manifest(path):
    entries = []
    problems = []
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = LINE_RE.match(line)
        if not match:
            problems.append("MANIFEST.txt:" + str(number) + " 格式不认识: " + line)
            continue
        name, width, height, size, digest = match.groups()
        entries.append((name, int(width), int(height), int(size), digest))
    return entries, problems


def png_size(path):
    data = path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("不是 PNG（签名不符）")
    return struct.unpack(">II", data[16:24]), data


def main(argv=None):
    parser = argparse.ArgumentParser(description="核对 evidence/shots 的 PNG 尺寸/字节数/哈希与清单一致")
    parser.add_argument("--manifest", default=str(MANIFEST), help="清单路径（默认 evidence/shots/MANIFEST.txt）")
    parser.add_argument("--min-width", type=int, default=MIN_WIDTH, help="PNG 宽度下限（默认 1400）")
    options = parser.parse_args(argv)

    manifest = Path(options.manifest)
    print("check_screenshots: 验收截图核对（宽度 / 字节数 / sha256 与清单一致）")
    if not manifest.exists():
        print("RESULT: FAIL pngs=0 min_width=0 total_bytes=0 manifest=missing")
        print("缺少清单: " + str(manifest) + "；先跑 python scripts/render_screenshots.py --write-manifest。")
        return 1

    entries, failures = parse_manifest(manifest)
    if not entries:
        failures.append("清单里没有任何 PNG 记录")

    total_bytes = 0
    widths = []
    for name, width, height, size, digest in entries:
        path = manifest.parent / name
        head = "  " + name + "  " + str(width) + "x" + str(height) + "  " + str(size) + " B"
        if not path.exists():
            failures.append(name + "：清单里有、仓库里没有")
            print(head + "  MISSING")
            continue
        try:
            (actual_w, actual_h), data = png_size(path)
        except ValueError as exc:
            failures.append(name + "：" + str(exc))
            print(head + "  BAD-PNG")
            continue
        actual_bytes = len(data)
        actual_digest = hashlib.sha256(data).hexdigest()
        total_bytes += actual_bytes
        widths.append(actual_w)
        problems = []
        if (actual_w, actual_h) != (width, height):
            problems.append("尺寸 " + str(actual_w) + "x" + str(actual_h) + " != 清单 " + str(width) + "x" + str(height))
        if actual_bytes != size:
            problems.append("字节数 " + str(actual_bytes) + " != 清单 " + str(size))
        if actual_digest != digest:
            problems.append("sha256 与清单不一致")
        if actual_w < options.min_width:
            problems.append("宽度 " + str(actual_w) + " < 下限 " + str(options.min_width))
        if problems:
            failures.extend(name + "：" + item for item in problems)
            print(head + "  FAIL")
        else:
            print(head + "  sha256=" + actual_digest[:12] + "  OK")

    listed = {entry[0] for entry in entries}
    for path in sorted(manifest.parent.glob("*.png")):
        if path.name not in listed:
            failures.append(path.name + "：仓库里有、清单里没有")

    min_width = min(widths) if widths else 0
    summary = ("pngs=" + str(len(entries)) + " min_width=" + str(min_width)
               + " total_bytes=" + str(total_bytes)
               + " manifest=" + ("ok" if not failures else "mismatch"))
    if failures:
        for item in failures:
            print("  差异: " + item)
        print("改了渲染参数或换了 chromium 后，重新出图并 --write-manifest 更新清单。")
        # RESULT 行必须留在最后一行，CI 直接 grep 末行
        print("RESULT: FAIL " + summary)
        return 1
    print("RESULT: PASS " + summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
