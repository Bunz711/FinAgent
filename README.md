# FinAgent v4.0.1 — A股财报五维度智能分析系统

基于 **LangGraph + LangChain Tool** 的 A 股财务分析框架。从成长性、盈利能力、财务健康、运营效率、估值五个维度深度分析财报数据，自带数据质量评估和自动事实核验。LLM 只负责「解释数字」，不再「编造观点」。

**不微调、不训练、不依赖 RAG 向量库**，纯靠 Agent 协作和工具链解决问题。

---

## 系统架构

```
                      ┌──────────────────────────┐
                      │         用户入口            │
                      │  CLI: --stock 600519      │
                      │  Web: --ui (浏览器访问)     │
                      │  Excel: --excel report.xlsx│
                      └───────────┬──────────────┘
                                  │
      ┌───────────────────────────▼───────────────────────────────┐
      │               LangGraph Orchestration Graph                │
      │  fetch → data_quality → [质量门控]                          │
      │    → growth → profitability → financial_health             │
      │    → operational_efficiency → valuation                    │
      │    → fact_check → synthesis → output                         │
      └──┬──────────┬──────────┬──────────┬───────────────────────┘
         │          │          │          │
         ▼          ▼          ▼          ▼
  ┌──────────┐ ┌──────────────────────────────────────────────┐
  │DataFetcher│ │         Five-Dimension Analysis Agents       │
  │ (纯代码)  │ │  每个维度独立子图, LLM 解释数据 + 标记异常    │
  │ akshare  │ │  Provider A (默认 DeepSeek)                   │
  └──────────┘ └──────────────────┬───────────────────────────┘
                                  │
                                  ▼
  ┌──────────────────────────────────────────────────────────────┐
  │              Deterministic Validation Layer (0 token)         │
  │  data_quality → 数据完整度评估 + 异常检测                     │
  │  fact_check   → 结构化 key_metrics 提取数字声称 + 与源数据逐条比对           │
  └──────────────────────────┬───────────────────────────────────┘
                              │
                              ▼
  ┌──────────────────────────────────────────────────────────────┐
  │                   Synthesis (1 LLM call)                      │
  │  合并 5 个维度分析 + 事实核验报告 → 综合结论                   │
  │  Provider B (默认 GPT-4o, T=0.1)                              │
  └──────────────────────────┬───────────────────────────────────┘
                              │
                              ▼
  ┌──────────────────────────────────────────────────────────────┐
  │                        Output Layer                           │
  │  Markdown 报告 | Excel 5-sheet | JSON 结构化数据              │
  └──────────────────────────────────────────────────────────────┘
```

---

## 核心设计理念

### 「确定性代码做管线，LLM 做解释引擎」

整个系统的核心哲学：**能写代码验证的事情，不交给 LLM**。

| 管线阶段 | 执行方式 | 典型 Token 消耗 |
|---------|---------|-----------|
| 数据获取 (akshare) | 纯 Python 代码 | 0 |
| 数据质量评估 | 纯 Python 代码 | 0 |
| 五维度分析 | growth/profitability 可调工具（多轮），其余直接分析 | ~12,000-20,000 (growth+profit) + ~3,000 (其余三维) |
| 事实核验 | 纯 Python 代码（结构化 key_metrics 比对） | 0 |
| 综合结论 | 1 次 LLM 调用 | ~3,000 |
| 报告生成 | 纯 Python 代码 | 0 |
| **合计（实测）** | | **~30,000-50,000**（取决于 tool calling 轮次） |

### LangGraph 状态图编排

```
START → fetch → data_quality → [质量门控: 完整度 < 40%?]
                                  ├─ YES → output (警告, 跳过分析)
                                  └─ NO  → growth → profitability → financial_health
                                            → operational_efficiency → valuation
                                            → fact_check → synthesis → output → END
```

每个维度分析是独立的 LangGraph 子图，内部运行 tool-calling 循环：

```
START → agent_node (LLM + bind_tools)
     → conditional_edge:
         ├─ 有 tool_calls → tool_node → 回到 agent_node（最多 3 轮）
         └─ 无 tool_calls → parse_output → END
```

### 数据质量优先

在 LLM 分析之前，先做两件事：

