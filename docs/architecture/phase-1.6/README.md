# Phase 1.6 · 网页提交与事件回放

账号模式下，一次分析从提交到展示由四个独立动作组成。用户点击开始只创建任务。Worker 即使没有浏览器连接也可以执行。页面刷新或网络恢复时继续订阅原任务，收到终态后按归属读取报告。

```mermaid
sequenceDiagram
    participant U as 浏览器
    participant A as FastAPI
    participant P as PostgreSQL
    participant W as Worker
    U->>A: POST /api/v1/tasks + Idempotency-Key
    A->>P: 新建任务与 queued 事件或匹配原任务
    A-->>U: 202 + task_id
    U->>A: GET /api/v1/tasks/{id}/events
    W->>P: 领取任务并记录 running
    A-->>U: id 1 queued、id 2 running
    Note over U,A: 连接中断，任务继续
    W->>P: 按序追加阶段事件
    U->>A: GET 任务快照，再订阅 events?after=2
    A-->>U: 从 id 3 续读
    W->>P: 原子写入报告、终态和最后一条事件
    A-->>U: status 终态
    U->>A: GET 任务快照，再按 run_id 获取历史报告
```

## 故障恢复

| 情况 | 页面行为 | 服务端约束 |
|---|---|---|
| 服务器已收单，浏览器未收到回执 | 提示手动重试，同一标签页、账号和参数沿用原键 | 返回原任务，不追加第二条 queued |
| 排队或运行中刷新页面 | 从 sessionStorage 恢复任务编号，从头回放进度 | 订阅只读，不执行分析 |
| 事件连接中断 | 先查询快照，若仍在执行则用最后收到的序号续订 | 只返回序号更大的事件 |
| 收到终态时网络中断 | 重新读快照，按 run_id 获取报告 | 已删除或他人的报告返回 404 |
| 登录失效 | 返回登录页 | 订阅循环复查会话，失效后停止推送 |
| 点击停止 | 提交取消后继续监听，以数据库终态为准 | 取消先提交时禁止迟到的报告写入 |

同一账号在不同标签页主动点击开始会形成独立提交。关闭标签页或禁用浏览器存储后，页面不承诺自动恢复。终态显示后清除本次恢复记录。当前没有跨设备任务列表。刷新页面会重新开始页面计时，性能评估请使用数据库时间戳。

## 事件协议

- [命令和订阅接口](../../../web/tasks.py)使用同一账号认证。GET /api/v1/tasks/{id} 返回 status、last_seq、run_id。GET /api/v1/tasks/{id}/events 接受非负整数 after 或 Last-Event-ID，二者同时存在时请求头优先。每条业务事件的 id 是该任务内的递增序号。
- status 描述任务状态，stage_start 和 stage_end 只含白名单阶段名称。[Worker](../../../src/worker.py)不向事件表写入 token、模型原文、工具参数或异常消息。[存储层](../../../src/storage/dispatch.py)检查归属、尝试号和有效租约，通过任务行锁串行分配序号。
- 如果请求游标超过最新序号，返回 409。终态已全部消费时返回 204。游标落在被清理的历史段、出现序号缺口时发送 reset，客户端读取当前快照。session_expired 和 reset 属于控制消息，不分配序号。
- [网页](../../../web/js/app.js)主动管理重新连接，忽略已处理序号。断开订阅不会请求取消。每次最多取 64 条，追平后约每秒查询一次，每约 15 个空轮询发一条心跳。查询间不占用数据库连接。订阅数增加时数据库读取会随之增加，尚未压测大量长连接，也没有自动清理事件。
- GET /api/v1/tasks/{id}/export/{fmt} 支持 markdown、json、excel。通过持久化报告生成下载，脱离 Web 进程的内存任务表。删除历史后下载失效。

## 本机验证

沿用 [1.5 的数据库和账号配置](../phase-1.5/README.md)，无需新增迁移。启动 Web 与至少一个 [独立 Worker](../phase-1.4/README.md)。只启动 Web 时账号任务会等待领取。local 模式仍使用原 GET /api/analyze，旧接口为兼容保留，直接调用旧接口不具备持久化重连能力。

自动化测试使用临时数据库和模拟分析引擎，无需启动真实 Worker 或提供模型密钥。安装测试可选依赖和无界面浏览器后，在仓库根目录运行以下命令。

```bash
uv pip install -e '.[dev,pgtest,browsertest]'
.venv/bin/python -m playwright install chromium --only-shell
.venv/bin/python -m pytest tests/test_events.py tests/test_task_browser.py
```

[服务端用例](../../../tests/test_events.py)覆盖断开重连、撤销会话、并发写入、过期尝试、游标缺口、跨用户隔离及三种格式的下载。[浏览器用例](../../../tests/test_task_browser.py)启动仅本机可访问的 Uvicorn 服务，阻止外部资源请求，验证登录、刷新、断流续读、JSON 下载、提交回执丢失后重试以及排队取消。未验证外部图表 CDN、反向代理或真实模型。

## 本次结果

提交 3e946bf 使用临时 PostgreSQL 16.2 和无界面 Chromium 完成全套回归，结果为 `185 passed in 26.80s`。首个任务经历排队刷新和运行中断流，浏览器从 after=2 继续订阅，期间只提交一次。第二个任务模拟提交回执丢失，刷新后手动重试复用原键，随后在排队中取消。数据库最终保留两个任务、一次执行、一份报告。

[离线回归](offline.json)每场景重复五次，仍有综合错报与未来数据泄漏两项未通过。未发起付费模型调用。
