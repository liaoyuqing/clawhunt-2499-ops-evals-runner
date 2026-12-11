"""仓库内路径解析：输出元数据只记录相对路径，不泄漏运行机器信息。"""

from __future__ import annotations

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def project_path(*parts: str) -> Path:
    return PROJECT_ROOT.joinpath(*parts)


def display_path(path: os.PathLike | str) -> str:
    """尽量返回相对仓库根的展示路径；仓库外的路径只保留文件名。"""
    candidate = Path(path)
    try:
        return candidate.resolve().relative_to(PROJECT_ROOT).as_posix()
    except (ValueError, OSError):
        return candidate.name