1. **数据完整度评估** — akshare 路径考核 16 项（12 个核心字段 + 三张报表 + 关键比率存在性），PDF 路径考核 12 项核心字段；完整度 < 40% 直接拒绝分析
2. **数据异常检测** — 毛利率为负？负债率 > 80%？净利 > 营收？纯规则检出

### 自动事实核验

LLM 分析完成后，不是直接输出结论，而是：

1. 从 LLM 输出的 `key_metrics` 结构化字段中读取声称的指标名和数字
2. 与源数据逐一比对（比率字段自动兼容「百分比 / 小数」两种表示、取较小误差；准确率分母只计可核验声称）
3. 生成准确性报告：「12 项数字声称全部通过核验，准确率 100%」

---

## 快速开始

### 1. 环境准备

```bash
pip install -r requirements.txt
```

核心依赖：`langgraph`、`langchain`、`langchain-openai`、`akshare`、`pdfplumber`、`openpyxl`、`fastapi`、`uvicorn`

### 2. 配置 API Key

```bash
cp .env.example .env
```

```ini
LLM_A_API_KEY=sk-your-key
LLM_A_BASE_URL=https://api.deepseek.com
LLM_A_MODEL=deepseek-chat

LLM_B_API_KEY=sk-your-key
LLM_B_BASE_URL=https://api.openai.com/v1
LLM_B_MODEL=gpt-4o
```

可选配置：`EXTRACTOR_MODEL`（PDF 抽取模型）、`LLM_PROXY`（代理）、`API_TOKEN`（Web 鉴权）、`MAX_CONCURRENT_ANALYSES`（并发分析上限）、`JOB_TTL_SECONDS`（结果保留时间）等，完整说明见 `.env.example`。

### 3. 运行

```bash
# 基本用法：分析贵州茅台，终端输出 Markdown 报告
python -m src.main --stock 600519

# 指定财报年份
python -m src.main --stock 600519 --year 2024

# 保存 Markdown 报告到文件
python -m src.main --stock 600519 --output report.md

# 导出 Excel（5-sheet：原始数据/五维分析/风险清单/事实核验/综合结论）
python -m src.main --stock 600519 --excel report.xlsx

# 同时导出所有格式
python -m src.main --stock 600519 --output report.md --json debug.json --excel report.xlsx

# 批量分析多只股票（逐只运行完整管线，打印摘要行）
python -m src.main --stocks 600519,000858,300750

# 批量分析并把每只报告保存到目录
python -m src.main --stocks 600519,000858 --output-dir reports/

# 查看分析历史（每次分析自动持久化到 SQLite）
python -m src.main --history 10
python -m src.main --history-get <run_id>

# 启动 Web 界面
python -m src.main --ui
# 浏览器访问 http://localhost:8899
```

### CLI 参数

```
python -m src.main [参数]

参数:
  --stock CODE      股票代码 (如 600519)
  --stocks LIST     批量分析：逗号分隔的多只股票 (如 600519,000858)
  --output PATH     将 Markdown 报告保存到文件
  --output-dir DIR  批量分析时报告输出目录（配合 --stocks）
  --json PATH       将 WorkingMemory JSON 保存到文件
  --excel PATH      导出 Excel 报告
  --year YEAR       财报年份 (不指定则自动检测)
  --no-stream       禁用流式输出
  --history [N]     列出最近 N 条分析历史（默认 10）
  --history-get ID  按 run_id 取回历史 Markdown 报告
  --ui              启动 Web 界面 (localhost:8899)
```

---

## 输出示例

### Markdown 报告

```markdown
# 贵州茅台（600519）2024年年报 分析报告

> 分析时间：2026-07-24 | 数据来源：akshare | 数据完整度: 94%（15/16）

## 一、核心财务速览

| 指标 | 2024年 | 2023年 | 同比变化 | 行业均值 |
|------|--------|--------|----------|----------|
| 营业总收入 | 1,505.60亿 | 1,302.36亿 | **+15.6%** | — |
| ROE | 32.2% | 31.8% | +0.4pp | 12.0% |

## 二、五维度分析

### 成长性 ↑（置信度 85%）
**总结**: 公司营收和净利维持双位数增长，增速虽较去年略有放缓但仍远高于行业均值。

**关键发现**:
- 营收增速 15.6%，高于行业平均 10%
- 净利增速 12.8%，连续 5 年保持正增长

### 盈利能力 ↑（置信度 90%）
...

## 三、数字事实核验

共核验 **15** 项数字声称 | ✓ 通过 12 | ✗ 偏差 1 | ? 无法验证 2 | 准确率 **80%**

- ✓ `core.revenue`: 声称 1505.6 vs 实际 1505.6
- ✗ `core.roe`: 声称 32.2 vs 实际 25.3

## 四、综合评估

**整体判断**: positive（置信度 80%）
**一句话总结**: 茅台仍是 A 股质量最高的现金牛资产，盈利能力和财务健康度无懈可击，但增速放缓需关注。
```

