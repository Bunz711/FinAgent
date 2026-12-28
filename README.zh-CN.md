# FinAgent · A 股财报研究助手

[English](README.md) · [双语演示](docs/demo.html) · [技术报告](docs/SYSTEM.md) · [架构决策](docs/adr/README.md)

输入公司和财年，可以查单项指标、提出专题问题，或生成覆盖成长性、盈利能力、财务健康、运营效率和估值的完整报告。系统记录指标口径、计算输入和证据来源，缺少依据时会明确说明。

**经营现金流能覆盖归母净利润吗？** 以贵州茅台为例，2024 年经营活动现金流量净额约 924.64 亿元，归母净利润约 862.28 亿元，比值为 **1.07 倍**。2023 年该比值约为 **0.89 倍**。单年覆盖情况无法证明盈利可持续。[年报第 5 页](https://static.cninfo.com.cn/finalpage/2025-04-03/1222993920.PDF#page=5) · [输入快照](evals/annual.csv)

## 不用密钥体验

下载源码，使用浏览器打开 [docs/demo.html](docs/demo.html)，点击右上角的“中文”。可切换三家公司、两个财年，查看来源和市盈率缺证示例。只有打开外部年报链接时需要联网。

如需重新生成演示或复算消融实验，在仓库根目录运行以下命令。首次安装依赖需要网络。

```sh
uv sync --locked --python 3.12
uv run --locked python -m evals.demo
uv run --locked python -m evals.phase5
```

## 启动账号版

准备 Python 3.12 和 Docker Compose v2。首次部署生成本地配置。

```sh
cp -n .env.example .env
python3 deploy/configure.py
```

编辑 .env，填写 A、B 两个模型的密钥。默认示例均使用 DeepSeek，可填同一个密钥。真实分析可能发送问题与财务上下文给供应商并产生费用。请勿填入敏感信息。

```sh
docker compose --env-file .compose.env --env-file .env build migrate
docker compose --env-file .compose.env --env-file .env up -d --no-build web worker
docker compose --env-file .compose.env --env-file .env ps -a
docker compose --env-file .compose.env --env-file .env exec web python -m src.storage.accounts alice
```

按提示设置密码，在 [127.0.0.1:8899](http://127.0.0.1:8899) 登录。请保持该主机名，登录会核对来源。输入 600519 和 2024，尝试以下三种请求。

| 研究问题 | 输出 |
|---|---|
| 营收同比增长率是多少？ | 本地匹配并查询年度证据 |
| 经营现金流能否覆盖归母净利润？ | 模型选择指标，程序计算覆盖倍数 |
| 留空 | 五维报告和综合核验 |

在线数据覆盖与冻结快照可能不同。Markdown 适合阅读，JSON 包含证据和步骤，Excel 沿用财报表格。保留 .compose.env 和数据库卷，停机可运行 `docker compose --env-file .compose.env --env-file .env down`。详见[单机部署与故障恢复](docs/architecture/phase-1.7/README.md)。

[本地 CLI、批量分析与 PDF 入口](docs/SYSTEM.md#本地命令行)

## FinAgent-Bench 评测结果

[60 道年报题](evals/questions.json) · [20 道补充题](evals/phase5_cases.json) · [评测方法](docs/architecture/phase-5/README.md) · [逐题结果](docs/architecture/phase-5/scores.json)

开发集覆盖贵州茅台、美的集团、比亚迪 2023 和 2024 两个财年，另用格力电器的 20 道问题测试路由。每题最多调用一次规划模型，后续最多执行六步本地工具。路由按模式和有序目标精确匹配，符合预期的拒答也计入。

| 规划策略 | 意图匹配 / 80 | 模型调用 | 已知 Token |
|---|---:|---:|---:|
| 仅规则 | 51 | 0 | 0 |
| 原模型规划，含范围预检 | 79 | 78 | 29,128 |
| 混合规划，固定输出回放 | 79 | 50 | 19,862 |
| 混合规划，独立实跑 | 80 | 50 | 21,972 |

混合规划减少 **28 次模型调用**。固定模型输出时，意图匹配数保持不变。独立实跑的 Token 用量下降 **24.6%**，多匹配的一题来自模型输出波动。

| 测量项目 | 实测结果 |
|---|---|
| 原 60 题的回答质量 | 36 道通过数值或方向及来源检查，6 道缺证，18 道超出范围 |
| 同一批 20 道补充题的规划耗时 | 中位数 862 → 818 毫秒，P95 为 1,530 → 1,409 毫秒，不含排队、取数和后续执行 |
| [六份完整报告](docs/architecture/phase-4.6/scores.json) | 55 次调用，155,965 Token，每份耗时中位数 17.82 秒。两种流程在共同数值题上均为 20/20 |
| 证据故障注入 | 24 个故障样本均拦截了受影响的净利润和现金流覆盖倍数 |
| [离线回归](evals/baseline.py) | 9 类场景各跑 5 次，45/45 通过，覆盖超时、格式错误、未来数据等情况 |

### Token 消耗

| 工作负载 | 输入 Token | 输出 Token | 总 Token | 每题或每份平均 Token |
|---|---:|---:|---:|---:|
| 原模型规划，80 题 | 21,937 | 7,191 | 29,128 | 364.10 |
| 混合规划，80 题 | 14,146 | 7,826 | 21,972 | 274.65 |
| 完整报告，6 份 | 107,542 | 48,423 | 155,965 | 25,994.17 |

规划均值包含本地处理的问题，不含后续报告生成。完整报告单独统计，输入已包含 86,272 个缓存命中 Token，不重复累加。规划日志缺少缓存拆分，推理 Token 已计入输出。

安装依赖后，可从[用量明细](docs/architecture/usage.json)离线复算，无需模型密钥。

```sh
uv run --locked python -m evals.phase5
uv run --locked python -m evals.token_usage
```

## 工程验收

按 [英文首页中的验收命令](README.md#verify-a-checkout) 可运行 PostgreSQL 集成测试、浏览器回归、离线故障场景以及独立 Compose 验收。验收使用临时数据，无需调用真实模型。

[实验方法与限制](docs/architecture/phase-5/README.md) · [逐题结果](docs/architecture/phase-5/scores.json) · [工程里程碑](docs/PROGRESS.md)

仅供研究。历史快照可能包含追溯调整，公告时点尚未核实，定性判断需要人工复核。系统没有交易执行功能。

## 许可

项目代码沿用 [MIT](LICENSE)。第三方数据与引用的财报遵循各自的使用条款。
