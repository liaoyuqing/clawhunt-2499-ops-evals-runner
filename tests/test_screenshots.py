"""验收截图取证：evidence/shots 的 PNG 宽度、字节数、sha256 与清单一致（scripts/check_screenshots.py）。"""

import hashlib
import re
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHOTS = ROOT / "evidence" / "shots"
MANIFEST = SHOTS / "MANIFEST.txt"
SCRIPT = ROOT / "scripts" / "check_screenshots.py"
MIN_WIDTH = 1400
LINE_RE = re.compile(r"^(\S+) (\d+)x(\d+) (\d+) sha256=([0-9a-f]{64})$")


def manifest_entries():
    entries = []
    for line in MANIFEST.read_text(encoding="utf-8").splitlines():
        match = LINE_RE.match(line.strip())
        if match:
            entries.append(match.groups())
    return entries


def last_line(completed):
    lines = [item for item in completed.stdout.splitlines() if item.strip()]
    assert lines, completed.stdout + completed.stderr
    return lines[-1]


def test_manifest_lists_the_three_acceptance_shots():
    names = {entry[0] for entry in manifest_entries()}
    assert names == {"ac3-diffs-paired.png", "selfcheck-cards.png", "report-full.png"}


def test_pngs_match_manifest_and_are_wide_enough():
    for name, width, height, size, digest in manifest_entries():
        data = (SHOTS / name).read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n", name
        actual = struct.unpack(">II", data[16:24])
        assert actual == (int(width), int(height)), name
        assert len(data) == int(size), name
        assert hashlib.sha256(data).hexdigest() == digest, name
        assert actual[0] >= MIN_WIDTH, name


def test_screenshot_checker_passes_on_committed_evidence():
    completed = subprocess.run([sys.executable, str(SCRIPT)], cwd=str(ROOT),
                               capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
    assert completed.returncode == 0, completed.stdout + completed.stderr
    tail = last_line(completed)
    assert tail.startswith("RESULT: PASS pngs=3 "), tail
    assert "total_bytes=" in tail and "manifest=ok" in tail, tail


def test_checker_detects_a_size_mismatch(tmp_path):
    source = SHOTS / "ac3-diffs-paired.png"
    copied = tmp_path / "ac3-diffs-paired.png"
    copied.write_bytes(source.read_bytes())
    line = [item for item in MANIFEST.read_text(encoding="utf-8").splitlines()
            if item.startswith("ac3-diffs-paired.png")][0]
    name, size_text, rest = line.split(" ")[0], line.split(" ")[2], " ".join(line.split(" ")[3:])
    bogus = tmp_path / "MANIFEST.txt"
    bogus.write_text(name + " " + line.split(" ")[1] + " " + str(int(size_text) - 1) + " " + rest + chr(10),
                     encoding="utf-8", newline="\n")
    completed = subprocess.run([sys.executable, str(SCRIPT), "--manifest", str(bogus)],
                               cwd=str(ROOT), capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
    assert completed.returncode == 1
    assert "RESULT: FAIL" in last_line(completed)
