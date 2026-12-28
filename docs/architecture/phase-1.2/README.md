# Phase 1.2 · PostgreSQL 历史存储与迁移演练

## 运行边界

未配置 FINAGENT_DATABASE_URL 时继续使用原 SQLite。CLI 和 Web 经 [应用服务](../../../src/application/analysis.py)运行，先完成模型推理，再将结果交给[历史存储接口](../../../src/application/history.py)。图内关闭本地保存，避免双写。直接调用图的兼容入口仍走 SQLite，保留离线评测隔离。Web 历史查询、删除走同步 FastAPI 端点，交给线程池。scripts 下的旧历史分析脚本仍只读 SQLite。

PostgreSQL 当前只有一个本地应用身份，CLI 和 Web 共用。仓储每次查询均带 owner_id，未认领的旧记录不会出现在用户历史中。身份认证和服务端身份映射属于 1.3。多用户上线前不能把本地身份视为权限系统。

## 一个事务能保护什么

[首个 Alembic 版本](../../../migrations/versions/0001_history.py)建立五张表。历史记录可先独立保存。任务调度尚未启用，tasks、attempts、events 供后续接入。

```mermaid
erDiagram
    users ||--o{ tasks : owns
    tasks ||--o{ attempts : starts
    tasks ||--o{ events : emits
    attempts o|--o| runs : produces
    users o|--o{ runs : owns
```

- **并发写入。** 原存储通过进程内锁顺序访问 SQLite，多个 Worker 不共享这把锁。PostgreSQL 在数据库端执行主键和唯一约束。每个任务只允许一条未结束的尝试。两个请求同时写一个 run UUID 时，冲突方报错并回滚，已有内容不被覆盖。
- **事务与可见性。** 默认读已提交下，普通查询在每条语句开始时取得可见快照。读者不应看到未提交的状态。并发写仍需考虑锁和约束，不能先查再写来保证唯一性。集成测试故意在状态更新和事件插入后制造索引冲突，确认改动一起回滚。
- **连接池。** 每个应用进程懒加载 SQLAlchemy Engine，常驻上限 5，可额外借 2 条，等待上限 5 秒。四个进程理论上可占 28 条连接，部署时需按总连接数和管理预留反推。模型调用期间不持有事务。推理完成但写库失败会报告错误，不会改写到 SQLite。当前仍缺少崩溃前的请求登记及恢复。
- **状态语义。** runs.status 保留旧 complete 字符串，另有 partial、insufficient、failed、cancelled。仅表示管线完成程度。complete 不能保证报告每项结论已核实。未来 tasks.status 的 completed 是独立任务终态，需要最终发布门检查。当前两者尚未联动。
- **身份与删除。** 旧记录以 legacy_id 去重、owner_id 留空。应用新记录用完整 UUID。若记录带 task_id 和 attempt_no，联合外键约束属主和执行尝试。删除历史不会删除任务或用户。没有自动开放认领入口。

## 部署和切换

使用已建好的独立空库与有相应权限的账号。先将 FINAGENT_DATABASE_URL 设为 PostgreSQL 连接地址，格式见 [.env.example](../../../.env.example)。Alembic 和导入工具只使用进程环境变量。Web 和 CLI 保留 .env 覆盖同名变量的旧规则，切换前核对两处指向相同目标。不要将带密码的地址写入版本库。

```sh
uv pip install 'SQLAlchemy>=2.0,<2.1' 'alembic>=1.13,<2' 'psycopg[binary]>=3.2,<4'
.venv/bin/python -m alembic upgrade head
.venv/bin/python -m alembic current
.venv/bin/python -m src.main --history
```

如有旧 SQLite，停止旧写入并制作包含 WAL 内容的一致备份。将 SQLITE_SNAPSHOT 指向备份副本。以下命令第一条会在数据库事务内演练后回滚，第二条才提交。

```sh
.venv/bin/python -m src.storage.import_sqlite "$SQLITE_SNAPSHOT"
.venv/bin/python -m src.storage.import_sqlite "$SQLITE_SNAPSHOT" --apply
```

导入器以只读模式打开源库，逐行对账源字段、Markdown 和解析后的 JSON 内容。相同旧 ID、相同内容视为重放；任何冲突或坏数据导致整批失败。隔离区可以通过以下只读查询核对。空历史列表不能用来判断导入失败。

```sql
SELECT count(*) FROM runs WHERE owner_id IS NULL AND legacy_id IS NOT NULL;
```

**回退。** 停止写入、保留 PostgreSQL 备份并对账切换后新增记录。移除进程和 .env 中的数据库地址，重启后应用恢复 SQLite。此操作不会自动反向同步新增报告。仅在空的演练库执行 alembic downgrade base。迁移脚本会拒绝删除有任务、报告或额外用户的库。不要使用降级操作代替数据恢复。

## 可复现验证

独立测试依赖 pgserver 仅供本机实验。使用 Python 3.12、PostgreSQL 16.2，initdb 建立临时目录，只监听该目录下的 Unix 套接字。每个测试使用单独数据库。测试结束关闭临时实例。未装 pgserver 时数据库用例会跳过，普通测试通过不能替代数据库验收。

```sh
uv pip install 'pgserver==0.1.4'
.venv/bin/python -m pytest tests/test_postgres.py -v
.venv/bin/python -m pytest
.venv/bin/python -m evals.baseline --repeat 5 --out /tmp/finagent-12-check.json
.venv/bin/python -m evals.v11.verify
```

[数据库测试](../../../tests/test_postgres.py)使用六份已归档年报结果构造旧库。未发现用户现存的 analysis_history.db，本次未迁移个人历史。验证 60 条并发读写、12 个同 ID 写入争抢、回滚、用户范围过滤、重复导入与冲突、直接停止并重启临时 PostgreSQL、真实 Web → 图 → 单次数据库写入。外部模型与数据接口使用固定响应。进程突然停止测试验证已提交内容保留、未提交内容消失，不涵盖整机断电和远程灾备。

[45 次离线回放](offline.json)中 7/9 个场景稳定通过。单维超时与多次 JSON 失败各 5/5 次留下 partial。空数据为 insufficient。综合错报和未来年份各 0/5，仍为已知安全门失败。未重新调用付费模型。
