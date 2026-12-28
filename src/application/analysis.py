"""One synchronous analysis, usable by a CLI, a local thread or a queue worker."""
from dataclasses import dataclass
from threading import Event
from typing import Callable, Protocol

from src.application.history import History, configured_history, persist
from src.models.analysis_context import AnalysisConfig
from src.models.working_memory import WorkingMemory


@dataclass(frozen=True)
class AnalysisRequest:
    stock_code: str | None = None
    pdf_path: str | None = None
    year: str | None = None
    question: str | None = None

    def __post_init__(self):
        if self.question is not None and (not self.stock_code or not self.question.strip() or len(self.question) > 500):
            raise ValueError("研究问题需要股票代码和 1 至 500 字问题")
        if not self.stock_code and not self.pdf_path:
            raise ValueError("必须提供股票代码或 PDF 文件")
        if self.stock_code:
            code = self.stock_code
            if not code.isascii() or not code.isdigit() or len(code) != 6:
                raise ValueError(f"股票代码格式错误: '{code}'，应为 6 位数字，如 600519")

    def validate_single_stock(self) -> None:
        """Keep the original Web and single-stock CLI prefix policy."""
        if self.stock_code and self.stock_code[0] not in "036":
            raise ValueError(f"股票代码 '{self.stock_code}' 不符合 A 股编码规则（需以 0/3/6 开头）")


class AnalysisEngine(Protocol):
    def __call__(self, *, config: AnalysisConfig, stock_code: str | None,
                 pdf_path: str | None, year: str | None) -> WorkingMemory: ...


def execute_analysis(
    request: AnalysisRequest,
    *,
    streaming: bool = False,
    on_event: Callable | None = None,
    cancel: Event | None = None,
    history: History | None = None,
    engine: AnalysisEngine | None = None,
) -> WorkingMemory:
    store = configured_history() if history is None else history
    from src.settings import accounts_enabled
    budget = None
    if accounts_enabled():
        from src.storage.model_limits import ModelBudget
        from src.storage.postgres import PostgresHistory
        if not isinstance(store, PostgresHistory):
            raise ValueError("Account analysis requires scoped PostgreSQL storage")
        budget = ModelBudget(store.engine, store.owner)
    wm = run_analysis(request, streaming=streaming, on_event=on_event, cancel=cancel,
                      engine=engine, budget=budget)
    try:
        persist(wm, store, bool(cancel and cancel.is_set()))
    except Exception as exc:
        raise RuntimeError("分析历史保存失败，请检查数据库连接和迁移状态") from exc
    return wm


def run_analysis(
    request: AnalysisRequest, *, streaming: bool = False, on_event: Callable | None = None,
    cancel: Event | None = None, engine: AnalysisEngine | None = None, budget=None,
) -> WorkingMemory:
    """Compute only. The caller owns the transaction that publishes the result."""
    if engine is None:
        from src.graph import analyze_with_langgraph
        engine = analyze_with_langgraph
    config = AnalysisConfig(question=request.question, streaming_enabled=streaming, stream_callback=on_event,
                            cancel_event=cancel, local_history=False, model_budget=budget)
    return engine(config=config, stock_code=request.stock_code, pdf_path=request.pdf_path,
                  year=request.year or None)
