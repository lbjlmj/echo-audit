"""程序条目 → 工作表映射 + 可自动化筛选。

输入：docs/procedure-mapping/data/procedures_raw.json、sheet_index.json
输出：docs/procedure-mapping/data/program_mapping.json
      docs/procedure-mapping/data/program_classification.json
      docs/procedure-mapping/程序映射清单.md
      docs/procedure-mapping/可自动化筛选清单.md

筛选规则（可复核、可推翻）：
- 阻断词：需外部证据/现场执行/职业判断，命中即不可全自动；
- 自动化词：规则可计算且数据来自科目余额表/序时账/明细账；
- 判定：命中自动化词且无阻断 → 可嵌入；两者都命中 → 部分可嵌入（需现场证据补齐）；
  仅阻断 → 不可嵌入；两者皆无 → 待评估。
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

DATA = Path(__file__).resolve().parents[3] / "docs" / "procedure-mapping" / "data"
DOCS = DATA.parent

# 需要现场证据、外部原件或职业判断的表述
BLOCK_WORDS = (
    "监盘", "盘点", "观察", "询问", "访谈", "沟通", "函证", "回函", "发函",
    "律师", "声明", "签署", "取得原件", "检查原", "检查合同", "检查发票",
    "检查法律", "法律性文件", "合理性", "职业判断", "舞弊", "管理层答复",
    "现场", "实地", "拍照", "访谈记录", "评估其", "判断", "专门核查",
    "穿行测试", "控制测试", "了解", "评价设计", "评价执行",
)
# 规则明确、可由账表数据直接计算的表述
AUTO_WORDS = (
    "编制", "复核加计", "加计", "核对", "相符", "与总账", "与报表", "报表数",
    "明细账合计", "借贷平衡", "试算平衡", "期初", "期末", "勾稽", "滚动",
    "计算", "测算", "比较", "波动", "变动", "趋势", "结构", "占比", "比例",
    "账龄", "汇总", "分类", "筛选", "负余额", "异常余额", "余额", "发生额",
    "截止", "归属期", "重分类", "合计", "加总", "对比", "差异分析", "构成",
)
INDEX_TOKEN = re.compile(r"\d{4}(?:[-－—]\d+)*")

# 程序无索引号时，按正文业务动作匹配同工作簿工作表（仅同文件内，不跨底稿推定）
KEYWORD_SHEETS = (
    ("监盘", ("监盘",)), ("盘点", ("盘点",)), ("函证", ("函证", "发函", "回函")),
    ("发函", ("发函",)), ("回函", ("回函",)), ("截止", ("截止",)),
    ("抽查", ("抽查",)), ("账龄", ("账龄",)), ("计价", ("计价",)),
    ("倒轧", ("倒轧",)), ("成本", ("成本",)), ("分析", ("分析",)),
    ("审定", ("审定",)), ("明细表", ("明细",)), ("调节", ("调节",)),
    ("替代", ("替代",)), ("汇总", ("汇总",)), ("核对", ("核对", "检查")),
)


def norm_idx(text: str) -> list[str]:
    return [re.sub(r"[－—]", "-", m) for m in INDEX_TOKEN.findall(text or "")]


def classify(text: str) -> tuple[str, list[str], list[str]]:
    blocks = [w for w in BLOCK_WORDS if w in text]
    autos = [w for w in AUTO_WORDS if w in text]
    if autos and not blocks:
        verdict = "可嵌入"
    elif autos and blocks:
        verdict = "部分可嵌入"
    elif blocks and not autos:
        verdict = "不可嵌入"
    else:
        verdict = "待评估"
    return verdict, autos, blocks


def main() -> None:
    procedures = json.loads((DATA / "procedures_raw.json").read_text(encoding="utf-8"))
    sheet_index = json.loads((DATA / "sheet_index.json").read_text(encoding="utf-8"))

    mapping_rows, class_rows = [], []
    counter: Counter = Counter()
    for doc in procedures:
        idx_map = {
            s["index"].replace(" ", ""): s["sheet"] for s in sheet_index.get(doc["file"], [])
        }
        for item in doc["programs"]:
            targets: list[str] = []
            status = "未映射"
            for token in norm_idx(item["index"]):
                hit = idx_map.get(token.replace(" ", ""))
                if hit and hit not in targets:
                    targets.append(hit)
            if targets:
                status = "精确映射"
            elif norm_idx(item["index"]):
                status = "跨文件引用"  # 索引号指向本工作簿之外的表
            if not targets:
                for kw, sheet_kws in KEYWORD_SHEETS:
                    if kw not in item["text"]:
                        continue
                    cand = [
                        s["sheet"]
                        for s in sheet_index.get(doc["file"], [])
                        if s["state"] == "visible"
                        and "程序表" not in s["sheet"]
                        and any(k in s["sheet"] for k in sheet_kws)
                    ]
                    if cand:
                        targets = cand[:2]
                        status = "关键词映射"
                        break
            if not targets:
                targets = [
                    s["sheet"]
                    for s in sheet_index.get(doc["file"], [])
                    if s["state"] == "visible" and "程序表" not in s["sheet"]
                ]
                status = "同底稿（未指向具体表）"
            goal = item.get("goal") or ""
            verdict, autos, blocks = classify(item["text"])
            counter[verdict] += 1
            mapping_rows.append(
                {
                    "file": doc["file"],
                    "sheet": doc["first_sheet"],
                    "no": item["no"],
                    "goal": goal,
                    "text": item["text"],
                    "index_raw": item["index"],
                    "mapped_sheets": targets,
                    "map_status": status,
                    "mapped": status in ("精确映射", "关键词映射"),
                }
            )
            class_rows.append(
                {
                    "file": doc["file"],
                    "sheet": doc["first_sheet"],
                    "no": item["no"],
                    "goal": goal,
                    "text": item["text"],
                    "verdict": verdict,
                    "auto_words": autos,
                    "block_words": blocks,
                }
            )

    (DATA / "program_mapping.json").write_text(
        json.dumps(mapping_rows, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    (DATA / "program_classification.json").write_text(
        json.dumps(class_rows, ensure_ascii=False, indent=1), encoding="utf-8"
    )

    # ---- 映射清单（按底稿分组） ----
    lines = [
        "# 程序 → 工作表映射清单",
        "",
        f"来源：`data/procedures_raw.json`（{len(procedures)} 份底稿、{len(mapping_rows)} 条程序）",
        "映射口径：① 程序索引号精确匹配工作表索引号；② 无索引号时按正文动作关键词匹配同工作簿工作表；",
        "③ 仍无匹配时归入「同底稿」并列出该底稿全部工作表，不虚构指向；索引号指向本簿外表的标「跨文件引用」。",
        "",
        "| 底稿 | 程序号 | 审计目标 | 程序摘要 | 索引号 | 映射工作表 | 状态 |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in mapping_rows:
        text = row["text"].replace("\n", " ").replace("|", "／")[:70]
        lines.append(
            f"| {Path(row['file']).stem} | {row['no'] or '-'} | {row['goal'] or '-'} | "
            f"{text} | {row['index_raw'].replace(chr(10), '、') or '-'} | "
            f"{'、'.join(row['mapped_sheets']) or '-'} | "
            f"{row['map_status']} |"
        )
    (DOCS / "程序映射清单.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # ---- 可自动化筛选清单 ----
    order = ("可嵌入", "部分可嵌入", "不可嵌入", "待评估")
    lines = [
        "# 可自动化程序筛选清单",
        "",
        "## 筛选标准",
        "",
        "**可嵌入**：程序规则明确，且输入数据可由科目余额表、序时账、往来/存货明细等平台已有数据直接取得，",
        "输出为可复算的金额或差异，不需人工主观判断。",
        "",
        "**部分可嵌入**：数据部分可自动计算，但结论仍需现场证据（如监盘结果、回函、原始凭证）。",
        "平台可生成待检清单与测算底稿，不能替代执行。",
        "",
        "**不可嵌入**：依赖询问、观察、函证回函、原件检查或职业判断。",
        "",
        "**待评估**：文本未命中规则词，需人工确认。",
        "",
        f"## 统计（共 {len(class_rows)} 条）",
        "",
        "| 判定 | 数量 | 占比 |",
        "|---|---|---|",
    ]
    for k in order:
        v = counter.get(k, 0)
        lines.append(f"| {k} | {v} | {v / len(class_rows) * 100:.1f}% |")
    lines += ["", "## 明细", ""]
    for k in order:
        subset = [r for r in class_rows if r["verdict"] == k]
        lines += [f"### {k}（{len(subset)} 条）", ""]
        if not subset:
            lines += ["无", ""]
            continue
        lines += ["| 底稿 | 程序号 | 程序摘要 | 命中自动化规则 | 阻断因素 |", "|---|---|---|---|---|"]
        for r in subset:
            lines.append(
                f"| {Path(r['file']).stem} | {r['no'] or '-'} | "
                f"{r['text'].replace(chr(10), ' ').replace('|', '／')[:80]} | "
                f"{'、'.join(r['auto_words'][:6]) or '-'} | "
                f"{'、'.join(r['block_words'][:6]) or '-'} |"
            )
        lines.append("")
    (DOCS / "可自动化筛选清单.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(json.dumps(
        {"programs": len(class_rows), "verdicts": dict(counter),
         "mapped": sum(1 for r in mapping_rows if r["mapped"])},
        ensure_ascii=False,
    ))


if __name__ == "__main__":
    main()
