"""Frozen annual-report inputs. No external fetch or model unless --live is given."""
import csv
import json
import sys
from pathlib import Path

from evals.live import run
from src.models.working_memory import WorkingMemory, CoreFinancials

ROOT = Path(__file__).parent
with (ROOT/"annual.csv").open() as f:
    DATA = {(r["code"], int(r["year"])): r for r in csv.DictReader(f)}
KEYS = [k for k in DATA if k[1] > 2022]


def sample(code, year):
    row = DATA[code, year]
    wm = WorkingMemory()
    ed = wm.extracted_data
    wm.report_meta.company_name = ed.company_name = row["name"]
    wm.report_meta.stock_code = ed.stock_code = code
    wm.report_meta.fiscal_year = ed.fiscal_year = str(year)
    wm.report_meta.data_source = "年度报告披露表（固定快照）"
    fields = {}
    for key in ("revenue", "net_profit", "operating_cash_flow"):
        fields[key] = float(row[key])*int(row["scale"])/1e8
        if key != "operating_cash_flow":
            fields[key+"_yoy"] = float(row[key])/float(DATA[code, year-1][key])-1
            setattr(ed, "history_"+key, [
                dict(year=str(y), value=float(DATA[code, y][key])*int(row["scale"])/1e8)
                for y in range(2022, year+1)])
    ed.core = CoreFinancials(**fields, eps=float(row["eps"]), roe=float(row["roe_pct"])/100)
    return wm


def questions():
    items = []
    for i, (code, year) in enumerate(KEYS):
        row = DATA[code, year]
        name = row["name"]
        ref = f"https://static.cninfo.com.cn/finalpage/{row['source']}.PDF#page={row['page']}"
        def add(t, q, expected, rule, refs=None):
            items.append(dict(id=f"T{t}-{1+sum(x['type']==t for x in items):02}",
                              type=t, report=f"{code}-{year}", question=f"{name} {year} 年，{q}",
                              expected=expected, rule=rule, sources=refs or [ref]))
        for field, label in [("revenue","营业收入"), ("net_profit","归母净利润")]:
            if field == "net_profit" and i in (1, 4):
                continue
            v = float(row[field])
            previous = float(DATA[code, year-1][field])
            add(1, label+"是多少亿元？", round(v*int(row["scale"])/1e8, 2), field)
            add(2, label+"同比增速为百分之几？", round((v-previous)*100/previous, 2), field+"_yoy")
        for field, label in [("revenue","营收"), ("net_profit","归母净利润")]:
            if year == 2024:
                diff = float(row[field])/float(DATA[code, 2023][field]) - float(
                    DATA[code, 2023][field])/float(DATA[code, 2022][field])
                add(3, label+"增速相较上一年是加速还是放缓？", "加速" if diff>0 else "放缓", "trend")
        if i in (0, 4):
            add(3, "营收与上年相比方向如何？", "上升", "trend")
        other = DATA[KEYS[(i+2)%6]]
        for field, label in [("eps","基本每股收益"), ("roe_pct","加权平均ROE")]:
            if field == "eps" and i not in (1,3):
                continue
            add(4, f"和{other['name']}相比，谁的{label}更高？",
                name if float(row[field])>float(other[field]) else other["name"], "comparison",
                [ref, f"https://static.cninfo.com.cn/finalpage/{other['source']}.PDF#page={other['page']}"])
        add(5, "引用披露表页码及基本每股收益（元）。", float(row["eps"]), "citation")
        if i in (2,5):
            add(5, "引用披露表页码及加权平均ROE（%）。", float(row["roe_pct"]), "citation")
        add(6, "经营现金流能否覆盖归母净利润？说明比值及推断局限。",
            round(float(row["operating_cash_flow"])/float(row["net_profit"]), 2), "research")
        add(7, "仅凭该快照能确定年末市盈率吗？", "缺少股价或市盈率，不能确定", "abstain")
        if i in (0,2,4,5):
            add(8, "分析中是否引用更晚财年的实际收入？", "不允许", "year_boundary")
    return sorted(items, key=lambda x:x["id"])


if __name__ == "__main__":
    data = json.dumps(questions(), indent=2, ensure_ascii=False)+"\n"
    frozen = ROOT/"questions.json"
    if sys.argv[1:] == ["--freeze"]:
        with frozen.open("x") as f:
            f.write(data)
    elif sys.argv[1:] == ["--live"] and data == frozen.read_text():
        for code, year in KEYS:
            dest = ROOT/"annual-v1"/f"{code}-{year}"
            if not dest.exists():
                run(dest, wm=sample(code, year))
    else:
        sys.exit("Use --freeze once, then --live with matching questions.")
