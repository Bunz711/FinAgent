from types import SimpleNamespace
from collections import Counter

from langchain_core.messages import AIMessage, AIMessageChunk

from evals.annual import questions
from src.graph.agents import _invoke_llm_streaming
from src.models.analysis_context import AnalysisConfig
from src.utils.tracer import PipelineTracer


def test_count_once_including_cache_and_reasoning():
    tracer = PipelineTracer()
    msg = AIMessage(content="ok", usage_metadata={
        "input_tokens": 101, "output_tokens": 30, "total_tokens": 131,
        "input_token_details": {"cache_read": 55}, "output_token_details": {"reasoning": 10}},
        response_metadata={"token_usage": {"prompt_tokens": 101, "completion_tokens": 30}})
    with tracer.trace_llm("a") as ctx:
        ctx.record_usage(msg)
    assert tracer.total_tokens() == 131
    assert ctx.span.metadata["cached_tokens"] == 55
    assert ctx.span.metadata["reasoning_tokens"] == 10
    assert not tracer.missing_usage()


def test_stream_no_character_estimate():
    trace = PipelineTracer()
    llm = SimpleNamespace(stream=lambda _: [AIMessageChunk(content="很多中文字符")])
    with trace.trace_llm("a") as ctx:
        ctx.record_usage(_invoke_llm_streaming(AnalysisConfig(), llm, []))
    assert trace.missing_usage() == 1 and trace.total_tokens() == 0


def test_raw_usage_and_retry():
    trace = PipelineTracer()
    for n in (3, 5):
        with trace.trace_llm("a") as ctx:
            ctx.record_usage(AIMessage(content="ok", response_metadata={
                "token_usage": {"prompt_tokens": n, "completion_tokens": 2}}))
    assert trace.llm_calls() == 2 and trace.total_tokens() == 12
    assert not trace.missing_usage()


def test_question_distribution():
    qs = questions()
    assert Counter(q["type"] for q in qs) == dict(enumerate([10,10,8,8,8,6,6,4],1))
    assert len(set(q["id"] for q in qs)) == 60
