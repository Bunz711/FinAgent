# A股财报多Agent分析系统

基于 **LangGraph + LangChain Tool** 的 A 股财报多智能体分析框架。Bull + Bear + Reviewer 三方辩论，通过 prompt engineering + Tool Use + 异质模型对抗来减少幻觉，最终生成结构化 Markdown 投研报告。支持任意兼容 OpenAI 接口的模型（DeepSeek、腾讯混元、GPT-4o 等）。

**不微调、不训练、不依赖 RAG 向量库**，纯靠 Agent 协作和工具链解决问题。

---

## 系统架构

```
                    ┌──────────────────────────┐
                    │       用户入口              │
                    │  CLI: --stock 600519      │
                    │  GUI: --ui (customtkinter) │
                    │  交互: -i (Q&A 模式)       │
                    └───────────┬──────────────┘
                                │
    ┌───────────────────────────▼───────────────────────────────┐
    │                 LangGraph Orchestration Graph              │
    │  fetch → bull_r1 → bear_r1 → [bull_r2 → bear_r2]        │
    │      → reviewer → checklist(规则检查) → output            │
    └──┬──────────┬──────────┬──────────┬──────────────────────┘
       │          │          │          │
       ▼          ▼          ▼          ▼
┌──────────┐ ┌──────────┐ ┌──────────┐ ┌──────────┐
│DataFetcher│ │Bull Agent│ │Bear Agent│ │Reviewer  │
│ (纯代码)  │ │ Subgraph │ │ Subgraph │ │  直接调用 │
│ akshare  │ │Provider A│ │Provider B│ │Provider B│
└──────────┘ └────┬─────┘ └────┬─────┘ └──────────┘
                  │            │
                  └────────────┘
                       │
                       ▼
┌──────────────────────────────────────────────────────────────┐
│         LangChain Tool Layer (Bull/Bear 专用 @tool)          │
│  calculate_growth | get_industry_benchmark | validate_number │
│  get_historical_comparison | get_peer_comparison             │
└──────────────────────────┬───────────────────────────────────┘
                           │
                           ▼
┌──────────────────────────────────────────────────────────────┐
│              ChatOpenAI (langchain-openai)                    │
│  ┌──────────────────┐  ┌──────────────────┐                  │
│  │  Provider A       │  │  Provider B       │                 │
│  │  (Bull/Extractor) │  │  (Bear/Reviewer)  │                 │
│  │  default:DeepSeek │  │  default:GPT-4o   │                 │
│  └──────────────────┘  └──────────────────┘                  │
└──────────────────────────────────────────────────────────────┘
```

---

## 核心设计理念

### LangGraph 状态图编排

整个分析流程由 LangGraph `StateGraph` 驱动，替代手写状态机：

```
START → fetch_node → bull_r1 → bear_r1
     → conditional_edge(should_rebut?)
         ├─ True → bull_r2 → bear_r2 → reviewer
         └─ False → reviewer (skip)
     → checklist (规则检查，0 token)
     → output_node → END
```

Bull 和 Bear 各自是一个 LangGraph 子图，内部运行 tool-calling 循环——Agent 在推理过程中可以主动调用工具来验证数据、计算增长率、查询行业基准，防止编造：

```
START → agent_node (LLM + bind_tools)
     → conditional_edge:
         ├─ 有 tool_calls → tool_node → 回到 agent_node（最多5轮）
         └─ 无 tool_calls → parse_output → END
```

Reviewer 不绑定工具，直接单次 LLM 调用输出仲裁结论——所有辩论内容和原始数据已包含在上下文中，无需额外工具调用。

### 异质模型对抗

不同大模型厂商的预训练数据和 RLHF 偏好不同，天然存在认知差异。我们利用这一特性制造真正的"多空对抗"：

| Agent | 默认 Provider | Temperature | 职责 |
|-------|-------------|------------|------|
| **Bull（多头）** | Provider A（如 DeepSeek） | 0.3 | 从乐观视角找增长亮点、竞争优势，可调用工具验证数据 |
| **Bear（空头）** | Provider B（如 GPT-4o） | 0.3 | 从风险视角质疑假设、查找漏洞、反驳 Bull，可调用工具验证数据 |
| **Reviewer（仲裁）** | Provider B（如 GPT-4o） | 0.1 | 逐条核验辩论内容、检查逻辑一致性、做最终判断（不调工具，直接裁决） |
| **Extractor（抽取）** | Provider A（如 DeepSeek） | 0.0 | 仅 PDF 模式下使用，确定性抽取财务数据 |

