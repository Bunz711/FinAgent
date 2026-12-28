# 0002 · PostgreSQL 保存任务事实

**采纳，已在 1.2 实施历史存储。** API 和独立 Worker 需要共享事务、条件更新和所有者查询。SQLite 可以继续承担本地旧记录读取；JSON 文件便于读写单个行业配置，但跨进程更新和关系约束需要额外协调。

采用 PostgreSQL + SQLAlchemy + Alembic。状态、属主和查询字段建关系列，原始结构化结果放 JSONB，报告引用与完成事件同事务。事务中不等待推理。保留无标签旧数据，导入只读副本并先放入隔离区。维护迁移、连接池与备份是新增成本。

验证空库升级、迁移往返、重复导入、双写冲突和断电前后对账。发现历史数量、关键信息或归属不一致即停止切流，保留原库。

## 实施记录

[Phase 1.2](../architecture/phase-1.2/README.md)采用同步 SQLAlchemy Core、psycopg 和 Alembic。CLI 与已有分析线程均为同步调用，历史接口由 FastAPI 在线程池执行。先用参数化 SQL 明确查询范围和提交边界。任务调度上线前保留 SQLite 默认入口与单用户 PostgreSQL 可选模式。