---

## 项目结构

```
FinAgent/
├── src/
│   ├── main.py                      # CLI + Web 入口
│   ├── graph/                       # LangGraph 编排层
│   │   ├── graph.py                 # 主编排图: fetch → 5维度 → fact_check → synthesis → output
│   │   ├── agents.py                # LLM 工厂 + 子图构建 + 维度分析 + 综合结论
│   │   ├── tools.py                 # 5 个 @tool 包装器 + ContextVar 源数据 → ToolNode
│   │   ├── state.py                 # AgentState TypedDict
│   │   ├── data_quality.py          # 数据完整度评估 + 异常检测 (0 token)
│   │   └── fact_check.py            # 自动事实核验 (0 token)
│   ├── data_fetcher/                # 数据获取 (纯代码)
│   │   ├── akshare_fetcher.py       # akshare 接口
│   │   └── adapter.py               # 数据格式化 + 维度上下文构建
│   ├── prompts/                     # System Prompt
│   │   ├── growth.py                # 成长性维度
│   │   ├── profitability.py         # 盈利能力维度
│   │   ├── financial_health.py      # 财务健康维度
│   │   ├── operational_efficiency.py # 运营效率维度
│   │   ├── valuation.py             # 估值维度
│   │   ├── synthesis.py             # 综合结论
│   │   └── extractor.py             # PDF 抽取
│   ├── tools/calculator.py          # 5 个财务计算工具 (纯逻辑)
│   ├── models/
│   │   ├── working_memory.py        # 数据模型 (DataQualityReport, DimensionAnalysis, FactCheckReport 等)
│   │   └── analysis_context.py      # AnalysisConfig
│   ├── output/
│   │   ├── report_generator.py      # Markdown 报告生成
│   │   └── excel_exporter.py        # Excel 5-sheet 导出
│   ├── ui/
│   │   └── streaming.py            # SSE 流式事件模型 (StreamEvent)
│   └── utils/
│       ├── pdf_parser.py            # PDF 文本提取
│       ├── pdf_downloader.py        # 巨潮资讯网 PDF 下载
│       ├── token_counter.py         # Token 估算
│       └── tracer.py                # 可观测性追踪器
├── web/                             # Web 前端
│   ├── server.py                    # FastAPI + SSE + job 模型
│   ├── index.html                   # 五维度仪表盘
│   ├── js/app.js                    # SSE 消费 + Chart.js + 维度卡片渲染
│   └── css/app.css                  # 样式表
└── tests/                           # 单元测试 + 冒烟测试
```

---

## 工具函数（5 个 LangChain Tool）

```python
calculate_growth_tool        # 同比增长率、CAGR
get_industry_benchmark_tool  # 行业基准值 (三级数据源)
validate_financial_number_tool # 数字与源数据一致性校验
get_historical_comparison_tool # 历史趋势分析 (线性回归)
get_peer_comparison_tool     # 同行排名对比
```

---

## 进阶特性

### 0 Token 数据质量管线

两段纯确定性代码，不调用任何 LLM：

- **数据完整度评估** — akshare 路径 16 项（12 核心字段 + 三张报表 + 关键比率）成功获取率，< 40% 自动拒绝分析
- **数据异常检测** — 毛利率为负、负债率 > 80%、净利 > 营收等 4 条规则
- **自动事实核验** — LLM 声明 key_metrics → 源数据比对，结构化验证零误差（比率字段兼容百分比/小数两种表示）

### 可观测性 (Pipeline Tracer)

`src/utils/tracer.py` — `PipelineTracer` 每次运行独立创建，挂在 `AnalysisConfig.tracer` 上（不再使用模块级单例）；记录 step/llm/tool 三层调用链的耗时和 token，终端实时打印 + JSON 日志到 `analysis_logs/`（文件名含 uuid，并发不冲突）。

