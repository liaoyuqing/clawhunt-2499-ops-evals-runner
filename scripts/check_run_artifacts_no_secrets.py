#!/usr/bin/env python
"""扫描样例运行产物是否夹带凭据。

覆盖预检意见：evals/runs 下的 selfcheck-demo 等样例由桩网关确定性生成，
必须证明其中只有 seed=42 与虚构数据，没有平台 key、GitHub token、
Authorization 头或环境变量名。默认扫仓库内 evals/runs，可 --root 指向临时目录。

末行固定为 RESULT，便于 grep；命中任何一项退出 1。
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ROOT = REPO_ROOT / "evals" / "runs"

# (名称, 正则)：凭据形态 + 认证头 + 环境变量名。
PATTERNS = [
    ("platform_key", re.compile(r"cph_[A-Za-z0-9]{8,}")),
    ("github_token", re.compile(r"gh[pousr]_[A-Za-z0-9]{8,}")),
    ("bearer_token", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{8,}", re.IGNORECASE)),
    ("authorization_header", re.compile(r"\bAuthorization\b[\"\']?\s*:", re.IGNORECASE)),
    ("env_var_name", re.compile(
        r"\b(?:[A-Z][A-Z0-9_]{2,}_(?:API_KEY|TOKEN|SECRET)|"
        r"OPENAI_API_KEY|ANTHROPIC_API_KEY|GITHUB_TOKEN|GH_TOKEN|CLAWHUNT_API_KEY)\b"
    )),
]

TEXT_SUFFIXES = {".json", ".jsonl", ".md", ".html", ".htm", ".txt", ".csv", ".log", ".yaml", ".yml"}


def iter_files(root: Path):
    for path in sorted(root.rglob("*")):
        if path.is_file() and (path.suffix.lower() in TEXT_SUFFIXES or path.suffix == ""):
            yield path


def scan(root: Path):
    files = 0
    hits = []
    for path in iter_files(root):
        files += 1
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:  # 读不了也算失败，不静默跳过
            hits.append((path, 0, "unreadable", str(exc)))
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for name, pattern in PATTERNS:
                if pattern.search(line):
                    hits.append((path, lineno, name, line.strip()[:160]))
    runs = [p for p in root.iterdir() if p.is_dir()] if root.is_dir() else []
    return len(runs), files, hits


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="扫描 evals/runs 是否含凭据或环境变量名")
    parser.add_argument("--root", default=str(DEFAULT_ROOT), help="要扫描的目录（默认 evals/runs）")
    args = parser.parse_args(argv)

    root = Path(args.root)
    if not root.is_dir():
        print("RESULT: FAIL reason=root_not_found root=" + str(root))
        return 2

    runs, files, hits = scan(root)
    for path, lineno, name, detail in hits[:20]:
        try:
            shown = path.relative_to(REPO_ROOT).as_posix()
        except ValueError:
            shown = str(path)
        print(shown + ":" + str(lineno) + ": " + name + ": " + detail)
    if hits:
        print("RESULT: FAIL runs=" + str(runs) + " files=" + str(files)
              + " hits=" + str(len(hits)) + " patterns=" + str(len(PATTERNS)))
        return 1
    print("RESULT: PASS runs=" + str(runs) + " files=" + str(files)
          + " hits=0 patterns=" + str(len(PATTERNS)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
