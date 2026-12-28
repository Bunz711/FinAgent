# Phase 1.4 · 把分析任务交给独立 Worker

假设用户点击提交，服务器写完数据库后，网络断了。用户没有收到任务编号，重试会不会再跑一遍模型？如果 Worker 刚好在写报告前崩溃，又该怎么办？

这两个问题的处理方式不同。提交可以安全重试。执行能否重试，取决于是否已经进入可能付费的分析阶段。

## 从提交到发布

1. [API](../../../web/tasks.py) 只接受账号模式下的股票代码和可选年份。用户身份沿用 1.3 会话。客户端为一次提交生成一个 Idempotency-Key，网络重试沿用它。相同用户、键和参数返回同一个任务编号，换参数返回 409。按规范化后的 JSONB 内容直接比较。相同股票用不同键会产生不同任务。
2. [队列](../../../src/storage/dispatch.py) 同事务写 tasks 和首条 queued 事件。事务提交后才返回 202。此时尚未生成报告，Worker 不在线时任务仍会保留。
3. 每个 [Worker](../../../src/worker.py) 进程一次只处理一个任务。领取事务先拿 PostgreSQL 事务级咨询锁，清理失效尝试，再数未结束尝试。达到 3 个就返回空。否则按可运行时间、创建时间、编号选一条，用 FOR UPDATE SKIP LOCKED 跳过被锁的任务。提交后释放锁，再运行分析。事务使用 READ COMMITTED，等待锁的进程在下一条语句能看到前一进程已提交的尝试。
4. Worker 领取到 30 秒租约。进入分析前记录 execution_started_at，运行中每 10 秒续租。数据库时钟决定何时过期。每次写回都检查任务、尝试号、未关闭状态、租约。过期尝试不能自行恢复。
5. [分析服务](../../../src/application/analysis.py) 只计算，Worker 负责发布。关闭尝试、写报告、更新任务状态、追加事件使用同一事务。任一处失败都回滚。[唯一索引](../../../migrations/versions/0003_dispatch.py) 限制每个任务最多一份报告。管理员和其他用户仍无法读取或取消本人的任务。

### 为什么还需要一把数据库锁

单独锁任务行可以避免两人抢到同一条任务，但如果现在已有两条运行中，两名 Worker 可以同时读到 2，各自领取一条，最终变成 4。这里把计数和领取放在同一段串行操作里。代价是所有消费者争用这一小段事务，后续可用队列等待和空轮询数据判断是否需要调整。

### 取消、失联和降级

| 场景 | 结果 |
|---|---|
| 等待时取消 | 直接 cancelled |
| 已领取后取消 | 先 cancelling，开始前或收尾时确认取消。取消先提交就不再写报告，完成先提交就保留报告 |
| 进入分析前失联 | 其他 Worker 下次轮询到租约过期后允许一次接管。第二次失联转 timed_out |
| 已进入分析后失联 | 可能已经消耗额度，租约到期后转 timed_out，不自动重跑 |
| 取消中失联 | 租约到期后转 cancelled |
| 五维或综合输出不完整，已有部分结果 | partial。没有可用维度时 failed，数据不足走 insufficient |
| 结构完整但没有核验记录、核验未全通过或有检查警告 | partial。completed 只表示当前结构和已提取断言通过，不能证明综合结论中的每句话正确 |

取消和超时通过协作信号传给分析图。已经发出的外部请求可能继续执行。租约限制数据库内有效尝试数，不能保证供应商端的物理并发数或恰好扣费一次。所有 Worker 都停机时，过期处理要等下一个 Worker 启动。当前不提供多用户公平调度、队列容量和按用户预算。旧网页和 CLI 仍走原路径，不计入这 3 个名额。

## 本机复现

在仓库根目录按 [1.3](../phase-1.3/README.md) 准备数据库和账号。所有进程使用相同的数据库地址和 accounts 配置。先停旧进程，升级到 0003_dispatch。有未完成任务时禁止降级。

```bash
.venv/bin/python -m alembic upgrade head
.venv/bin/python -m uvicorn web.server:app --host 127.0.0.1 --port 8899
```

另开终端运行 `.venv/bin/python -m src.worker`，需要几个消费者就启动几个进程。该命令会处理队列中的真实任务，可能消耗模型额度。默认超时 600 秒，沿用 MAX_STREAM_SECONDS。

登录后在同源浏览器控制台操作。重复提交时复用同一个 key。任务完成后可以按 run_id 读取 /api/history/{run_id}。事件回放和网页接入留给 1.6。

```js
const key = crypto.randomUUID()
const submit = () => fetch('/api/v1/tasks', {
  method: 'POST',
  headers: {'Content-Type': 'application/json', 'Idempotency-Key': key},
  body: JSON.stringify({stock_code: '600519', year: '2022'})
}).then(r => r.json())
const {task_id} = await submit()
const path = '/api/v1/tasks/' + task_id
await fetch(path).then(r => r.json())
// 如需取消，执行 await fetch(path + '/cancel', {method: 'POST'})
```

## 不调用模型的验收

安装 pgserver==0.1.4 后运行 `.venv/bin/python -m pytest tests/test_dispatch.py -s`。测试自动创建临时 PostgreSQL，仅开放私有 Unix 套接字。无需运行真实 Worker。

[测试代码](../../../tests/test_dispatch.py)通过独立子进程调用真实领取与消费逻辑，替换分析引擎。6 个进程先同步竞争，全部完成首次领取后才允许执行。每份模拟分析等待 50 ms，测试空轮询间隔 10 ms，实际 Worker 空闲时等待 500 ms。按数据库里尝试的起止时间重建峰值。另测同键 20 次并发提交、终止已领取的进程、人工推进租约过期、旧尝试迟到、报告冲突回滚和运行中续租。

[三轮调度数据](queue.json)中等待时间包含冷启动进程和同步屏障，批次耗时从最早任务创建到最后尝试记录完成。该实验不测 HTTP 吞吐、真实推理延迟或模型成本，不能用于宣称相对旧版 HTTP 基线提速。[工作流离线回归](offline.json)单独记录原有质量场景。

| 轮次 | 完成数 | 活跃峰值 | 领取中位 ms | 排队中位 ms | 最长排队 ms | 批次耗时 ms |
|---|---|---|---|---|---|---|
| 1 | 20/20 | 3 | 2.86 | 659.09 | 836.38 | 900.34 |
| 2 | 20/20 | 3 | 3.83 | 638.42 | 822.41 | 887.3 |
| 3 | 20/20 | 3 | 4.24 | 634.55 | 818.22 | 878.12 |
