"""可程序化审计程序执行器测试：余额核对、滚动核对、月度分析、落盘规范。"""

from decimal import Decimal
from datetime import date

from app.models.statement import AccountBalance, JournalEntry, StatementImport
from app.services.worksheet import program_runners

PROJECT = "P2025004"
PERIOD = "202512"


def _bal(code, name, level=1, od=0, oc=0, yd=0, yc=0, cd=0, cc=0, imp="imp1"):
    return AccountBalance(
        import_id=imp, project_no=PROJECT, period=PERIOD,
        account_code=code, account_name=name, level=level,
        opening_debit=Decimal(str(od)), opening_credit=Decimal(str(oc)),
        ytd_debit=Decimal(str(yd)), ytd_credit=Decimal(str(yc)),
        closing_debit=Decimal(str(cd)), closing_credit=Decimal(str(cc)),
    )


def test_明细表加计与滚动核对(db_session):
    db_session.add_all(
        [
            _bal("1403", "原材料", od=1000, yd=600, yc=100, cd=1500),
            _bal("1405", "库存商品", od=500, yd=200, yc=300, cd=400),
            _bal("140301", "原材料-化工原料", level=2, od=1000, yd=600, yc=100, cd=1500),
            _bal("140302", "原材料-外购树脂", level=2, od=0, yd=0, yc=0, cd=0),
        ]
    )
    db_session.commit()

    detail = program_runners.execute(
        db_session, project_no=PROJECT, period=PERIOD,
        program_ids=["P-BAL-01"], persist=False,
    )[0]
    assert detail.status == "passed"
    assert Decimal(detail.metrics["期末合计"]) == Decimal("1900.00")
    assert detail.metrics["科目数"] == 2

    roll = program_runners.execute(
        db_session, project_no=PROJECT, period=PERIOD,
        program_ids=["P-BAL-03"], persist=False,
    )[0]
    assert roll.status == "passed"
    assert roll.findings == []


def test_滚动核对能发现不平科目(db_session):
    db_session.add(_bal("1403", "原材料", od=1000, yd=600, yc=100, cd=999))
    db_session.commit()

    roll = program_runners.execute(
        db_session, project_no=PROJECT, period=PERIOD,
        program_ids=["P-BAL-03"], persist=False,
    )[0]
    assert roll.status == "difference"
    assert roll.findings[0]["科目"] == "1403"


def test_总账明细核对识别差异(db_session):
    db_session.add_all(
        [
            _bal("1403", "原材料", od=1000, cd=1500),
            _bal("140301", "原材料-化工原料", level=2, od=900, cd=1400),
        ]
    )
    db_session.commit()

    tie = program_runners.execute(
        db_session, project_no=PROJECT, period=PERIOD,
        program_ids=["P-BAL-02"], persist=False,
    )[0]
    assert tie.status == "difference"
    assert tie.findings[0]["科目"] == "1403"
    assert Decimal(str(tie.findings[0]["期末差异"])) == Decimal("100.00")


def test_月度分析按年度批次取序时账(db_session):
    imp = StatementImport(
        project_no=PROJECT, kind="journal", period=PERIOD,
        source_filename="j.xlsx", status="parsed",
    )
    db_session.add(imp)
    db_session.flush()
    db_session.add_all(
        [
            _bal("1403", "原材料", od=0, yd=600, yc=100, cd=500),
            JournalEntry(
                import_id=imp.id, project_no=PROJECT, period="202501",
                entry_date=date(2025, 1, 10), voucher_no="记-001",
                account_code="140301", account_name="原材料-化工原料",
                summary="采购", debit=Decimal("600"), credit=Decimal("0"),
            ),
            JournalEntry(
                import_id=imp.id, project_no=PROJECT, period="202502",
                entry_date=date(2025, 2, 10), voucher_no="记-002",
                account_code="140301", account_name="原材料-化工原料",
                summary="领用", debit=Decimal("0"), credit=Decimal("100"),
            ),
        ]
    )
    db_session.commit()

    res = program_runners.execute(
        db_session, project_no=PROJECT, period=PERIOD,
        program_ids=["P-ANA-01"], persist=False,
    )[0]
    assert res.status == "passed"
    assert Decimal(res.metrics["全年借方"]) == Decimal("600")
    assert Decimal(res.metrics["全年贷方"]) == Decimal("100")


def test_备抵科目不作为方向异常(db_session):
    db_session.add_all(
        [
            _bal("1602", "累计折旧", cc=500),
            _bal("1471", "存货跌价准备", cc=100),
            _bal("1122", "应收账款", cc=300),
        ]
    )
    db_session.commit()

    exc = program_runners.execute(
        db_session, project_no=PROJECT, period=PERIOD,
        program_ids=["P-EXC-01"], persist=False,
    )[0]
    assert exc.status == "difference"
    assert [f["科目"] for f in exc.findings] == ["1122"]


def test_结果落盘符合运行规范(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr(program_runners, "RUN_DIR", tmp_path)
    db_session.add(_bal("1403", "原材料", od=1000, yd=600, yc=100, cd=1500))
    db_session.commit()

    program_runners.execute(db_session, project_no=PROJECT, period=PERIOD, persist=True)
    files = list(tmp_path.glob("*.json"))
    assert len(files) == 1
    payload = files[0].read_text(encoding="utf-8")
    assert '"engine": "program_runners"' in payload
    assert "P-BAL-01" in payload and "P-EXC-01" in payload
