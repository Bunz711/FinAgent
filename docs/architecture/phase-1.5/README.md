# Phase 1.5 · 模型调用配额与公共数据缓存

## 哪些入口生效

账号模式下，独立 Worker、网页原分析接口和可信 CLI 都使用同一个 PostgreSQL 模型配额池。1.4 的 3 个任务槽位仍只管新队列。默认 local 模式和直接调用图的离线评测保留原行为，不能用它们验证跨进程限流。

运行前安装更新后的依赖，停止旧服务，按 [1.3](../phase-1.3/README.md) 配置同一数据库，执行 `.venv/bin/python -m alembic upgrade head`，然后按 [1.4](../phase-1.4/README.md) 启动。迁移 0004_model_limits 新增两张表，已有用量记录时拒绝删除。未迁移的数据库无法正常执行账号模式的模型调用。

## 开发默认值

| 字段 | 默认 | 到达上限时的处理 |
|---|---:|---|
| concurrency | 6 | 在本地等待空位，最长约 30 秒 |
| owner_concurrency | 4 | 同一账号的任务和入口合计，等待时检查取消 |
| rpm | 60 | 最近 60 秒内已获准的调用达到上限，新请求立即被拒绝 |
| calls_per_analysis | 24 | 单份分析含工具循环、修复和综合结论的总次数，耗尽后停止派发 |

这些值用于开发演练，未根据付费账户限额调优。授权运维可在数据库中查看 `SELECT * FROM model_policy`。例如在测试库执行 `UPDATE model_policy SET concurrency=3, owner_concurrency=2` 能复现并发测试条件，后续准入即时使用新配置。调低上限不打断已发出的调用。

## 一次调用如何计数

[模型入口](../../../src/models/analysis_context.py)在 tracer 开始计时之前请求[配额](../../../src/storage/model_limits.py)。短事务锁定策略行，Worker 额外检查任务归属、当前尝试和租约。拿到名额才会生成调用记录和模型 span。并发等待计入分析总时间，不计入模型 span。模型请求租约为 180 秒，每 60 秒续期。流式请求持续占位至最后一个分片或异常结束。进程崩溃后，下次准入清理过期占位。

账号模式的 Web 和 CLI 用 run_id 关联 analysis_id，队列用 task_id 和 attempt_no 关联。下面的查询供可信运维在数据库内对账。已知 token 只统计供应商回传值，存在 unknown_calls 时不能据此报告完整费用。

```sql
SELECT analysis_id, count(*) AS admitted,
       count(*) FILTER (WHERE input_tokens IS NULL) AS unknown_calls,
       sum(input_tokens + output_tokens) AS known_tokens,
       count(*) FILTER (WHERE outcome='limited') AS provider_429
FROM model_calls
GROUP BY analysis_id;
```

本地拒绝不会创建模型 span。请求获准后如果在发送前崩溃，也可能留下未知用量。按请求次数限制无法精确控制每分钟 token 或金额。配额池记录不保存提示词、API 密钥或原始模型输出。当前没有自动清理调用表的保留策略。数据库失联时无法批准新的调用，已在途的请求仍可能继续。

## 缓存边界

- [公共行情](../../../src/data_fetcher/akshare_fetcher.py)按数据接口、股票和实际请求参数分键。全期原始报表可以跨年份复用，读取后按目标年筛选。带起始年份的财务指标接口按年份分键。冷启动时同键只让一个进程回源，等待者拿锁后复查文件。空表、异常不写入。AKSHARE_CACHE_TTL=0 同时禁用长周期缓存。
- [共享行业基准](../../../src/tools/calculator.py)由管理员维护，同机各进程可见最新原子替换结果。缓存目录保留原有 pickle 格式，只能由可信进程写入。文件锁不覆盖各主机独立磁盘。
- 用户报告、PDF 提取内容、模型响应没有进入上述公共行情缓存。CLI 下载目录与本机日志仍受主机文件权限约束。共享缓存不会修复财报时间边界问题。

## 验收记录

运行 `.venv/bin/python -m pytest tests/test_model_limits.py -s`。需要 pgserver==0.1.4，测试使用临时 PostgreSQL、脚本模型和模拟 HTTP，未访问真实供应商。[测试实现](../../../tests/test_model_limits.py) · [运行摘要](limits.json) · [离线工作流回归](offline.json)

| 实验 | 结果 |
|---|---|
| 6 进程、2 用户，测试策略全局 3、个人 2 | 同时批准 3 个，两个用户分别占用 2 和 1 |
| 成长性第一次返回非法 JSON | 额度 24 时共调用 7 次，额度 5 时只调用 5 次并保留部分报告 |
| 模拟 HTTP 429 | SDK 发出 1 次请求，另一路模型在冷却期被拒绝 |
| 模拟流式用量 | 输入 90、输出 10，缓存命中 60 包含在输入中，合计 100 |
| 脚本模型不返回用量 | 7 次及 5 次实验分别保留 7 和 5 条未知用量 |
| 4 进程同时读取同一公共冷缓存 | 上游只执行 1 次 |
| 等待名额时取消或超时 | 不创建模型 span，不消耗新名额 |

这些测试验证限额与记账逻辑，未测真实推理时延、账单金额或长期高负载下的公平性。离线质量回归仍有两项失败，分别是综合结论错报和未来数据泄漏。
