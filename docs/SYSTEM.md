# FinAgent · 系统设计与运行边界

[首页](../README.zh-CN.md) · [ADR](adr/README.md) · [版本记录](PROGRESS.md)

## 从提交到交付

账号版以 PostgreSQL 为任务和结果的持久化边界。登录后，浏览器带会话 Cookie 和 Idempotency-Key 调用 POST /api/v1/tasks。下例使用年度快照对应的公司和财年，线上实际结果受供应商数据影响。

```json
{"stock_code":"600519","year":"2024","question":"营业收入与经营现金流覆盖情况如何？"}
```

同一用户、同一键、相同参数返回原任务。参数变化返回 409，新任务超容量返回 429。浏览器断线后按任务编号和事件序号续读。用户关闭浏览器不会主动取消任务。

| 接口，均相对于 /api/v1/tasks/{task_id} | 用途 |
|---|---|
| GET 基础路径 | 查询任务状态和报告编号 |
| GET /events?after=0 | 读取 SSE 事件并按序号续传 |
| POST /cancel | 请求取消，已完成报告保留 |
| GET /trace | 查看排队、尝试轮次、已知用量和调用情况 |
| GET /export/markdown、/export/json、/export/excel | 获取有权读取的结果 |

[HTTP 接口](../web/tasks.py) · [调度事务](../src/storage/dispatch.py) · [Worker](../src/worker.py)

## 并发与故障

领取事务按全局上限和用户公平策略选择任务，跳过其他事务锁定的候选行。模型调用期间不持有领取事务。共享配额检查用户与全局并发、每分钟速率和单任务请求预算。发布时校验当前尝试轮次和租约，报告与终态共同提交。

| 现象 | 处理与代价 |
|---|---|
| API 重启 | 独立 Worker 可继续处理，恢复后从数据库查状态 |
| Worker 领取后失联 | 首次尝试且未标记执行时，可按取消状态和时限重新排队一次 |
| 执行开始后失联 | 回收后不自动重放分析，可能已付费却没有报告 |
| 供应商未提供用量 | 单列未知调用数，已知 Token 无法代表完整费用 |
| 数据缺失或核验失败 | 按指标拒答、隐藏不可靠结论或标记部分完成 |

没有跨系统恰好一次保证，也没有完整的跨 Worker 断点续跑。访问 /readyz 只验证 Web 与数据库就绪，Worker 和模型可用性需要通过测试任务确认。

## 数据路径

1. 取数后校验公司与财年。年度问答限定年末记录，核对原始值、单位与口径。相邻年度的派生记录保存两项输入。
2. [规划器](../src/application/planner.py)先做范围检查。明确单指标在本地选择目标，其他问题交给受约束的模型。模型不能指定预算或写入财务数值。
3. [工具执行](../src/application/brief.py)按目标顺序共享证据，最多六步。覆盖倍数需要正的归母净利润。完整报告进入[五维流程](../src/graph/graph.py)，综合前和发布前分别检查数字。
4. Markdown 与结构化输出随任务归属保存。离线演示只使用冻结输入，不读取账号、网络行情或用户数据库。

[证据口径](adr/0011-core-evidence.md) · [年报检索](adr/0012-filing-search.md) · [核验对照](architecture/phase-3.6/README.md) · [消融结果](architecture/phase-5/README.md)

## 部署选择

推荐的账号模式使用 Web、Worker、迁移容器及 PostgreSQL。旧单用户入口仍可使用 SQLite，缺少账号任务的隔离和恢复能力。单机 Compose 默认绑定回环地址。公网服务还需独立处理 TLS、凭据轮换、数据库角色分离、备份恢复、访问审计和报警。行情取自外部服务，需自行核对许可范围和接口可用性。

## 本地命令行

在仓库根目录按首页安装 Python 依赖，配置 .env 后运行。CLI 使用独立进程，单用户默认使用 SQLite。以下分析会调用外部供应商。PDF 输入可能包含敏感资料，提交前确认允许发送给所选模型。

```sh
uv run --locked finagent --help
uv run --locked finagent --stock 600519 --year 2024 --output report.md --json debug.json --excel report.xlsx
uv run --locked finagent --stocks 600519,000333 --output-dir build/reports
uv run --locked finagent --pdf annual.pdf
uv run --locked finagent --history 10
```
