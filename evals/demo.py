"""Rebuild the bilingual, self-contained demo from audited annual snapshots."""
import json
from pathlib import Path

from evals.evidence import KEYS, linked_sample
from src.application.planner import Plan, execute

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "docs" / "demo.html"


def build():
    samples = []
    for code, year in KEYS:
        wm = linked_sample(code, year)
        plan = Plan("facts", ("revenue", "revenue_yoy", "net_profit", "cash_cover", "pe"))
        result = execute(plan, wm, code, str(year))
        values = {item["goal"]: item.get("value") for item in result["answers"]}
        doc = result["evidence"]["revenue"]["document"]
        samples.append(dict(code=code, year=year, company=wm.extracted_data.company_name,
                            page=doc["page"], url=doc["url"], steps=len(result["trace"]), **values))
    data = json.dumps(samples, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    template = Path(__file__).with_name("demo.template.html").read_text()
    return template.replace("/*SAMPLES*/", data)


if __name__ == "__main__":
    TARGET.write_text(build(), encoding="utf-8")
