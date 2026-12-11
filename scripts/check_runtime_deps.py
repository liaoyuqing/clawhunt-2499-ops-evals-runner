#!/usr/bin/env python3
"""运行期依赖自证：ops/evals 只用标准库，第三方依赖只允许测试期的 pytest。

三件事：
  1. 逐个 AST 解析 ops/evals/**/*.py 的 import，顶层模块必须落在
     sys.stdlib_module_names（标准库）或仓库内的本地模块里，其余一律算外部依赖；
  2. requirements.txt 里只允许出现 pytest（测试期依赖）；
  3. 运行期代码（ops/**）不允许 import pytest —— 证明测试框架没有渗进运行路径。

末行固定：RESULT: PASS runtime_modules=stdlib only external=0 test_only=pytest
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from typing import List, Set

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_DIR = ROOT / "ops" / "evals"
REQUIREMENTS = ROOT / "requirements.txt"
LOCAL_ROOT = ROOT / "ops"
ALLOWED_TEST_ONLY = {"pytest"}


def local_modules() -> Set[str]:
    names: Set[str] = set()
    if not LOCAL_ROOT.is_dir():
        return names
    for child in LOCAL_ROOT.iterdir():
        if child.name.startswith("_"):
            continue
        if child.is_dir() or child.suffix == ".py":
            names.add(child.stem)
    return names


def imported_modules(path: Path) -> Set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: Set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                found.add(node.module.split(".")[0])
    return found


def main() -> int:
    problems: List[str] = []
    local = local_modules()
    stdlib = set(sys.stdlib_module_names)
    files = sorted(RUNTIME_DIR.rglob("*.py"))
    external: Set[str] = set()
    seen: Set[str] = set()
    for path in files:
        mods = imported_modules(path)
        seen |= mods
        for name in mods:
            if name == "__future__" or name in stdlib or name in local:
                continue
            if name in ALLOWED_TEST_ONLY:
                problems.append(path.relative_to(ROOT).as_posix() + ": 运行期代码 import 了测试期依赖 " + name)
                continue
            external.add(name)
    for name in sorted(external):
        problems.append("运行期出现外部依赖: " + name)

    test_only: Set[str] = set()
    if not REQUIREMENTS.is_file():
        problems.append("缺少 requirements.txt")
    else:
        for raw in REQUIREMENTS.read_text(encoding="utf-8").splitlines():
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            name = line.split("=", 1)[0].split(">", 1)[0].split("<", 1)[0].split("[", 1)[0].strip().lower()
            test_only.add(name)
            if name not in ALLOWED_TEST_ONLY:
                problems.append("requirements.txt 出现非测试期依赖: " + name)

    for item in problems:
        print("  FAIL " + item)
    status = "PASS" if not problems else "FAIL"
    print("")
    print("RESULT: " + status + " runtime_modules=stdlib only external=" + str(len(external))
          + " test_only=" + (",".join(sorted(test_only)) or "none")
          + " files=" + str(len(files)))
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