### 自纠正 (Parse Retry)

LLM 输出 JSON 格式异常时自动重试（最多 2 次），将解析错误作为反馈注入对话触发自我纠正。

### AnalysisConfig：per-run 配置

`src/models/analysis_context.py` — 将流式开关、回调函数、LLM 配置覆盖、取消事件、tracer 收拢为 per-run 的 dataclass。`validate_financial_number_tool` 依赖的源数据用 `contextvars.ContextVar` 注入，行业基准缓存在 `calculator.py` 用 `threading.Lock` + 原子写，避免并发分析互相覆盖。

### Web 前端 (FastAPI + SSE)

`python web/server.py` → `http://localhost:8899`

- 股票输入 → 五维度分析卡片实时流 → KPI 面板 → Chart.js 趋势图 → 事实核验面板
- SSE 事件流：job_id → stage_start → token → tool_call → llm_text → report_data → done（错误事件为 `analysis_error`，避免与 EventSource 保留事件冲突）
- 支持并发：每次分析一个独立 job，`/api/stop`、`/api/export/*` 必须显式携带 `job_id`；job 带 TTL（默认 30 分钟）自动清理，防止内存泄漏
- 稳定性：单次分析流式超时看门狗（默认 600s）、并发分析上限（默认 3）、可选 `API_TOKEN` 鉴权、CORS 关闭 credentials
- 前端自动检测后端 `/api/health`，离线时提示未连接

### 实用功能

- **akshare TTL 缓存**：原始接口数据按 `(接口, 股票/年份)` 缓存到 `data/akshare_cache/`（默认 24h，`AKSHARE_CACHE_TTL=0` 关闭），重复分析同一只股票时跳过网络请求，大幅提速
- **分析历史持久化**：每次分析自动保存 WorkingMemory + Markdown 到 `data/analysis_history.db`（SQLite），CLI 用 `--history` 查看、`--history-get` 取回，Web 端 `/api/history` 可查可删
- **行业基准管理**：Web 侧栏「行业基准管理」面板可查看/编辑/删除各行业基准（持久化到 `data/industry_benchmarks.json`），API：`GET/POST/DELETE /api/benchmarks[/{industry}]`
- **批量分析**：CLI `--stocks 600519,000858,...` 逐只跑完整管线并打印摘要行，`--output-dir` 指定报告输出目录

---

## 更新日志

### v4.0.1 (2026-08-13) — 并发支持改造

**并发与状态隔离**:
- `tracer` 从模块级单例改为 per-run `PipelineTracer`，挂在 `AnalysisConfig.tracer`，日志文件名加入 uuid 避免并发冲突
- `validate_financial_number_tool` 的源数据从模块级 `_source_data` 改为 `contextvars.ContextVar`，通过 `source_data_context()` 注入
- 行业基准缓存加 `threading.Lock`，写文件改为「临时文件 + `os.replace`」原子替换
- `web/server.py` 从全局单飞状态改为 per-job 模型：`/api/analyze` 返回 `job_id`，`/api/stop`、`/api/export/*` 按 job 隔离
- 五维度并行分析中单个维度异常捕获隔离，不再拖垮整条 pipeline
- `AnalysisConfig` 新增 `tracer` 字段，承载 per-run 的可观测性上下文

**数据正确性加固**:

- 量纲归一化统一：`_safe_float` 不再对 % 后缀做除法，比率字段统一经 `_get_col(is_pct=True)` 转小数，删除 `roe>1` 特判（修复毛利率被显示为 9180% 类问题）；历史趋势比率同步归一化
- 报告期行选择显式化：升序排序 + 目标年 12-31 精确匹配，年报缺失返回空并告警（不再把 9-30 累计数当全年）；`_fetch_key_ratios` 按年限定最新一期
- 补全 `revenue_yoy / net_profit_yoy / pe_ratio / bvps` 字段映射；PDF 抽取金额统一换算为亿元并加重试
- 数据质量考核覆盖三张报表完整度（akshare 路径 16 项）；部分抓取失败写入 `checklist_warnings`，不再静默吞掉
- 事实核验与 validate 工具统一百分比归一化策略（`PCT_FIELDS` 白名单，两种表示取较小误差），修复 >100% 增速误报；准确率分母只计可核验声称；工具/核验容差统一为 5%
- akshare companyType 猴子补丁改为防御式（前缀推导 + 失败告警）；`_to_em_symbol` 支持北交所 BJ 前缀；`_safe_float` 支持千分位逗号
- 行业基准中位数补 `debt_ratio`；peers 抓取纳入限流；`get_peer_comparison` 浮点安全排名
- LLM 输出 JSON 形状防护（非 dict 视为解析失败）；解析失败维度显式标记 FAILED 而非静默空维度；fact_check 对非 list 的 key_metrics 防御

