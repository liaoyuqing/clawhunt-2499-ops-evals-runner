"""评测运行器的数据模型（仅标准库，无第三方依赖）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional

FEATURE_CODE = "ops.eval"


@dataclass(frozen=True)
class Sample:
    """一条评测样例：输入上下文 + 期望要点 + 检查器配置。"""

    id: str
    input: Dict[str, Any]
    expected_points: List[str]
    checks: Dict[str, Any]


@dataclass(frozen=True)
class Dataset:
    """一个功能的评测集，按 function + dataset_version 组织。"""

    function: str
    dataset_version: str
    dimensions: List[str]
    samples: List[Sample]


@dataclass(frozen=True)
class GatewayCall:
    """一次模型调用。sample 仅供桩实现按夹具生成确定性输出，不进入请求体。"""

    function: str
    template_version: str
    sample: Sample
    model: str
    messages: List[Dict[str, str]]
    seed: int
    temperature: float
    run_id: str


@dataclass(frozen=True)
class GatewayUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass
class GatewayResponse:
    output: Dict[str, Any]
    usage: GatewayUsage
    latency_ms: float
    model: str
    request_id: str
    attempts: int = 1
    raw_text: Optional[str] = None