> **设计哲学**：Bull 用 Provider A（推荐 DeepSeek——成本低、中文叙事强），Bear/Reviewer 用 Provider B（推荐不同厂商的模型——增强认知差异性）。通过 `.env` 中的 `LLM_A_*` / `LLM_B_*` 自由组合任意模型。

### 四层幻觉控制

| 层级 | 策略 | 具体措施 |
|------|------|---------|
| **数据层** | 源头可信 | akshare 从新浪/东财获取公开财报，不经过 LLM |
| **模型层** | 异质对抗 | 两个不同 Provider 的模型对抗，降低系统性编造概率 |
| **工具层** | Tool Calling | Bull/Bear 推理过程中主动调用工具计算增长率、查行业基准、验证数字，防止编造 |
| **流程层** | 逐条校验 | Reviewer 逐条核验 Bull/Bear 论点；Bull/Bear 子图内限制最多 5 轮 tool-calling 防止无限循环 |

---

## 快速开始

### 1. 环境准备

```bash
# 系统要求：Python 3.10+
python --version

# 安装依赖（建议在虚拟环境中）
pip install -r requirements.txt
```

核心依赖：
- `langgraph` — 状态图编排
- `langchain` + `langchain-openai` — Tool 体系 + LLM 调用
- `akshare` — 免费 A 股数据获取
- `pdfplumber` — PDF 年报解析

### 2. 配置 API Key

系统需要**两个** LLM 提供商的 API Key：

| Key | 用途 |
|-----|------|
| `LLM_A_API_KEY` | Bull + Extractor Agent |
| `LLM_B_API_KEY` | Bear + Reviewer Agent |

```bash
cp .env.example .env
# 编辑 .env 填入实际 Key
```

```ini
LLM_A_API_KEY=sk-your-deepseek-key
LLM_A_BASE_URL=https://api.deepseek.com
LLM_A_MODEL=deepseek-chat

LLM_B_API_KEY=sk-your-openai-key
LLM_B_BASE_URL=https://api.openai.com/v1
LLM_B_MODEL=gpt-4o
```

> 每个 Agent 的模型可通过环境变量单独覆盖：`BULL_MODEL`、`BEAR_MODEL`、`REVIEWER_MODEL`、`EXTRACTOR_MODEL`。

### 3. 运行

```bash
# 基本用法：分析贵州茅台
python -m src.main --stock 600519

# 保存报告到文件
python -m src.main --stock 600519 --output report.md

# 同时保存原始 JSON（调试用）
python -m src.main --stock 600519 --output report.md --json debug.json

# 指定财报年份
python -m src.main --stock 600519 --year 2023

# 分析 PDF 年报
python -m src.main --pdf path/to/annual_report.pdf
```

**预期输出**：终端打印分析进度（包含 Agent tool-calling 过程），最后输出 Markdown 投研报告。

### CLI 参数

```
python -m src.main [参数]

参数:
  --stock CODE    股票代码，6位数字（如 600519）
  --pdf PATH      PDF 年报文件路径
  --output PATH   将 Markdown 报告输出到指定文件
  --json PATH     将原始 WorkingMemory 输出为 JSON
  --year YEAR     财报年份（不指定则自动检测最新年报）
  --ui            启动桌面 GUI（customtkinter 图形界面）
  -i, --interactive  交互式问答模式
```

---

## 技术栈

| 层面 | 选择 | 理由 |
|------|------|------|
| **语言** | Python 3.10+ | LLM 生态最成熟 |
| **Agent 框架** | LangGraph + LangChain | Tool Calling + 状态图编排 |
| **LLM 调用** | langchain-openai ChatOpenAI | 双 Provider，统一接口 |
| **数据获取** | akshare | 免费、无需注册、覆盖三大报表 |
| **PDF 解析** | pdfplumber | 中文表格支持好 |

---

## 工具函数（5个 LangChain Tool）

