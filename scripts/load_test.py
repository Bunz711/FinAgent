#!/usr/bin/env python
"""
FinAgent Web 并发压测脚本 — HTTP SSE 层

对 /api/analyze 并发发起 SSE 请求，统计吞吐、延迟分位、成功率与错误分类。

快速开始:
    # 1) 配置 .env（LLM API key）并启动服务
    python -m src.main --ui
    # 2) 压测（默认打本地服务，10 并发共 50 请求）
    python scripts/load_test.py --concurrency 10 --requests 50
    # 3) 持续时长模式 + 导出结果
    python scripts/load_test.py --duration 60 --concurrency 20 --stocks 600519,000858,300750 --export result.json
    # 4) 验证限流：服务端 MAX_CONCURRENT_ANALYSES 调小后，观察 rejected(limit)
    # 5) 混入取消场景：10% 请求在收到 job_id 后立即 /api/stop
    python scripts/load_test.py --concurrency 10 --requests 40 --cancel-prob 0.1

无 API key 时（未配置 .env）服务端会快速返回 analysis_error（config 错误），
脚本仍可验证 HTTP 并发处理与 SSE 框架；真实分析路径需配置 key。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

import httpx

# 与服务端 MAX_STREAM_SECONDS 默认值一致（600s）
DEFAULT_STREAM_TIMEOUT = 600
# 单请求压测超时（脚本侧兜底，通常小于服务端看门狗）
DEFAULT_REQUEST_TIMEOUT = 120


# ═══════════════════════════════════════════════════════════════════
# 单请求执行
# ═══════════════════════════════════════════════════════════════════

async def analyze_one(
    client: httpx.AsyncClient,
    url: str,
    stock: str,
    timeout: float,
    cancel_prob: float,
) -> dict:
    """发一个 /api/analyze SSE 请求并记录完整结果（永不抛异常）。"""
    outcome = {
        "stock": stock,
        "http_status": None,
        "first_event": None,
        "events": 0,
        "status": "unknown",       # success | error | conn_error | http_error
        "error_type": "",          # config | limit | invalid_stock | timeout | other
        "error_msg": "",
        "report_data": False,
        "cancelled": False,
        "duration_ms": None,
    }
    t0 = time.perf_counter()
    try:
        async with client.stream(
            "GET", f"{url}/api/analyze",
            params={"stock": stock}, timeout=timeout,
        ) as resp:
            outcome["http_status"] = resp.status_code
            current_event = None
            job_id = None

            async for line in resp.aiter_lines():
                if line.startswith("event:"):
                    current_event = line[6:].strip()
                    if outcome["first_event"] is None:
                        outcome["first_event"] = current_event
                    outcome["events"] += 1

                elif line.startswith("data:"):
                    raw = line[5:].strip()
                    if current_event == "job_id":
                        try:
                            job_id = json.loads(raw).get("job_id")
                        except Exception:
                            pass
                    elif current_event == "report_data":
                        outcome["report_data"] = True
                        outcome["status"] = "success"
                    elif current_event == "analysis_error":
                        try:
                            outcome["error_msg"] = json.loads(raw).get("message", "")
                        except Exception:
                            outcome["error_msg"] = raw[:200]
                        outcome["status"] = "error"

                # 混入取消场景：收到 job_id 后按概率立即停止
                if job_id and cancel_prob > 0 and not outcome["cancelled"]:
                    if random.random() < cancel_prob:
                        try:
                            await client.get(
                                f"{url}/api/stop", params={"job_id": job_id})
                        except Exception:
                            pass
                        outcome["cancelled"] = True

            if outcome["http_status"] != 200 and outcome["status"] != "success":
                outcome["status"] = "http_error"

    except (httpx.TimeoutException, httpx.ConnectError,
            httpx.ReadError, httpx.RemoteProtocolError) as e:
        outcome["status"] = "conn_error"
        outcome["error_msg"] = f"{type(e).__name__}: {e}"
    except Exception as e:  # 兜底，单请求失败不影响整体压测
        outcome["status"] = "conn_error"
        outcome["error_msg"] = f"{type(e).__name__}: {e}"

    outcome["duration_ms"] = round((time.perf_counter() - t0) * 1000, 1)

    # 错误细分（error 分类）
    if outcome["status"] == "error":
        msg = outcome["error_msg"]
        if "并发分析数已达上限" in msg:
            outcome["error_type"] = "limit"
        elif "配置 LLM_A_API_KEY" in msg or "API Token" in msg:
            outcome["error_type"] = "config"
        elif "格式错误" in msg or "不符合 A 股编码规则" in msg:
            outcome["error_type"] = "invalid_stock"
        elif "超时" in msg:
            outcome["error_type"] = "timeout"
        elif "股票代码" in msg:
            outcome["error_type"] = "bad_stock"
        else:
            outcome["error_type"] = "other"
    return outcome


# ═══════════════════════════════════════════════════════════════════
# 并发调度
# ═══════════════════════════════════════════════════════════════════

async def run_benchmark(
    url: str,
    concurrency: int,
    stocks: list[str],
    total_requests: int | None,
    duration: float | None,
    timeout: float,
    cancel_prob: float,
) -> tuple[list[dict], float]:
    """按信号量限流并发发请求；--requests 或 --duration 二选一控制总量。"""
    sem = asyncio.Semaphore(concurrency)
    results: list[dict] = []
    t_start = time.perf_counter()
    submitted = 0
    tasks: set[asyncio.Task] = set()

    async with httpx.AsyncClient(
        base_url=url, timeout=timeout,
        limits=httpx.Limits(max_connections=concurrency * 4, max_keepalive_connections=concurrency),
    ) as client:

        async def launch(stock: str):
            async with sem:
                results.append(await analyze_one(client, url, stock, timeout, cancel_prob))

        while True:
            # 时长模式：时间到即收尾
            if duration is not None and time.perf_counter() - t_start >= duration:
                break
            # 请求数模式：提交够数即收尾
            if total_requests is not None and submitted >= total_requests:
                break
            # 回收已完成任务，保持并发水位
            tasks = {t for t in tasks if not t.done()}
            if len(tasks) >= concurrency:
                await asyncio.sleep(0.01)
                continue
            stock = random.choice(stocks)
            tasks.add(asyncio.create_task(launch(stock)))
            submitted += 1

        if tasks:
            await asyncio.gather(*tasks)

    elapsed = time.perf_counter() - t_start
    return results, elapsed


# ═══════════════════════════════════════════════════════════════════
# 统计
# ═══════════════════════════════════════════════════════════════════

def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    values = sorted(values)
    idx = min(len(values) - 1, int(len(values) * p))
    return values[idx]


def summarize(results: list[dict], elapsed: float) -> dict:
    total = len(results)
    counts = Counter(r["status"] for r in results)
    err_types = Counter(r["error_type"] for r in results if r["status"] == "error")

    durations_all = [r["duration_ms"] for r in results if r["duration_ms"] is not None]
    durations_ok = [r["duration_ms"] for r in results
                    if r["status"] == "success" and r["duration_ms"] is not None]

    summary = {
        "total": total,
        "elapsed_sec": round(elapsed, 2),
        "qps": round(total / elapsed, 2) if elapsed > 0 else 0,
        "concurrency": 0,  # 由调用方回填
        "status_counts": dict(counts),
        "error_types": dict(err_types),
        "cancelled": sum(1 for r in results if r["cancelled"]),
        "success_rate": round(counts.get("success", 0) / total, 4) if total else 0,
        "latency_ms_all": {
            "p50": round(_percentile(durations_all, 0.50), 1),
            "p90": round(_percentile(durations_all, 0.90), 1),
            "p95": round(_percentile(durations_all, 0.95), 1),
            "p99": round(_percentile(durations_all, 0.99), 1),
            "max": round(max(durations_all), 1) if durations_all else 0,
        },
        "latency_ms_success": {
            "p50": round(_percentile(durations_ok, 0.50), 1),
            "p90": round(_percentile(durations_ok, 0.90), 1),
            "p95": round(_percentile(durations_ok, 0.95), 1),
            "p99": round(_percentile(durations_ok, 0.99), 1),
            "max": round(max(durations_ok), 1) if durations_ok else 0,
        },
    }
    return summary


def print_report(summary: dict) -> None:
    s = summary
    print("\n" + "=" * 56)
    print("  FinAgent 并发压测结果")
    print("=" * 56)
    print(f"  总请求: {s['total']}   并发: {s['concurrency']}   "
          f"耗时: {s['elapsed_sec']}s   QPS: {s['qps']}")
    print(f"  成功: {s['status_counts'].get('success', 0)}   "
          f"错误: {s['status_counts'].get('error', 0)}   "
          f"连接异常: {s['status_counts'].get('conn_error', 0)}   "
          f"HTTP 异常: {s['status_counts'].get('http_error', 0)}")
    if s["cancelled"]:
        print(f"  混入取消: {s['cancelled']}")
    if s["error_types"]:
        print(f"  错误细分: {s['error_types']}")
    print(f"  成功率: {s['success_rate'] * 100:.1f}%")
    print(f"  延迟(全部)   P50={s['latency_ms_all']['p50']}ms  "
          f"P90={s['latency_ms_all']['p90']}ms  P95={s['latency_ms_all']['p95']}ms  "
          f"P99={s['latency_ms_all']['p99']}ms  max={s['latency_ms_all']['max']}ms")
    if s["latency_ms_success"]["p50"] or s["status_counts"].get("success"):
        print(f"  延迟(成功)   P50={s['latency_ms_success']['p50']}ms  "
              f"P90={s['latency_ms_success']['p90']}ms  P95={s['latency_ms_success']['p95']}ms  "
              f"P99={s['latency_ms_success']['p99']}ms  max={s['latency_ms_success']['max']}ms")
    print("=" * 56)


def export_results(summary: dict, results: list[dict], path: str) -> None:
    out = Path(path)
    if out.suffix.lower() == ".csv":
        with open(out, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(results[0].keys()) if results else ["stock"])
            writer.writeheader()
            writer.writerows(results)
    else:
        out.write_text(json.dumps(
            {"summary": summary, "requests": results}, ensure_ascii=False, indent=2),
            encoding="utf-8")
    print(f"结果已导出: {out.resolve()}")


# ═══════════════════════════════════════════════════════════════════
# Main
# ═══════════════════════════════════════════════════════════════════

def main() -> int:
    parser = argparse.ArgumentParser(
        description="FinAgent Web 并发压测（HTTP SSE /api/analyze）")
    parser.add_argument("--url", default="http://127.0.0.1:8899",
                        help="服务地址（默认 http://127.0.0.1:8899）")
    parser.add_argument("--concurrency", type=int, default=5,
                        help="并发请求数（默认 5）")
    parser.add_argument("--requests", type=int, default=None,
                        help="总请求数（与 --duration 二选一；默认 20）")
    parser.add_argument("--duration", type=float, default=None,
                        help="压测持续秒数（与 --requests 二选一）")
    parser.add_argument("--stocks", type=str, default="600519",
                        help="股票池，逗号分隔（默认 600519）")
    parser.add_argument("--timeout", type=float, default=DEFAULT_REQUEST_TIMEOUT,
                        help=f"单请求超时秒数（默认 {DEFAULT_REQUEST_TIMEOUT}）")
    parser.add_argument("--cancel-prob", type=float, default=0.0,
                        help="0-1：收到 job_id 后随机发起 /api/stop 的概率（模拟取消混入）")
    parser.add_argument("--export", type=str, default=None,
                        help="导出结果到 JSON 或 CSV 文件")
    args = parser.parse_args()

    if args.requests is None and args.duration is None:
        args.requests = 20
    if args.concurrency < 1 or (args.requests or 1) < 1:
        print("错误: --concurrency 与 --requests 必须 >= 1")
        return 1
    if not 0.0 <= args.cancel_prob <= 1.0:
        print("错误: --cancel-prob 必须在 0-1 之间")
        return 1

    stocks = [s.strip() for s in args.stocks.split(",") if s.strip()]
    if not stocks:
        print("错误: --stocks 不能为空")
        return 1

    print(f"压测目标: {args.url}/api/analyze")
    print(f"并发={args.concurrency}  请求数={args.requests or '时长驱动'}"
          f"{f'  时长={args.duration}s' if args.duration else ''}"
          f"  股票池={stocks}  取消概率={args.cancel_prob}")
    print("开始压测...")

    try:
        results, elapsed = asyncio.run(run_benchmark(
            url=args.url,
            concurrency=args.concurrency,
            stocks=stocks,
            total_requests=args.requests,
            duration=args.duration,
            timeout=args.timeout,
            cancel_prob=args.cancel_prob,
        ))
    except KeyboardInterrupt:
        print("\n已中断")
        return 130

    summary = summarize(results, elapsed)
    summary["concurrency"] = args.concurrency
    print_report(summary)

    if args.export:
        export_results(summary, results, args.export)
    return 0


if __name__ == "__main__":
    sys.exit(main())
