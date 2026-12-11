"""python -m ops.evals 入口。"""

from __future__ import annotations

import sys

from .cli import main as cli_main

if __name__ == "__main__":
    sys.exit(cli_main())
