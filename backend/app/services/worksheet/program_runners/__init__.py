"""可程序化审计程序注册表与执行入口。

用法：
    python -m app.services.worksheet.program_runners --project P2025004 --period 202512
    from app.services.worksheet.program_runners import execute
    results = execute(db, project_no="P2025004", period="202512")
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from app.services.worksheet.program_runners.base import (
    ProgramContext,
    ProgramResult,
    ProgramSpec,
)
from app.services.worksheet.program_runners import runners as R

REGISTRY: dict[str, ProgramSpec] = {
    "P-BAL-01": ProgramSpec(
        program_id="P-BAL-01", name="存货明细表编制与加计核对", category="余额核对",
        source="4110 存货 程序1（获取或编制明细表，复核加计正确）",
        run=R.run_detail_split,
        inputs=("account_balance",), outputs=("明细表期初/借方/贷方/期末", "加计差异"),
        applicable=("编制明细表", "复核加计", "加计"),
    ),
    "P-BAL-02": ProgramSpec(
        program_id="P-BAL-02", name="总账与明细账合计数核对", category="余额核对",
        source="各科目程序1（与总账数、报表数及明细账合计数核对）",
        run=R.run_ledger_tie,
        inputs=("account_balance",), outputs=("总账与明细加总差异",),
        applicable=("与明细账合计数核对", "与总账", "核对是否相符"),
    ),
    "P-BAL-03": ProgramSpec(
        program_id="P-BAL-03", name="科目余额滚动核对", category="余额核对",
        source="各科目程序（期初+本期发生-期末核对）",
        run=R.run_rollforward,
        inputs=("account_balance",), outputs=("滚动差异",),
        applicable=("期初", "期末", "发生额", "勾稽"),
    ),
    "P-ANA-01": ProgramSpec(
        program_id="P-ANA-01", name="月度发生额分析", category="实质性分析程序",
        source="程序2（实施实质性分析程序）",
        run=R.run_monthly,
        inputs=("journal_entry", "account_balance"), outputs=("月度借贷发生额", "与余额表差异"),
        applicable=("实质性分析程序", "月份", "发生额", "趋势", "波动"),
    ),
    "P-ANA-02": ProgramSpec(
        program_id="P-ANA-02", name="期末余额结构与变动分析", category="实质性分析程序",
        source="程序2（分析程序：构成与变动）",
        run=R.run_structure,
        inputs=("account_balance",), outputs=("结构占比", "变动率", "关注项"),
        applicable=("结构", "占比", "比较", "变动"),
    ),
    "P-SAM-01": ProgramSpec(
        program_id="P-SAM-01", name="凭证抽样（金额降序）", category="抽样",
        source="程序（抽查大额凭证/存货凭证抽查测试）",
        run=R.run_voucher_sampling,
        inputs=("journal_entry",), outputs=("样本清单", "抽样方法与规模"),
        applicable=("抽查", "抽样", "凭证"),
    ),
    "P-EXC-01": ProgramSpec(
        program_id="P-EXC-01", name="负余额与方向异常检查", category="异常检查",
        source="程序（检查明细表异常或负余额项目）",
        run=R.run_negative_balance,
        inputs=("account_balance",), outputs=("负余额清单",),
        applicable=("负余额", "异常余额", "异常或负余额"),
    ),
}

RUN_DIR = Path(__file__).resolve().parents[4] / "var" / "program_runs"


def execute(
    db,
    *,
    project_no: str,
    period: str,
    program_ids: list[str] | None = None,
    client: str = "",
    persist: bool = True,
) -> list[ProgramResult]:
    """执行指定程序（默认全部），结果统一落盘，返回结果列表。"""
    ids = program_ids or list(REGISTRY)
    unknown = [i for i in ids if i not in REGISTRY]
    if unknown:
        raise KeyError(f"未注册的程序：{'、'.join(unknown)}")
    ctx = ProgramContext(db=db, project_no=project_no, period=period, client=client)
    results = [REGISTRY[i].run(ctx) for i in ids]
    if persist:
        _persist(project_no, period, results)
    return results


def _persist(project_no: str, period: str, results: list[ProgramResult]) -> Path:
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    target = RUN_DIR / f"{project_no}_{period}.json"
    payload = {
        "project_no": project_no,
        "period": period,
        "run_at": datetime.now(UTC).isoformat(),
        "engine": "program_runners",
        "results": [r.to_dict() for r in results],
        "summary": {
            "total": len(results),
            "passed": sum(1 for r in results if r.status == "passed"),
            "difference": sum(1 for r in results if r.status == "difference"),
            "insufficient_data": sum(
                1 for r in results if r.status == "insufficient_data"
            ),
        },
    }
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return target


def list_programs() -> list[dict]:
    return [
        {
            "程序编号": s.program_id,
            "程序名称": s.name,
            "类别": s.category,
            "来源": s.source,
            "输入": list(s.inputs),
            "输出": list(s.outputs),
        }
        for s in REGISTRY.values()
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description="执行可程序化审计程序")
    parser.add_argument("--project", required=True)
    parser.add_argument("--period", required=True)
    parser.add_argument("--ids", nargs="*", default=None)
    args = parser.parse_args()

    from app.db.session import get_session_factory

    db = get_session_factory()()
    try:
        results = execute(
            db, project_no=args.project, period=args.period,
            program_ids=args.ids, persist=True,
        )
    finally:
        db.close()
    for r in results:
        print(
            f"{r.program_id} {r.name} [{r.status}] "
            f"发现={len(r.findings)} 指标={json.dumps(r.metrics, ensure_ascii=False, default=str)[:160]}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
