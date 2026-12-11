"""仓库 PII 扫描：邮箱、手机号、身份证、@句柄、常见姓名黑名单；同时扫 HTML 产物里的
可执行脚本标签与内联事件（<script、onerror=），保证报告页只含静态文本。

纯标准库实现，供本地与 CI 裸跑：命中任何一条规则时打印 `文件:行` 并以退出码 1 结束；
全部通过时末行固定输出 `RESULT: PASS files=<n> hits=0 html_scripts=0`，便于脚本与报告引用。
扫描范围是仓库内全部可解码的文本文件（跳过 .git、缓存目录与二进制内容）；
扫描器自身含黑名单字面量，单独跳过不计入统计。
"""

import re
import sys
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SELF = Path(__file__).resolve()
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".venv", "node_modules"}
CODE_SUFFIXES = {".py", ".sh", ".ps1", ".js", ".ts", ".bat"}
HTML_SUFFIXES = {".html", ".htm"}

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
HANDLE = re.compile(r"(?<![\w.])@[A-Za-z0-9][A-Za-z0-9_-]{2,}\.[A-Za-z]{2,}")
PHONE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
ID_CARD = re.compile(r"(?<!\d)(\d{6})((?:19|20)\d{2})(\d{2})(\d{2})\d{3}[\dXx](?!\d)")
LATIN_NAME = re.compile(r"\b(?:John|Jane|Alice|Bob|Charlie|David|Mary)\s+(?:Smith|Doe|Lee|Johnson|Brown)\b")
CN_NAMES = (
    "\u5f20\u4f1f", "\u738b\u82b3", "\u674e\u5a1c", "\u5218\u6d0b", "\u9648\u9759",
    "\u6768\u5e06", "\u8d75\u78ca", "\u9ec4\u654f", "\u5468\u6770", "\u5434\u660a",
    "\u5f90\u5f3a", "\u5b59\u4e3d", "\u9a6c\u8d85", "\u6731\u7433", "\u80e1\u519b",
    "\u90ed\u71d5", "\u4f55\u52c7", "\u9ad8\u7fd4", "\u6797\u5cf0", "\u7f57\u9759",
)
CN_NAME = re.compile("|".join(CN_NAMES))

HTML_SCRIPT = re.compile(r"<\s*script\b", re.IGNORECASE)
HTML_ONERROR = re.compile(r"onerror\s*=", re.IGNORECASE)


def iter_text_files():
    for path in sorted(REPO_ROOT.rglob("*")):
        if not path.is_file():
            continue
        if path == SELF:
            continue
        if SKIP_DIRS.intersection(path.relative_to(REPO_ROOT).parts):
            continue
        raw = path.read_bytes()
        if b"\x00" in raw[:8192]:
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        yield path, text


def scan_line(line):
    hits = []
    for match in EMAIL.finditer(line):
        hits.append(("email", match.group(0)))
    for match in HANDLE.finditer(line):
        hits.append(("handle", match.group(0)))
    for match in PHONE.finditer(line):
        hits.append(("phone", match.group(0)))
    for match in ID_CARD.finditer(line):
        digits = match.group(0)
        try:
            datetime.strptime(digits[6:14], "%Y%m%d")
        except ValueError:
            continue
        hits.append(("id_card", digits[:6] + "********" + digits[-4:]))
    for match in CN_NAME.finditer(line):
        hits.append(("name", match.group(0)))
    for match in LATIN_NAME.finditer(line):
        hits.append(("name", match.group(0)))
    return hits


def scan_html(text):
    """HTML 产物只允许静态文本：返回 (行号, 类型, 片段) 列表。"""
    hits = []
    for number, line in enumerate(text.splitlines(), start=1):
        if HTML_SCRIPT.search(line):
            hits.append((number, "html_script", "<script"))
        if HTML_ONERROR.search(line):
            hits.append((number, "html_onerror", "onerror="))
    return hits


def main():
    files = 0
    total_hits = 0
    html_scripts = 0
    for path, text in iter_text_files():
        files += 1
        relative = path.relative_to(REPO_ROOT).as_posix()
        for number, line in enumerate(text.splitlines(), start=1):
            if path.suffix in CODE_SUFFIXES:
                hits = [hit for hit in scan_line(line) if hit[0] != "handle"]
            else:
                hits = scan_line(line)
            for kind, value in hits:
                total_hits += 1
                print(relative + ":" + str(number) + ": [" + kind + "] " + value)
        if path.suffix in HTML_SUFFIXES:
            for number, kind, value in scan_html(text):
                html_scripts += 1
                print(relative + ":" + str(number) + ": [" + kind + "] " + value)
    if total_hits or html_scripts:
        print("RESULT: FAIL files=" + str(files) + " hits=" + str(total_hits)
              + " html_scripts=" + str(html_scripts))
        return 1
    print("RESULT: PASS files=" + str(files) + " hits=0 html_scripts=0")
    return 0


if __name__ == "__main__":
    sys.exit(main())
