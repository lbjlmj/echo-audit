"""批量提取审计底稿「程序表」条目并建立程序→工作表映射。

运行：python backend/scripts/procedure_audit/extract_procedures.py

输出（均写入 docs/procedure-mapping/data/）：
- procedures_raw.json   每份底稿程序表的程序条目、索引号、审计目标
- sheet_index.json      每个工作簿全部工作表的索引号与标题，供映射核对
- extract_report.md     提取统计与异常（未能识别程序表的文件逐项列示）

不修改任何模板原件，只读。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.worksheet.worksheet import Worksheet

ROOT = (
    Path(__file__).resolve().parents[2]
    / "templates"
    / "enterprise_gaap"
    / "中小会计师事务所审计底稿(企业会计准则)"
)
OUT = (
    Path(__file__).resolve().parents[3]
    / "docs"
    / "procedure-mapping"
    / "data"
)

INDEX_RE = re.compile(r"^\d{4}(?:[-－—]\d+)*(?:-\d+)*$")
INDEX_INLINE_RE = re.compile(r"\d{4}(?:[-－—]\d+)+")
NUM_ONE = re.compile(r"^(\d{1,2})\s*[.、．]")
NUM_TWO = re.compile(r"^[（(](\d{1,2})[)）]")

STOP_KEYWORDS = ("编制说明", "审计说明", "审计结论", "注：", "说明：")
# 系统计算缓存表，不得当作程序表
CACHE_SHEETS = ("locas", "results", "results_2", "results_3", "results_4", "results_5", "results_6", "out")
# 本身不含审计程序的底稿类型（目录/汇总/声明/试算平衡/合并/沟通/复核/函件模板）
NON_PROGRAM_HINTS = (
    "审计工作底稿目录", "其他项目工作底稿汇总", "控制测试结果汇总表",
    "管理层声明书", "审计工作总结", "试算平衡表", "合并工作底稿",
    "沟通记录", "复核工作底稿", "错报累积", "询证函", "发函清单",
    "回函核对", "被询证者", "函证程序控制措施", "凭证测试表",
    "风险评估结果和内部控制缺陷汇总", "项目组讨论纪要", "审计计划",
    "重要交易、账户余额和披露的认定层次",
)


def pick_program_sheet(wb):
    """选程序表：可见表优先按标题含「程序表/实质性程序/程序」；排除计算缓存表。"""
    visible = [ws for ws in wb.worksheets if ws.sheet_state == "visible"]
    pool = visible or list(wb.worksheets)
    for key in ("程序表", "实质性程序", "程序"):
        for ws in pool:
            if key in ws.title and ws.title.lower() not in CACHE_SHEETS:
                return ws
    for ws in pool:
        if ws.title.lower() not in CACHE_SHEETS:
            return ws
    return pool[0]


def _text(v) -> str:
    return str(v).strip() if v is not None else ""


def _clean(v: str) -> str:
    return re.sub(r"[ \t\u3000]+", " ", v.replace("\r", "")).strip()


def find_header(ws: Worksheet) -> tuple[int, int, int | None, int | None] | None:
    """返回（表头行, 正文列, 目标列, 索引号列）。

    判定：该行同时含「索引号」与（程序/审计工作/是否选择）。
    正文列依次尝试：可供选择的实质性程序 > 实质性程序/实施的程序/程序 > 审计工作 > A 列。
    """
    for r in range(1, min(ws.max_row, 30) + 1):
        cells = {c: _text(ws.cell(r, c).value) for c in range(1, ws.max_column + 1)}
        joined = "".join(cells.values())
        if "索引号" not in joined:
            continue
        if not any(k in joined for k in ("程序", "审计工作", "是否选择")):
            continue
        body_col = next(
            (c for c, v in cells.items() if "可供选择的实质性程序" in v), None
        )
        for key in ("实质性程序", "实施的程序", "风险评估程序", "程序", "审计工作"):
            if body_col is not None:
                break
            body_col = next(
                (c for c, v in cells.items() if key in v and "索引号" not in v), None
            )
        index_col = next((c for c, v in cells.items() if "索引号" in v), None)
        goal_col = next((c for c, v in cells.items() if v in ("审计目标", "项目")), None)
        return r, body_col or 1, goal_col, index_col
    return None


def extract_rows(ws: Worksheet, header) -> list[dict]:
    header_row, body_col, goal_col, index_col = header
    items: list[dict] = []
    current: dict | None = None
    for r in range(header_row + 1, ws.max_row + 1):
        raw = [_text(ws.cell(r, c).value) for c in range(1, ws.max_column + 1)]
        if not any(raw):
            continue
        first = _clean(raw[0]) if raw else ""
        if any(first.startswith(k) for k in STOP_KEYWORDS):
            break
        body = _clean(_text(ws.cell(r, body_col).value))
        if not body and body_col != 1:
            body = _clean(_text(ws.cell(r, 1).value))
        if not body:
            continue
        # 索引号：指定列优先，否则全行扫描
        idx = _clean(_text(ws.cell(r, index_col).value)) if index_col else ""
        if not idx:
            for v in raw:
                vv = _clean(v)
                if not vv:
                    continue
                if INDEX_RE.match(vv) or INDEX_INLINE_RE.search(vv):
                    idx = vv
                    break
        goal = _clean(_text(ws.cell(r, goal_col).value)) if goal_col else ""
        m1, m2 = NUM_ONE.match(body), NUM_TWO.match(body)
        if m1:
            current = {
                "no": m1.group(1),
                "level": 1,
                "goal": goal,
                "text": body,
                "index": idx,
                "row": r,
                "subs": [],
            }
            items.append(current)
        elif m2 and current is not None:
            current["subs"].append(
                {"no": m2.group(1), "level": 2, "text": body, "index": idx, "row": r}
            )
        else:
            if current is None:
                current = {
                    "no": "", "level": 1, "goal": goal, "text": body,
                    "index": idx, "row": r, "subs": [],
                }
                items.append(current)
            else:
                current["subs"].append(
                    {"no": "", "level": 2, "text": body, "index": idx, "row": r}
                )
        if idx and current is not None and not current["index"]:
            current["index"] = idx
    return items


def sheet_index(ws: Worksheet) -> str:
    """工作表索引号：前 6 行「索引号」标签右侧首个非空值，或首个匹配索引号的单元格。"""
    for r in range(1, min(ws.max_row, 6) + 1):
        for c in range(1, ws.max_column + 1):
            v = _clean(_text(ws.cell(r, c).value))
            if "索引号" in v:
                for cc in range(c + 1, min(c + 4, ws.max_column) + 1):
                    nxt = _clean(_text(ws.cell(r, cc).value))
                    if nxt:
                        return nxt
    for r in range(1, min(ws.max_row, 6) + 1):
        for c in range(1, ws.max_column + 1):
            v = _clean(_text(ws.cell(r, c).value))
            if INDEX_RE.match(v):
                return v
    return ""


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    files = sorted(p for p in ROOT.rglob("*.xlsx") if p.is_file())
    result, index_map, skipped, errors = [], {}, [], []
    for path in files:
        rel = path.relative_to(ROOT).as_posix()
        stage = rel.split("/")[0]
        try:
            wb = load_workbook(path, data_only=True, read_only=False)
        except Exception as exc:  # noqa: BLE001
            errors.append({"file": rel, "error": str(exc)})
            continue
        try:
            first = pick_program_sheet(wb)
            sheets = [
                {
                    "sheet": ws.title,
                    "index": sheet_index(ws),
                    "rows": ws.max_row,
                    "title": _clean(_text(ws.cell(1, 1).value)),
                    "state": ws.sheet_state,
                }
                for ws in wb.worksheets
            ]
            index_map[rel] = sheets
            header = find_header(first)
            if header is None:
                hint = any(h in path.name for h in NON_PROGRAM_HINTS) or any(
                    h in rel for h in ("常用询证函格式汇总", "函证控制程序底稿")
                )
                skipped.append(
                    {
                        "file": rel,
                        "first_sheet": first.title,
                        "kind": "无程序表（目录/汇总/声明/函件类）" if hint else "待排查",
                        "reason": (
                            "该类底稿本身不承载审计程序条目"
                            if hint
                            else "有程序表迹象但未识别到表头，需人工复核"
                        ),
                    }
                )
                continue
            items = extract_rows(first, header)
            result.append(
                {
                    "file": rel,
                    "stage": stage,
                    "code": first.title,
                    "title": _clean(_text(first.cell(1, 1).value)),
                    "first_sheet": first.title,
                    "header_row": header[0],
                    "program_count": len(items),
                    "sub_count": sum(len(i["subs"]) for i in items),
                    "programs": items,
                }
            )
        finally:
            wb.close()

    (OUT / "procedures_raw.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    (OUT / "sheet_index.json").write_text(
        json.dumps(index_map, ensure_ascii=False, indent=1), encoding="utf-8"
    )

    total_programs = sum(r["program_count"] for r in result)
    total_subs = sum(r["sub_count"] for r in result)
    no_program = [s for s in skipped if s.get("kind", "").startswith("无程序表")]
    to_check = [s for s in skipped if s.get("kind") == "待排查"]
    lines = [
        "# 程序表提取报告",
        "",
        f"- 扫描 xlsx 文件：{len(files)} 份",
        f"- 成功提取程序表：{len(result)} 份",
        f"- 无程序表（目录/汇总/声明/函件类）：{len(no_program)} 份",
        f"- 待人工排查：{len(to_check)} 份",
        f"- 读取失败：{len(errors)} 份",
        f"- 一级程序条目合计：{total_programs}",
        f"- 二级子程序合计：{total_subs}",
        "",
        "## 待人工排查（有程序表迹象但未识别表头）",
        "",
    ]
    if to_check:
        lines += ["| 文件 | 所用工作表 | 原因 |", "|---|---|---|"]
        lines += [f"| {s['file']} | {s['first_sheet']} | {s['reason']} |" for s in to_check]
    else:
        lines.append("无")
    lines += ["", "## 无程序表的底稿（正常排除）", ""]
    if no_program:
        lines += ["| 文件 | 所用工作表 |", "|---|---|"]
        lines += [f"| {s['file']} | {s['first_sheet']} |" for s in no_program]
    else:
        lines.append("无")
    if errors:
        lines += ["", "## 读取失败", ""]
        lines += [f"- {e['file']}：{e['error']}" for e in errors]
    lines += ["", "## 各阶段程序条目数", ""]
    by_stage: dict[str, list[int]] = {}
    for r in result:
        a = by_stage.setdefault(r["stage"], [0, 0, 0])
        a[0] += 1
        a[1] += r["program_count"]
        a[2] += r["sub_count"]
    lines += ["| 阶段 | 底稿数 | 一级程序 | 二级子程序 |", "|---|---|---|---|"]
    lines += [
        f"| {k} | {v[0]} | {v[1]} | {v[2]} |" for k, v in sorted(by_stage.items())
    ]
    (OUT / "extract_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(json.dumps(
        {
            "files": len(files), "extracted": len(result), "skipped": len(skipped),
            "errors": len(errors), "programs": total_programs, "subs": total_subs,
            "out": str(OUT),
        },
        ensure_ascii=False,
    ))
    return 0


if __name__ == "__main__":
    sys.exit(main())
