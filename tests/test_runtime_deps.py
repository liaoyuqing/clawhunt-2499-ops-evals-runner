"""运行期依赖口径的用例：ops/evals 只用标准库，pytest 只出现在测试期。

对应预检 critic:safety 的整改：把「标准库唯一」从口头承诺变成可执行断言——
AST 扫 ops/evals/**/*.py 的 import、检查 requirements.txt、确认运行期不 import pytest。
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_runtime_deps.py"


def load_script():
    spec = importlib.util.spec_from_file_location("check_runtime_deps", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_check_runtime_deps_passes():
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run([sys.executable, str(SCRIPT)], cwd=str(ROOT), env=env,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    last = [line for line in proc.stdout.splitlines() if line.strip()][-1]
    assert last.startswith("RESULT: PASS runtime_modules=stdlib only external=0")
    assert "test_only=pytest" in last


def test_requirements_only_pytest():
    names = set()
    for raw in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            names.add(line.split("=", 1)[0].split(">", 1)[0].split("<", 1)[0].strip().lower())
    assert names == {"pytest"}, names


def test_imported_modules_reads_third_party(tmp_path):
    module = load_script()
    sample = tmp_path / "sample.py"
    sample.write_text("import requests" + chr(10) + "from yaml import safe_load" + chr(10)
                      + "from . import local" + chr(10), encoding="utf-8")
    assert module.imported_modules(sample) == {"requests", "yaml"}


def test_local_modules_cover_repo_packages():
    module = load_script()
    local = module.local_modules()
    assert "evals" in local


def test_runtime_code_does_not_import_pytest():
    for path in sorted((ROOT / "ops").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        assert "import pytest" not in text, path.as_posix()


def test_stdlib_import_set_is_resolvable():
    module = load_script()
    mods = module.imported_modules(ROOT / "ops" / "evals" / "runner.py")
    assert mods <= (set(sys.stdlib_module_names) | module.local_modules())
