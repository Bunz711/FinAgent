# Phase 1.3 · 谁能看这份报告

Alice 生成了一份报告。Bob 是行业基准管理员，也知道这份报告的编号。他能修改共享的行业 ROE 基准，但打开 Alice 的报告会得到 404。授权取决于操作和资源归属，管理员只多一项维护共享基准的权限。

## 从登录到查询

1. [登录接口](../../../web/auth.py)校验站点来源和密码。[账号模块](../../../src/storage/accounts.py)生成随机会话令牌，浏览器用 Cookie 携带，PostgreSQL 保存摘要和 8 小时的固定到期时间。
2. [Web 入口](../../../web/server.py)每次从会话查出仍启用的用户和当前角色。URL 中自行填写 owner_id 不会改变身份。共享 API_TOKEN 在账号模式下无效。
3. 新任务在创建时绑定用户 UUID。后台线程显式传递这个 UUID。[历史仓储](../../../src/storage/postgres.py)把用户条件写进 SQL，按编号读、删时也检查归属。进程内的取消与导出单独检查任务所有者。
4. 退出会删除本次会话。已经打开的事件流每隔约 5 秒复查，发送最终报告前再查一次。退出不能撤回已发送的数据，也不会自动取消后台任务。

| 操作 | 本人 | 其他账号，含管理员 |
|---|---|---|
| 历史列表、运行数 | 只统计本人 | 看不到这条记录 |
| 读、删历史 | 允许 | 404 |
| POST 取消、导出 Markdown / Excel / JSON | 按任务状态处理 | 404 |
| 读取行业基准 | 允许 | 允许 |
| 修改或删除行业基准 | 仅管理员 | 仅管理员 |

未登录访问受保护接口返回 401。普通用户写共享基准返回 403。账号模式关闭数据抓取后的自动基准写入，避免普通分析间接修改共享配置。行业基准是财务指标参考值，与衡量 Agent 表现的评测集分开管理。

## 在本机启用

默认 local 保留单机体验。仅设置数据库地址会切换历史存储，仍共用本地身份。验证多用户功能请先准备独立 PostgreSQL 数据库，在仓库根目录安装项目依赖，并在同一个终端导出 FINAGENT_DATABASE_URL。以下地址仅为本机示例。Web 和分析 CLI 会读取根目录 .env 并覆盖同名环境变量，迁移与建号命令直接读终端环境，请先核对两处配置。

```bash
export FINAGENT_DATABASE_URL=postgresql+psycopg://localhost/finagent
export FINAGENT_AUTH_MODE=accounts
export FINAGENT_ORIGIN=http://localhost:8899
.venv/bin/python -m alembic upgrade head
.venv/bin/python -m src.storage.accounts alice
.venv/bin/python -m src.storage.accounts bob --admin
.venv/bin/python -m src.main --username alice --history
.venv/bin/python -m uvicorn web.server:app --host 127.0.0.1 --port 8899
```

建号时交互输入 15–256 个字符的密码。浏览器打开 http://localhost:8899 ，在两个独立浏览器配置中分别登录。主机名需与配置一致。非回环站点要求 HTTPS，代理需保留正确的 Host。手动发起分析会消耗模型额度。

旧本地历史不会自动归给新账号。若需回退，先停止对外服务，在本地恢复 local 配置并重启。已建账号时迁移拒绝删除凭据表。不要将单机模式暴露给多用户。

## 验证与局限

[集成测试](../../../tests/test_postgres.py)使用临时 PostgreSQL 和 FastAPI TestClient，覆盖过期、禁用、退出、同源限制、跨账号访问、流式撤销和 CLI 查询。运行完整测试需安装 pgserver，核对测试摘要是否有跳过。测试用固定分析结果，无需付费模型。

- 账号通过有数据库访问权的运维命令创建。CLI 适合可信主机，不能把数据库凭据分发给普通终端用户。应用层隔离不约束直接 SQL 或本机文件访问。
- 登录频率限制按进程计算，每 IP 每分钟 10 次。任务、取消信号和并发上限也仍在单进程内。部署多个进程前需验证[任务调度方案](../../adr/0003-dispatch.md)。
- 当前仅验证服务端接口和脚本语法，未在真实浏览器中走完登录、分析和退出。此阶段不涵盖企业 SSO、完整审计日志或事件回放。

设计依据见 [ADR 0004](../../adr/0004-ownership.md)。[离线回归原始结果](offline.json)记录了固定输入下的工作流行为，不衡量数据库并发或真实模型开销。
