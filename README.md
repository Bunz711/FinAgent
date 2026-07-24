# FinAgent v4.0 — A股财报五维度智能分析系统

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
  │  fact_check   → 正则提取数字声称 + 与源数据逐条比对           │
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

1. **数据完整度评估** — 12 个核心字段中成功获取了几个？完整度 < 40% 直接拒绝分析
2. **数据异常检测** — 毛利率为负？负债率 > 80%？净利 > 营收？纯规则检出

### 自动事实核验

LLM 分析完成后，不是直接输出结论，而是：

1. 从 LLM 输出的 `key_metrics` 结构化字段中读取声称的指标名和数字
2. 与源数据逐一比对（自动处理百分比/小数歧义）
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

# 启动 Web 界面
python -m src.main --ui
# 浏览器访问 http://localhost:8899
```

### CLI 参数

```
python -m src.main [参数]

参数:
  --stock CODE      股票代码 (如 600519)
  --output PATH     将 Markdown 报告保存到文件
  --json PATH       将 WorkingMemory JSON 保存到文件
  --excel PATH      导出 Excel 报告
  --year YEAR       财报年份 (不指定则自动检测)
  --no-stream       禁用流式输出
  --ui              启动 Web 界面 (localhost:8899)
```

---

## 输出示例

### Markdown 报告

```markdown
# 贵州茅台（600519）2024年年报 分析报告

> 分析时间：2026-07-24 | 数据来源：akshare | 数据完整度: 92%（11/12）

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
│   │   ├── tools.py                 # 5 个 @tool 包装器 → ToolNode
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
│   └── utils/
│       ├── pdf_parser.py            # PDF 文本提取
│       ├── pdf_downloader.py        # 巨潮资讯网 PDF 下载
│       ├── token_counter.py         # Token 估算
│       └── tracer.py                # 可观测性追踪器
├── web/                             # Web 前端
│   ├── server.py                    # FastAPI + SSE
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

- **数据完整度评估** — 12 个核心字段成功获取率，< 40% 自动拒绝分析
- **数据异常检测** — 毛利率为负、负债率 > 80%、净利 > 营收等 4 条规则
- **自动事实核验** — LLM 声明 key_metrics → 源数据比对，结构化验证零误差

### 可观测性 (Pipeline Tracer)

`src/utils/tracer.py` — 每次运行自动记录 step/llm/tool 三层调用链的耗时和 token，终端实时打印 + JSON 日志到 `analysis_logs/`。

### 自纠正 (Parse Retry)

LLM 输出 JSON 格式异常时自动重试（最多 2 次），将解析错误作为反馈注入对话触发自我纠正。

### AnalysisConfig：消除全局变量

`src/models/analysis_context.py` — 将流式开关、回调函数、LLM 配置覆盖收拢为一个 dataclass，通过 AgentState 在 LangGraph 节点间流转。每次分析调用独立创建，消除模块级全局变量竞态条件。

### Web 前端 (FastAPI + SSE)

`python web/server.py` → `http://localhost:8899`

- 股票输入 → 五维度分析卡片实时流 → KPI 面板 → Chart.js 趋势图 → 事实核验面板
- SSE 事件流：stage_start → token → tool_call → llm_text → done → report_data
- 前端自动检测后端 `/api/health`，离线时提示未连接

---

## 更新日志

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
- 代码精简：`agents.py` 1014→530 行，`graph.py` 567→420 行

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