**稳定性与安全加固**:
- wrap_up 死循环修复：绝对轮次硬上限（`MAX_WRAP_ROUNDS=2`）+ 取消检查贯穿工具循环/解析重试/维度入口（`AnalysisCancelledError`）
- Web 服务：job TTL 自动 GC（默认 30 分钟）、SSE 断连检测与流式超时看门狗（默认 600s）、`/api/stop` 与导出必须显式 `job_id`、可选 `API_TOKEN` 鉴权、并发分析上限（默认 3）、CORS 关闭 credentials、错误事件改名 `analysis_error`
- 前端 LLM 输出统一 `esc()` 转义（XSS 清零）；KPI 0 值不再误判 N/A
- Excel 公式注入防护（CWE-1236：`=+-@` 前缀转义）；openpyxl 缺失时不再 import 期崩溃；输出层对字符串数字/None 健壮
- PDF 下载改 https + 名称财年校验 + 200MB 大小上限；解析页数上限 500 页
- 报告 token 口径统一（metadata 优先）；工具参数 trace 截断

**新功能**:

- **akshare TTL 缓存**：原始接口数据按 `(接口, 股票/年份)` 缓存到 `data/akshare_cache/`（默认 24h，`AKSHARE_CACHE_TTL=0` 关闭），重复分析同一只股票时跳过网络请求，大幅提速
- **分析历史持久化**：每次分析自动保存 WorkingMemory + Markdown 到 `data/analysis_history.db`（SQLite，`src/utils/run_store.py`）；CLI 新增 `--history` / `--history-get`，Web 新增 `/api/history` 查询/删除
- **行业基准管理**：Web 侧栏「行业基准管理」面板可查看/编辑/删除各行业基准（持久化到 `data/industry_benchmarks.json`），API `GET/POST/DELETE /api/benchmarks[/{industry}]`
- **批量分析**：CLI 新增 `--stocks 600519,000858,...` 逐只跑完整管线并打印摘要行，`--output-dir` 指定报告输出目录

**并发验证**:

- 新增并发压测套件（`tests/test_concurrency.py`，11 个用例）：LangGraph 缓存编译图 8 并发 + 3 波重复 invoke 结果隔离、5 维度并行 token 累加无竞态、ContextVar 源数据线程隔离、Web job 注册表并发安全 / TTL GC / 取消隔离 / 并发上限拒绝 / 多 job SSE 结果不串
- 测试隔离强化：`tests/conftest.py` 将 akshare 缓存与历史 SQLite 重定向到临时目录，测试不再污染 `data/`
- 测试总数 49 → 115（含量纲契约、工具策略、XSS 防护、缓存、历史、基准 API、并发压测）

**真实并发压测（deepseek-v4-flash，32 请求样本）**:

- **结果**：数据源正常期间 14/14 成功（100%），多轮无串扰、结果按 job 隔离；2 并发 P50=85.6s / P90=104.1s；3 并发热缓存单请求 75-105s；事实核验多轮全部 100%
- **单请求结构**：fetch 30-55s（缓存命中）/ 120-150s（冷启动）+ 五维 LLM 10-40s + synthesis 8-37s；token 2.9-5.1 万/次（8-11 次 LLM 调用）
- **压测暴露并修复**：① `load_dotenv` 默认不覆盖环境变量 → 系统残留 `LLM_B_MODEL` 覆盖 .env，synthesis 用错模型导致 401（`main.py`/`server.py` 改 `override=True`）；② 历史记录 `elapsed_seconds` 恒为 0（`save_run` 调用时机早于耗时赋值，已移至 `analyze_with_langgraph` 末尾）
- **已知缺陷**：① akshare 免费数据源对高频请求会限流——连续压测 4 轮后东财接口返回 ConnectionError，最后两轮出现 1-2 个 600s 超时，属外部限流而非代码缺陷；② income/ratios 接口偶发失败（网络抖动，数据质量门控 94% 兜底，分析仍可完成）；③ 行业成分接口冷启动慢（akshare 内部逐只爬取 17-21 只成分股，40-80s，已通过 7 天 TTL 缓存缓解）；④ 数据源限流期 peers/行业基准为空，估值维度因缺 PE 等数据 confidence 降至 60%（报告中如实标注"数据缺失"）
- **fetch 提速优化**：peers 财务抓取并行化、主数据流与 peers 限流隔离（Semaphore 4 + 独立 2）、`individual_info` 跨函数共享缓存、行业成分/行业列表 TTL 7 天、tqdm 抑制

