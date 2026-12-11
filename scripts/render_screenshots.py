#!/usr/bin/env python3
"""把仓库内示例运行的 report.html 渲染成 PNG 证据（验收截图）。

可选依赖：playwright + chromium。**不是运行期依赖**，CI 与 `python -m pytest` 都不需要它：
仓库里已提交渲染好的 PNG，验收直接看 `evidence/shots/` 下的图，重渲染才需要本脚本。

    python -m pip install -r requirements-optional.txt   # playwright
    python -m playwright install chromium                # 浏览器（本机已装可跳过）
    python scripts/render_screenshots.py                 # 覆盖重渲染三张 PNG
    python scripts/render_screenshots.py --write-manifest  # 重渲染后同步尺寸/字节清单

三张图：
1. evidence/shots/ac3-diffs-paired.png   ac3-demo 第 3 节「差异最大的 5 个样例」并排卡片（左基线 / 右目标）
2. evidence/shots/selfcheck-cards.png    selfcheck-demo 第 3 节自检并排卡片（同版，左右逐字节相同）
3. evidence/shots/report-full.png        ac3-demo 整页（版式总览）

宽度口径：卡片区受报告自身 main { max-width: 1180px } 约束，因此用 devicePixelRatio=1.2 放大渲染，
输出宽度 1416px >= 1400（不注入任何额外 CSS，页面内容与浏览器里双击打开完全一致）。
"""

from __future__ import annotations

import argparse
import hashlib
import struct
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SHOTS_DIR = REPO_ROOT / "evidence" / "shots"
MANIFEST = SHOTS_DIR / "MANIFEST.txt"
MIN_WIDTH = 1400

# (输出文件名, 源 HTML, 截图模式, 元素选择器, 视口宽, 视口高, 缩放比)
TARGETS = (
    ("ac3-diffs-paired.png", "evals/runs/ac3-demo/report.html", "element", "#diffs", 1400, 1000, 1.2),
    ("selfcheck-cards.png", "evals/runs/selfcheck-demo/report.html", "element", "#diffs", 1400, 1000, 1.2),
    ("report-full.png", "evals/runs/ac3-demo/report.html", "full", None, 1400, 1000, 1.0),
)


def png_size(path):
    """只读 PNG 头：宽高在 IHDR（第 16..24 字节），不依赖任何图像库。"""
    data = Path(path).read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise SystemExit("不是 PNG: " + str(path))
    width, height = struct.unpack(">II", data[16:24])
    return width, height, len(data)


def manifest_line(name, width, height, size, digest):
    return " ".join((name, str(width) + "x" + str(height), str(size), "sha256=" + digest))


def load_playwright():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise SystemExit("缺少 playwright：先 python -m pip install -r requirements-optional.txt，"
                         "再 python -m playwright install chromium；或直接用仓库内已提交的 PNG。")
    return sync_playwright


def render():
    sync_playwright = load_playwright()
    SHOTS_DIR.mkdir(parents=True, exist_ok=True)
    written = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            for name, source_rel, mode, selector, view_w, view_h, scale in TARGETS:
                source = REPO_ROOT / source_rel
                if not source.exists():
                    raise SystemExit("源报告不存在: " + source_rel)
                html = source.read_text(encoding="utf-8")
                cards = html.count("data-diff-card")
                if mode == "element" and cards != 5:
                    raise SystemExit(source_rel + " 的 data-diff-card 不是 5 处（实际 " + str(cards) + "），拒绝出图")
                page = browser.new_page(viewport={"width": view_w, "height": view_h},
                                        device_scale_factor=scale)
                try:
                    page.goto(source.as_uri(), wait_until="load")
                    page.wait_for_timeout(120)
                    target = SHOTS_DIR / name
                    if mode == "element":
                        box = page.locator(selector).bounding_box()
                        if box is None:
                            raise SystemExit(source_rel + " 找不到元素 " + str(selector))
                        shot_cards = page.locator(selector + " article").count()
                        if shot_cards != 5:
                            raise SystemExit(source_rel + " 第 3 节卡片数不是 5（实际 " + str(shot_cards) + "）")
                        # clip 区域比视口高（5 张卡片约 4000px），必须与 full_page 一起用，
                        # 否则 Chromium 只截视口内那一段，返回 0 高度报错。
                        page.screenshot(path=str(target), clip=box, full_page=True)
                    else:
                        page.screenshot(path=str(target), full_page=True)
                finally:
                    page.close()
                width, height, size = png_size(target)
                if width < MIN_WIDTH:
                    raise SystemExit(name + " 宽度 " + str(width) + " < " + str(MIN_WIDTH) + "，调大缩放比后重渲染")
                digest = hashlib.sha256(target.read_bytes()).hexdigest()
                written.append((name, width, height, size, digest))
                print("rendered " + name + " " + str(width) + "x" + str(height) + " " + str(size) + " bytes")
        finally:
            browser.close()
    return written


def write_manifest(written):
    lines = [
        "# evidence/shots 验收截图清单（scripts/render_screenshots.py --write-manifest 生成）",
        "# 格式: 文件名 宽x高 字节数 sha256",
        "# 宽度下限 " + str(MIN_WIDTH) + "px；PNG 均为 evals/runs/*/report.html 的离线渲染，不含外链。",
    ]
    for name, width, height, size, digest in written:
        lines.append(manifest_line(name, width, height, size, digest))
    # newline="\n"：Windows 下默认会把 \n 翻成 \r\n，仓库禁止 CRLF。
    MANIFEST.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print("manifest -> " + MANIFEST.relative_to(REPO_ROOT).as_posix())


def main(argv=None):
    parser = argparse.ArgumentParser(description="把 evals/runs/*/report.html 渲染成验收 PNG（可选依赖 playwright）")
    parser.add_argument("--write-manifest", action="store_true",
                        help="同时重写 evidence/shots/MANIFEST.txt（改了渲染参数或升级 chromium 后需要）")
    options = parser.parse_args(argv)
    written = render()
    if options.write_manifest:
        write_manifest(written)
    total = sum(item[3] for item in written)
    tag = "manifest=written" if options.write_manifest else "manifest=unchanged"
    print("RESULT: PASS pngs=" + str(len(written)) + " min_width=" + str(min(item[1] for item in written))
          + " total_bytes=" + str(total) + " " + tag)
    return 0


if __name__ == "__main__":
    sys.exit(main())
