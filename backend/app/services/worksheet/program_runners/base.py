"""可程序化审计程序执行引擎：标准化的上下文、结果与运行记录。

运行规范（与底稿引擎一致）：
- 只读科目余额表与序时账，不修改任何底稿模板；
- 每个程序返回结构化指标、发现与证据，不输出审计意见；
- 数据不足返回 insufficient_data，不静默跳过、不估算；
- 运行结果落盘 var/program_runs/{project}_{period}.json，可复跑、可比对。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Callable

from sqlalchemy.orm import Session


@dataclass
class ProgramContext:
    """程序执行上下文：一个项目 + 一个期间 + 只读数据库会话。"""

    db: Session
    project_no: str
    period: str
    client: str = ""


@dataclass
class ProgramResult:
    """程序执行结果。status: passed / difference / insufficient_data。"""

    program_id: str
    name: str
    category: str
    status: str
    metrics: dict = field(default_factory=dict)
    findings: list[dict] = field(default_factory=list)
    evidence: dict = field(default_factory=dict)
    note: str = ""

    def to_dict(self) -> dict:
        return {
            "程序编号": self.program_id,
            "程序名称": self.name,
            "类别": self.category,
            "结论状态": self.status,
            "指标": _jsonable(self.metrics),
            "发现": _jsonable(self.findings),
            "证据": _jsonable(self.evidence),
            "说明": self.note,
        }


def _jsonable(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


@dataclass(frozen=True)
class ProgramSpec:
    """程序注册信息：来源程序条目 → 执行器 → 输入输出口径。"""

    program_id: str
    name: str
    category: str
    source: str
    run: Callable[[ProgramContext], ProgramResult]
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]
    applicable: tuple[str, ...] = ()


def compute_status(findings: list[dict], diff: Decimal, tolerance: Decimal = Decimal("0.01")) -> str:
    if findings:
        return "difference"
    return "passed" if abs(diff) <= tolerance else "difference"