关键计算通过 `@tool` 装饰器包装为 LangChain Tool，Agent 在推理过程中通过 `bind_tools()` 自动调用：

| 工具 | 功能 | 防幻觉机制 |
|------|------|-----------|
| `calculate_growth_tool` | 计算同比增长率、CAGR | 防止 LLM 算错百分比 |
| `get_industry_benchmark_tool` | 获取行业基准值 | 三级数据源：同行中位数 > JSON 缓存 > 报错 |
| `validate_financial_number_tool` | 校验数字与源数据一致性 | Bull/Bear 自检论点数字准确性 |
| `get_historical_comparison_tool` | 分析多年趋势（线性回归） | 防止模型编造历史趋势 |
| `get_peer_comparison_tool` | 与同行对比排名 | 模型不知道竞争对手具体数字 |

---

## 输出示例

系统生成**结构化 Markdown 投研报告**（非裸 JSON）：

```markdown
# 贵州茅台（600519）2024年年报 多Agent分析报告

> 分析时间：2025-07-09 10:30 | 数据来源：新浪财经(akshare) | 分析耗时：3.2s

## 一、核心财务速览

| 指标 | 2024年 | 2023年 | 同比变化 | 行业均值 | 行业排名 |
|------|--------|--------|----------|----------|----------|
| 营业总收入 | 1,505.60亿 | 1,302.36亿 | **+15.6%** | — | — |
| ROE | 32.2% | 31.8% | +0.4pp | 12.0% | — |

## 二、多空辩论

### Bull 看多观点（deepseek-chat）
**整体判断：看多**

1. 营收和净利维持双位数高增长...

### Bear 看空观点（gpt-4o）
**整体判断：看空**

1. 增速连续两年放缓（18.0% → 15.6%）...
   ↳ 反驳 Bull 论点 #1

## 三、仲裁结论（Reviewer / gpt-4o）

**综合判断：看多（置信度 85%）**

[通过] 验证通过的论点（5条）
[驳回] 驳回的论点（1条）
[风险] 风险标记（2条）

> 核心洞察：茅台仍是A股质量最高的现金牛资产...
```

---

## 项目结构

```
stock_agent/
├── README.md
├── pyproject.toml
├── requirements.txt
├── .env.example
│
├── src/
│   ├── main.py                      # CLI + GUI 入口
│   │
│   ├── ui/                          # 桌面 GUI
│   │   ├── app.py                   # 主窗口（三面板布局）
│   │   ├── streaming.py             # StreamEvent + 队列桥接
│   │   ├── widgets.py               # ChatDisplay 自定义组件
│   │   └── settings.py              # 配置持久化
│   │
│   ├── graph/                       # LangGraph 编排层
│   │   ├── graph.py                 # 主编排图：fetch → debate → review → output
│   │   ├── agents.py                # Bull/Bear 子图（Tool Calling 循环）+ Reviewer（直接调用）
│   │   ├── tools.py                 # LangChain @tool 包装（5个工具 → ToolNode）
│   │   └── state.py                 # AgentState TypedDict 定义
│   │
│   ├── data_fetcher/                # 数据获取（纯代码，不经过 LLM）
│   │   ├── akshare_fetcher.py       # akshare 接口：三大报表+财务指标
│   │   └── adapter.py               # 数据 → WorkingMemory 映射 + LLM 上下文构建
│   │
│   ├── prompts/                     # System Prompt 模板
│   │   ├── extractor.py             # PDF 抽取 prompt（T=0.0）
│   │   ├── bull.py                  # Bull prompt（乐观+source_field 强制）
│   │   ├── bear.py                  # Bear prompt（风险+≥50%反驳要求）
│   │   └── reviewer.py              # Reviewer prompt（仲裁+禁止引入新论点）
│   │
│   ├── tools/                       # 工具函数纯逻辑
│   │   └── calculator.py            # 5 个财务分析工具（被 graph/tools.py 包装为 @tool）
│   │
│   ├── models/
│   │   └── working_memory.py        # 数据模型（WorkingMemory + 所有 dataclass）
│   │
│   ├── output/
│   │   └── report_generator.py      # Markdown 投研报告生成
│   │
│   └── utils/
│       ├── pdf_parser.py            # PDF 文本提取
│       ├── token_counter.py         # Token 估算/成本计算
│       └── tracer.py                # 可观测性追踪器（step/llm/tool span）
```

