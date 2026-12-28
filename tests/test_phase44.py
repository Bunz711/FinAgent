from evals.evidence import linked_sample
from src.application.planner import Plan, execute
from src.output.report_generator import render_markdown_report


def test_templates():
    wm = linked_sample("600519", 2024)

    def render(plan, steps=6):
        wm.metadata.research = execute(plan, wm, "600519", "2024", steps=steps)
        return render_markdown_report(wm)

    single = render(Plan("facts", ("cash_cover",)))
    assert "财务简答" in single and "1.07 倍" in single and "#page=5" in single
    topic = render(Plan("facts", ("net_profit", "cash_cover")), 2)
    assert "专题" in topic and "862.28" in topic and "预算" in topic and "1.07" not in topic
    assert "未通过" in render(Plan("decline", reason="invalid_plan"))
    assert "分析报告" in render(Plan("report"))
