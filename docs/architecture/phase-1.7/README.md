# Phase 1.7 · 可复现安装与单机部署

## 先验收，不接付费模型

在仓库根目录运行，需 Docker Compose、Python 3.12 和能下载依赖的网络。测试会自动选择一个回环端口。

```bash
docker build -t finagent:local .
python3 deploy/smoke.py
```

[验收脚本](../../../deploy/smoke.py)为每次运行生成独立项目名和数据库凭据，跳过本地 .env。它用[测试覆盖配置](../../../deploy/smoke.yaml)挂载脚本模型和固定行情，保留真实的 Worker 主循环、LangGraph 工作流和数据库。验收完成后只清理本次项目的容器、网络和卷。生产镜像不含模拟模型、测试样本或个人数据。

## 接入自己的模型

准备好根目录的 .env，确认两路模型的密钥、模型名和地址与实际账户一致。建议先只开一个 Worker。以下命令中的 .compose.env 仅在首次初始化时生成。后续保留它，已经初始化的 PostgreSQL 卷不会因为修改环境变量自动更换密码。

```bash
python3 deploy/configure.py
docker compose --env-file .compose.env --env-file .env build migrate
docker compose --env-file .compose.env --env-file .env up -d --no-build web worker
docker compose --env-file .compose.env --env-file .env ps -a
docker compose --env-file .compose.env --env-file .env exec web python -m src.storage.accounts alice
```

建号会在终端提示输入两次密码。按需追加 --admin 授予行业基准维护权限。打开 http://127.0.0.1:8899 登录。请保留这个主机名，登录会核对站点来源。若端口被占用，先设置 FINAGENT_PORT 再启动。分析真实股票会消耗模型额度。

[Compose](../../../compose.yaml) 的 migrate、web 和 worker 使用同一镜像，构建定义集中在 migrate。若要启用三个消费者，给 up 命令添加 `--scale worker=3`。每个进程一次处理一个任务，最多同时持有三个有效分析租约。单独启动 Web 时任务可能一直排队。

| 服务 | 职责 | 如何判断正常 |
|---|---|---|
| db | PostgreSQL 16，内部网络可达 | TCP 就绪探针通过 |
| migrate | 使用非超级用户执行 Alembic | 退出码为 0，之后才启动应用 |
| web | 登录、任务提交、事件订阅与导出 | GET /readyz 返回 204，数据库或策略表不可用时返回 503 |
| worker | 领取分析、模型请求和结果发布 | 进程运行且测试任务能进入终态 |

Web 不接收模型密钥。这个部署使用账号模式 v1 接口，旧的直接模型调用入口没有配置服务商密钥。/readyz 只验证 Web 能读取策略表，不能推断 Worker 或供应商可用。测试项目还验证了数据库角色没有超级用户权限，应用进程不以 root 运行。

## 故障排查与回退

```bash
docker compose --env-file .compose.env --env-file .env logs --tail=60 migrate web worker
docker compose --env-file .compose.env --env-file .env down
```

- 先检查迁移退出码，再看 Web 和 Worker。认证失败时核对初始化卷与 .compose.env 是否配套。不要将包含凭据的完整 Compose 配置或未经检查的日志对外分享。
- 停机前暂停提交，等待活跃任务结束。down 默认保留卷。db-data 存账号、任务、事件、调用记录和报告，public-data 存公共行情和行业基准，traces 存运行日志。不要对真实项目使用 down -v。
- 变更前单独备份数据库、凭据及重要卷。当前阶段无新增数据库迁移，镜像回退前仍应确认旧代码支持当前 schema。已有业务数据时不强制降级。
- 当前部署面向单机回环访问。公网部署还需要 HTTPS 入口、密钥管理、最小化运行角色权限、备份恢复演练和持续监测。当前应用和迁移共用一个数据库角色。镜像基础标签随时间变化，依赖锁不保证基础操作系统完全相同。

## CI 复现

[GitHub Actions](../../../.github/workflows/ci.yml) 包含独立的离线测试与 Compose 部署任务。手动复跑离线部分可使用以下命令。

```bash
uv sync --locked --all-extras --python 3.12
.venv/bin/python -m playwright install chromium --only-shell
PATH="$PWD/.venv/bin:$PATH" sh deploy/ci.sh
```

[验收规则](../../../deploy/check.py)检查是否有跳过的测试、关键集成用例是否存在、9 个离线场景是否各跑 5 次。七个已通过场景出现新失败会阻断流程。综合错报与时间泄漏仍会报告，当前仅允许这两项已有缺陷。归档哈希验证不代表当前系统已通过全部质量检查。

安装包另行构建非编辑模式 wheel，切换到源码目录以外，检查 CLI 入口、Web 模块和五个页面或静态资源。数据库迁移与 Compose 操作仍需仓库内文件。

## 本次实测

代码版本 1a5463d。首次空环境解析到了 AKShare 1.20.88，缺少 stock_financial_abstract_ths，7 项测试失败。Python 3.11 和 3.12 改用原基线的 1.18.97，Python 3.10 保留兼容版本 1.18.88。后者未在本轮实测。镜像在构建阶段检查这个接口是否可调用。

| 检查 | 观察结果 |
|---|---|
| 从本地提交重新克隆，无 .env，Python 3.12.16 | 186 项通过，0 跳过，57.72 秒 |
| 归档验证 | 150 份基线文件通过哈希校验 |
| 非编辑模式 wheel | 仓库外可执行 finagent --help，可导入 Worker，Web 的五个资源可读 |
| Linux arm64 镜像、PostgreSQL 16、独立 Worker | 两次同键提交，1 个任务、1 次执行、1 份报告、6 次脚本模型调用、25 个事件 |
| 重启 Web | 原会话查询结果一致，JSON 导出内容一致 |
| [离线回归](offline.json) | 7/9 个场景通过，综合错报与时间泄漏各失败 5 次 |

[验收摘要](acceptance.json)记录本地结果。未推送 GitHub，未在托管 runner 上执行。验收过程未连接真实行情或模型供应商，不能据此推断生产吞吐、金额或外部服务可用性。
