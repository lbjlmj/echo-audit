"""七个可程序化执行的审计程序（余额核对 / 分析程序 / 抽样 / 异常检查）。

每个执行器对应程序表中一类规则明确的条目，输入均来自平台已入库的科目余额表
（account_balance）与序时账（journal_entry），不依赖现场证据。
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from sqlalchemy import select

from app.models.statement import AccountBalance, JournalEntry, StatementImport
from app.services.worksheet import writers
from app.services.worksheet.program_runners.base import (
    ProgramContext,
    ProgramResult,
    compute_status,
)

TOL = Decimal("0.01")
# 存货原值一级科目（明细表口径，含生产成本与劳务成本，不含跌价准备）
INVENTORY_CODES = (
    "1240", "1401", "1402", "1403", "1404", "1405", "1406",
    "1407", "1408", "1411", "1421", "5001", "5201",
)
RECEIVABLE_CODES = ("1122", "1221")
PAYABLE_CODES = ("2202", "2241")


def _rows(ctx: ProgramContext) -> list[AccountBalance]:
    return list(
        ctx.db.scalars(
            select(AccountBalance).where(
                AccountBalance.project_no == ctx.project_no,
                AccountBalance.period == ctx.period,
                AccountBalance.is_auxiliary.is_(False),
            )
        )
    )


def _source(ctx: ProgramContext):
    return writers.BalanceSource(_rows(ctx))


def _journal(ctx: ProgramContext) -> list:
    """按年度导入批次取序时账（行 period 为月份，年度标签在导入批次）。"""
    ids = [
        x
        for x in ctx.db.scalars(
            select(StatementImport.id).where(
                StatementImport.project_no == ctx.project_no,
                StatementImport.period == ctx.period,
                StatementImport.status == "parsed",
                StatementImport.kind == "journal",
            )
        )
    ]
    if not ids:
        return []
    rows = ctx.db.execute(
        select(
            JournalEntry.voucher_no, JournalEntry.entry_date, JournalEntry.account_code,
            JournalEntry.account_name, JournalEntry.summary,
            JournalEntry.debit, JournalEntry.credit,
        ).where(
            JournalEntry.import_id.in_(ids),
            JournalEntry.is_auxiliary.is_(False),
        )
    ).all()
    year = int(ctx.period[:4])
    return [r for r in rows if r.entry_date is not None and r.entry_date.year == year]


# ---------- P-BAL-01 明细表编制与加计 ----------


def run_detail_split(ctx: ProgramContext) -> ProgramResult:
    source = _source(ctx)
    rows = []
    total_open = total_ytd_d = total_ytd_c = total_close = Decimal("0")
    for code in INVENTORY_CODES:
        opening, detail, found = source.amount((code,), "opening", "debit")
        if not found:
            continue
        ytd_d, _, _ = source.amount((code,), "ytd", "debit")
        ytd_c, _, _ = source.amount((code,), "ytd", "credit")
        closing, _, _ = source.amount((code,), "closing", "debit")
        name = next((d.get("科目名称") for d in detail if d.get("科目名称")), code)
        rows.append(
            {
                "科目": code, "名称": name, "期初": opening, "本年借方": ytd_d,
                "本年贷方": ytd_c, "期末": closing,
                "期末_重算": opening + ytd_d - ytd_c,
            }
        )
        total_open += opening
        total_ytd_d += ytd_d
        total_ytd_c += ytd_c
        total_close += closing
    findings = [
        {"科目": r["科目"], "差异": r["期末"] - r["期末_重算"]}
        for r in rows
        if abs(r["期末"] - r["期末_重算"]) > TOL
    ]
    return ProgramResult(
        program_id="P-BAL-01", name="存货明细表编制与加计核对", category="余额核对",
        status="insufficient_data" if not rows else compute_status(findings, total_close - (
            total_open + total_ytd_d - total_ytd_c)),
        metrics={
            "科目数": len(rows), "期初合计": total_open, "借方合计": total_ytd_d,
            "贷方合计": total_ytd_c, "期末合计": total_close,
        },
        findings=findings, evidence={"明细": rows},
        note="按一级科目分解并加计；期末重算＝期初+借方-贷方",
    )


# ---------- P-BAL-02 总账与明细账核对 ----------


def run_ledger_tie(ctx: ProgramContext) -> ProgramResult:
    rows = _rows(ctx)
    parents = [r for r in rows if r.level == 1 and r.account_code]
    findings, detail = [], []
    checked = 0
    for parent in parents:
        code = parent.account_code
        children = [
            r for r in rows
            if r.account_code != code and (r.account_code or "").startswith(code)
            and r.level > 1 and not getattr(r, "is_auxiliary", False)
        ]
        # 只取叶子明细，避免与中间汇总行重复
        leaf = [
            c for c in children
            if not any(o.account_code != c.account_code and o.account_code.startswith(c.account_code)
                       for o in children)
        ]
        if not leaf:
            continue
        checked += 1
        p_open = Decimal(parent.opening_debit or 0) - Decimal(parent.opening_credit or 0)
        c_open = sum(Decimal(c.opening_debit or 0) - Decimal(c.opening_credit or 0) for c in leaf)
        p_close = Decimal(parent.closing_debit or 0) - Decimal(parent.closing_credit or 0)
        c_close = sum(Decimal(c.closing_debit or 0) - Decimal(c.closing_credit or 0) for c in leaf)
        d_open, d_close = p_open - c_open, p_close - c_close
        if abs(d_open) > TOL or abs(d_close) > TOL:
            findings.append(
                {"科目": code, "名称": parent.account_name,
                 "期初差异": d_open, "期末差异": d_close, "明细数": len(leaf)}
            )
        detail.append({"科目": code, "明细数": len(leaf), "期初差异": d_open, "期末差异": d_close})
    return ProgramResult(
        program_id="P-BAL-02", name="总账与明细账合计数核对", category="余额核对",
        status="insufficient_data" if checked == 0 else ("difference" if findings else "passed"),
        metrics={"核对科目数": checked, "差异科目数": len(findings)},
        findings=findings, evidence={"明细": detail},
        note="一级科目余额与其叶子明细科目加总比对，容差 0.01 元",
    )


# ---------- P-BAL-03 期初期末滚动核对 ----------


def run_rollforward(ctx: ProgramContext) -> ProgramResult:
    rows = [r for r in _rows(ctx) if r.level == 1]
    findings, detail = [], []
    for r in rows:
        debit_side = Decimal(r.opening_debit or 0) + Decimal(r.ytd_debit or 0) \
            - Decimal(r.ytd_credit or 0) - Decimal(r.closing_debit or 0)
        credit_side = Decimal(r.opening_credit or 0) + Decimal(r.ytd_credit or 0) \
            - Decimal(r.ytd_debit or 0) - Decimal(r.closing_credit or 0)
        # 正常余额方向：借方科目用 debit_side，贷方科目用 credit_side；两者均为 0 即滚动成立
        ok = abs(debit_side) <= TOL or abs(credit_side) <= TOL
        if not ok:
            findings.append(
                {"科目": r.account_code, "名称": r.account_name, "借方口径差异": debit_side,
                 "贷方口径差异": credit_side}
            )
        detail.append({"科目": r.account_code, "借方口径差异": debit_side,
                       "贷方口径差异": credit_side})
    return ProgramResult(
        program_id="P-BAL-03", name="科目余额滚动核对（期初+发生-期末）",
        category="余额核对",
        status="insufficient_data" if not rows else ("difference" if findings else "passed"),
        metrics={"核对科目数": len(rows), "不成立科目数": len(findings)},
        findings=findings, evidence={"明细": detail},
        note="期初余额+本年借方-本年贷方=期末余额，容差 0.01 元",
    )


# ---------- P-ANA-01 月度发生额分析 ----------


def run_monthly(ctx: ProgramContext, prefixes: tuple[str, ...] = ("1403", "1122", "2202")) -> ProgramResult:
    rows = _journal(ctx)
    if not rows:
        return ProgramResult(
            program_id="P-ANA-01", name="月度发生额分析", category="实质性分析程序",
            status="insufficient_data", metrics={"科目组": list(prefixes)},
            note="该期间序时账未入库，无法执行",
        )
    month = defaultdict(lambda: [Decimal("0"), Decimal("0")])
    by_code = defaultdict(lambda: [Decimal("0"), Decimal("0")])
    for r in rows:
        code = r.account_code or ""
        hit = next((p for p in prefixes if code.startswith(p)), None)
        if not hit:
            continue
        m = r.entry_date.month
        month[m][0] += Decimal(r.debit or 0)
        month[m][1] += Decimal(r.credit or 0)
        by_code[hit][0] += Decimal(r.debit or 0)
        by_code[hit][1] += Decimal(r.credit or 0)
    findings = []
    for hit, (d, c) in by_code.items():
        hit_rows = [
            x for x in _rows(ctx)
            if x.account_code == hit and x.level == 1
        ]
        if len(hit_rows) == 1:
            bal_d = Decimal(hit_rows[0].ytd_debit or 0)
            bal_c = Decimal(hit_rows[0].ytd_credit or 0)
            if abs(d - bal_d) > TOL or abs(c - bal_c) > TOL:
                findings.append(
                    {"科目": hit, "序时账借方": d, "余额表借方": bal_d,
                     "序时账贷方": c, "余额表贷方": bal_c}
                )
    return ProgramResult(
        program_id="P-ANA-01", name="月度发生额分析", category="实质性分析程序",
        status="difference" if findings else "passed",
        metrics={
            "科目组": list(prefixes),
            "月度借方合计": {m: v[0] for m, v in sorted(month.items())},
            "月度贷方合计": {m: v[1] for m, v in sorted(month.items())},
            "全年借方": sum(v[0] for v in by_code.values()),
            "全年贷方": sum(v[1] for v in by_code.values()),
        },
        findings=findings,
        note="按记账月份汇总序时账借贷发生额，并与科目余额表本年累计发生额比对",
    )


# ---------- P-ANA-02 期末结构与变动分析 ----------


def run_structure(ctx: ProgramContext, codes: tuple[str, ...] = INVENTORY_CODES) -> ProgramResult:
    source = _source(ctx)
    items, total_open, total_close = [], Decimal("0"), Decimal("0")
    for code in codes:
        opening, detail, found = source.amount((code,), "opening", "debit")
        closing, _, found_c = source.amount((code,), "closing", "debit")
        if not (found or found_c):
            continue
        name = next((d.get("科目名称") for d in detail if d.get("科目名称")), code)
        items.append({"科目": code, "名称": name, "期初": opening, "期末": closing,
                      "变动额": closing - opening})
        total_open += opening
        total_close += closing
    findings = []
    for item in items:
        item["期末占比"] = (
            (item["期末"] / total_close).quantize(Decimal("0.0001"))
            if total_close else Decimal("0")
        )
        if total_open and item["期初"]:
            rate = (item["期末"] - item["期初"]) / abs(item["期初"])
            item["变动率"] = rate.quantize(Decimal("0.0001"))
            if abs(rate) > Decimal("0.3"):
                findings.append(
                    {"科目": item["科目"], "名称": item["名称"],
                     "变动率": item["变动率"], "变动额": item["变动额"]}
                )
        else:
            item["变动率"] = None
    return ProgramResult(
        program_id="P-ANA-02", name="期末余额结构与变动分析", category="实质性分析程序",
        status="insufficient_data" if not items else ("difference" if findings else "passed"),
        metrics={"科目数": len(items), "期初合计": total_open, "期末合计": total_close},
        findings=findings, evidence={"明细": items},
        note="变动率超过 ±30% 列为关注项，供项目组判断，不直接定性",
    )


# ---------- P-SAM-01 凭证抽样 ----------


def run_voucher_sampling(
    ctx: ProgramContext,
    prefixes: tuple[str, ...] = ("1401", "1403", "1405", "5001"),
    top_n: int = 30,
) -> ProgramResult:
    rows = _journal(ctx)
    if not rows:
        return ProgramResult(
            program_id="P-SAM-01", name="凭证抽样（金额降序）", category="抽样",
            status="insufficient_data", metrics={"样本目标": top_n},
            note="该期间序时账未入库，无法抽样",
        )
    candidates = []
    for r in rows:
        code = r.account_code or ""
        if not code.startswith(prefixes):
            continue
        debit, credit = Decimal(r.debit or 0), Decimal(r.credit or 0)
        amount = debit if debit else credit
        if amount > 0:
            candidates.append(
                {"日期": str(r.entry_date), "凭证号": r.voucher_no, "科目": code,
                 "科目名称": r.account_name, "摘要": r.summary, "金额": amount,
                 "方向": "借" if debit else "贷"}
            )
    candidates.sort(key=lambda x: -x["金额"])
    samples = candidates[:top_n]
    return ProgramResult(
        program_id="P-SAM-01", name="凭证抽样（金额降序）", category="抽样",
        status="insufficient_data" if not samples else "passed",
        metrics={"候选笔数": len(candidates), "抽取笔数": len(samples),
                 "抽样方法": f"存货及成本类科目单笔发生额降序前 {top_n} 笔"},
        evidence={"样本": samples},
        note="仅抽取并照录账载信息；附件检查与结论需项目组执行",
    )


# ---------- P-EXC-01 负余额与异常余额检查 ----------


# 资产类正常为贷方余额的备抵/调整科目，不属方向异常
CONTRA_CODES = {
    "1231", "1471", "1503", "1532", "1602", "1603", "1702", "1703", "1621",
}
CONTRA_WORDS = ("准备", "折旧", "摊销", "未实现融资收益", "跌价", "减值", "累计")


def run_negative_balance(ctx: ProgramContext) -> ProgramResult:
    rows = _rows(ctx)
    findings = []
    for r in rows:
        if r.level != 1:
            continue
        code = r.account_code or ""
        name = r.account_name or ""
        if code in CONTRA_CODES or any(w in name for w in CONTRA_WORDS):
            continue
        if code[:2] not in (
            "11", "12", "13", "14", "15", "16", "17", "18", "19",
        ):
            continue
        net = Decimal(r.closing_debit or 0) - Decimal(r.closing_credit or 0)
        if net < 0:
            findings.append(
                {"科目": code, "名称": name, "期末净额": net,
                 "类型": "资产类出现贷方净余额，需查明是否重分类"}
            )
    return ProgramResult(
        program_id="P-EXC-01", name="负余额与方向异常检查", category="异常检查",
        status="passed" if not findings else "difference",
        metrics={"扫描科目数": len(rows), "异常项数": len(findings)},
        findings=findings,
        note="已排除备抵/调整类科目（坏账准备、累计折旧、累计摊销、未实现融资收益等）；"
             "仅提示需查明重分类，不自动调整",
    )