### v4.0.0 (2026-07-24) — 五维度分析重构

**架构重构 — 从「辩论」到「分析」**:
- **删除 Bull/Bear/Reviewer 三方辩论**：LLM 的角色从「生成论点互相反驳」变为「基于结构化数据解释数字、标记异常」
- **新增五维度并行分析**：成长性 / 盈利能力 / 财务健康 / 运营效率 / 估值，5 维度 ThreadPoolExecutor 并行执行
- **数据获取并行化**：7 个 akshare API 调用改用 ThreadPoolExecutor 并行 + Semaphore(3) 限流 + 指数退避重试
- **新增数据质量门控**：数据完整度 < 40% 自动跳过分析，避免基于残缺数据做决策
- **新增自动事实核验**：LLM 输出 `key_metrics` 结构化字段 → 与源数据逐一比对 → 生成准确性报告
- **新增 Excel 5-sheet 导出** + Web UI 报告下载（Markdown/Excel/JSON）
- **新增可取消分析**：Web UI 终止按钮 → cancel_event → 跳过未开始维度 + 停止 SSE 推送
- **删除桌面 GUI** (`src/ui/`)：只保留 Web 前端
- 删除 60+ 条 source_field 硬编码映射：prompt 改为直接注入格式化数据 + JSON 引用区
- 6 个新系统提示词（5 维度 + 综合）替换 Bull/Bear/Reviewer prompt
- `AnalysisConfig` 新增 `cancel_event` 支持 Web 端取消
- 代码精简：`agents.py` 1014→624 行，`graph.py` 567→451 行

**数据模型**:
- 新增：`DimensionAnalysis`、`DataQualityReport`、`FactCheckClaim`、`FactCheckReport`、`AnalysisMetadata`
- 删除：`Argument`、`AgentView`、`ReviewerJudgment`
- `WorkingMemory` 字段：`bull_view_r1/r2`、`bear_view_r1/r2`、`reviewer_judgment` → `dimension_results`、`fact_check`、`data_quality`、`metadata`

**性能**:
- 串行维度 → 并行：~47s → ~20s（2.3x）
- 串行数据获取 → 并行：~77s → ~50s（1.5x，受 akshare 限流）
- Token 预估 ~30,000-50,000（取决于 tool calling 轮次）

### v3.2.0 (2026-07-14) — 桌面 GUI + 流式回调

**新增**:
- 桌面 GUI (`src/ui/`)：基于 customtkinter 的三面板布局（设置侧边栏 | 流式输出 | 报告展示 | Q&A 追问）
- 流式回调系统 (`_emit()` / `set_stream_callback()`)：LLM token 实时输出同时支持 CLI 和 GUI
- `--ui` 命令行参数启动图形界面
- PDF 年报下载按钮（GUI 内一键下载巨潮资讯网年报）
- config 持久化到 `~/.stock_agent_config.json`
- `run_analysis_pipeline(wm)`：跳过数据获取的纯分析管线

### v3.1.0 (2026-07-12)

**新增**:
- 可观测性追踪器 (`src/utils/tracer.py`)：step/llm/tool 三层 span + JSON 日志
- LLM 输出 JSON 解析失败自动重试（自纠正模式，最多 2 次）
- 规则检查节点 (`_checklist_node`)：0 token 纯规则质量校验
- Agent Memory：行业基准跨分析持久化 (`data/industry_benchmarks.json`)
- Token 流式输出：逐 token 实时打印，支持 `--no-stream` 关闭

---

## License

MIT
