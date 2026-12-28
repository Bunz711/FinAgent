# FinAgent 领域术语

| 术语 | 约定 |
|---|---|
| 研究任务 Task | 用户的一次请求，持有输入、所有者、幂等键和对外状态。旧 Web job 只在本进程可见。 |
| 执行尝试 Attempt | Worker 领取任务开始的一次执行。任务可重试，尝试号单调增加。 |
| 分析记录 Run | 一次工作流的输出和用量。现有 run_id 与 Web job_id 独立，迁移时保留两个标识。 |
| 证据 Evidence | 带有来源、字段口径、报告期、可见时间与版本的事实。营业总收入和营业收入单列。 |
| 行业基准 | 可复用的同行统计或人工配置，旧文件 industry_benchmarks.json 用于行业比较。 |
| 评测基线 | 固定协议下的输出和实验记录。v4.1.0-baseline 是归档标签，归档中的应用版本仍为 v4.0.1。 |
| 检查点 | LangGraph 的可恢复执行位置。任务的可观察事件和最终产物另行保存。 |

[架构审查](docs/architecture/current.md) · [演进设计](docs/architecture/target.md) · [决策索引](docs/adr/README.md) · [开发记录](docs/PROGRESS.md)
