# 后端演进与验收

以下描述目标。阶段实施以[开发进度](../PROGRESS.md)和测试为准。

```mermaid
flowchart LR
  Web --> API[FastAPI]
  API --> App[任务应用服务]
  CLI --> App
  App --> DB[(PostgreSQL)]
  Worker -->|领取和续租| DB
  Worker --> Run[单次分析服务]
  Run --> Graph[LangGraph]
  Graph --> Tools[财务工具和模型]
  Worker -->|提交结果和事件| DB
  DB --> SSE[按序回放]
  SSE --> Web
```

## 数据与状态

| 表 | 关键约束和查询 |
|---|---|
| users | UUID 主键，外部 issuer 与 subject 组合唯一 |
| tasks | owner_id + idempotency_key 唯一，另存输入摘要；历史索引 owner_id、created_at、id；待领取索引状态、available_at、id |
| attempts | task_id + attempt_no 唯一，记录租约、Worker 和预算消耗 |
| events | task_id + seq 主键，按游标重放；仅保存脱敏进度和终态 |
| runs | UUID 主键，关联尝试；保留原 run_id、Markdown、结构化 JSON、用量缺失标记 |

1. 认证后提交。相同用户和幂等键且请求内容相同返回原 task_id，输入不同返回 409。提交事务内写任务与首条事件，提交后返回 202。
2. queued → running。领取事务内递增 attempt_no 并设租约，提交后再调用模型。心跳仅能延长当前未过期租约。
3. running → completed / partial / insufficient / failed / timed_out。完成时以当前尝试号和有效租约作条件，结果、终态和事件同事务持久化；更新零行的旧尝试必须回滚。五维齐备且发布核验通过才能标完成。部分缺失或未验证不得当作完整报告交付。
4. queued 可直接取消；running → cancelling → cancelled。取消成功后晚到结果不能发布。崩溃时按租约清理，取消中的任务不得重新领用。
5. 可重试故障且预算足够时回到 queued 并延迟可领取时间。解析纠错留在图内，供应商调用和任务重试共享上限。已花费但未回传用量的请求标记未知，无法保证外部扣费恰好一次。

## 交付切片

| 阶段 | 改动 | 验收 |
|---|---|---|
| 1.1 | 提取单次分析服务、配置和本地准入控制 | CLI/Web 同一调用约定；离线回归与并发边界测试 |
| 1.2 | PostgreSQL、SQLAlchemy、Alembic 和 SQLite 导入 | 空库升级、重复导入、历史行数与内容对账、回滚演练；无属主历史隔离 |
| 1.3 | 身份和所有者授权 | 两用户接口矩阵，无越权 |
| 1.4 | 独立 Worker、租约和任务表 | 20 个可接受任务全部入队，3 个活跃，重复提交与抢占后只发布一份结果 |
| 1.5 | 全局并发、模型配额、缓存 | 测限流、缓存范围、重试放大；仅在指标支持时加 Redis |
| 1.6 | v1 任务接口和 SSE | 断线续传、终态回放、取消竞态；旧 Web 按兼容窗口迁移 |
| 1.7 | Compose、CI 和安装验证 | 从干净环境启动并跑隔离测试与回归 |

每次交付分开记录正确性、质量、吞吐和成本。排队后应报告提交成功率、等待、最终完成率和截止时间达标率。旧版 108 个字段只衡量转述。对比时固定输入、并行度与用量口径，另报文本缺陷。运行旧版评分应切到基线标签的独立副本，工作分支改动源码会触发旧版锁检查。