---

---

## 进阶特性

### 0. Token 流式输出

子图 LLM 调用使用 `llm.stream()` 逐 token 实时打印思考过程，可以看到 Agent 是如何一步步推理和调用工具的。使用 `--no-stream` 可关闭流式输出。

### 1. 可观测性 (Pipeline Tracer)

文件：`src/utils/tracer.py`

每次运行自动记录 step/llm/tool 三层调用链的耗时和 token 消耗，终端实时打印 + JSON 日志持久化到 `analysis_logs/` 目录。

### 2. 自纠正 (Parse Retry)

文件：`src/graph/agents.py` → `_run_subgraph_with_retry()`

LLM 输出 JSON 格式异常时自动重试（最多 2 次），将解析错误作为反馈注入对话，触发 LLM 自我纠正。

### 3. 规则检查节点

文件：`src/graph/graph.py` → `_checklist_node()`

在 Reviewer 仲裁后、Report 生成前执行纯规则检查（0 token 消耗）：
- source_field 缺失检测
- 论点数合规检查（3-5条）
- 反驳率检查（≥50%）
- 数据合理性检查（毛利率为负、负债率过高）
- 置信度检查（<50% 警告）

### 4. Agent Memory

行业基准值通过 `data/industry_benchmarks.json` 跨次分析持久化。首次分析某行业时动态计算同行中位数并写入缓存，后续分析直接命中缓存。

---

## 更新日志

### v3.2.0 (2026-07-14) — 桌面 GUI + 流式回调

**新增**:
- 桌面 GUI (`src/ui/`)：基于 customtkinter 的三面板布局（设置侧边栏 | 流式输出 | 报告展示 | Q&A 追问）
- 流式回调系统 (`_emit()` / `set_stream_callback()`)：LLM token 实时输出同时支持 CLI 和 GUI
- 阶段事件通知：管线每个节点 emit `stage_start/end`，GUI 实时显示进度
- `--ui` 命令行参数启动图形界面
- PDF 年报下载按钮（GUI 内一键下载巨潮资讯网年报）
- 终止分析按钮：用户可随时中断正在运行的 Agent 分析
- config 持久化到 `~/.stock_agent_config.json`：API Key、Model、股票代码等设置跨重启保持
- Markdown 报告在 GUI 中的语法渲染（标题、加粗、代码、列表）
- 聊天助手：分析完成后可对报告内容自由提问，回答禁用 Markdown 格式
- `run_analysis_pipeline(wm)`：跳过数据获取的纯分析管线，交互模式复用已获取数据
- `customtkinter>=5.2.0` 依赖

**增强**:
- `create_llm_a/b()` 支持参数覆盖 API Key / Base URL / Model（GUI 设置 > env var > 默认值）
- `_invoke_llm_streaming()` 改为逐 chunk emit 事件，不再先缓存后打印
- LLM Provider 校验同时检查 env var 和 UI 覆盖值
- Tracer 日志延迟到 GUI 关闭时写入，避免分析过程中打断流式输出

### v3.1.0 (2026-07-12)

**新增**:
- 可观测性追踪器 (`src/utils/tracer.py`)：记录 step/llm/tool 三层 span，生成 JSON 追踪日志到 `analysis_logs/` 目录
- LLM 输出 JSON 解析失败自动重试机制：最多 2 次，将错误信息反馈给 LLM 触发自纠正
- 规则检查节点 (`_checklist_node`)：纯规则驱动的质量校验，检查 source_field 完整性、论点数、反驳率、数据合理性、置信度
- Agent Memory 机制：行业基准缓存的加载/命中/保存显式化，打印 memory 操作日志
- 工具调用异常捕获：ToolNode 执行异常不崩流程，将错误信息注入 ToolMessage 供 LLM 自纠正
- Token 流式输出：子图 LLM 调用逐 token 实时打印，支持 `--no-stream` 关闭
- 移除终端输出中的 emoji 字符，改用纯文本标签

**增强**:
- 所有管线节点和子图 LLM 调用均已接入 tracer
- `WorkingMemory` 新增 `checklist_warnings` 字段
- 管线新增 `reviewer → checklist → output` 路径

---

## License

MIT
