# 0004 · 所有资源由服务端确定所有者

**采纳约束。** 共享 Token 可以保护单机入口，不能表达用户身份。应用层从已验证身份取得 owner_id，不信任请求中自报的用户编号。仓储强制携带 owner_id 查询任务、历史、事件与导出；不可见资源返回 404。公共行情缓存和用户文档分区。行业基准更新属于单独管理权限。

浏览器优先评估同源受保护会话与写请求防伪，CLI 使用请求头令牌。身份供应商留到 1.3 选择。旧查询令牌仅在过渡期保留，日志不得记录其值。测试未认证、跨用户、过期会话和无归属旧记录，防止通过事件或导出绕过详情授权。

## 1.3 实施决策

本节取代上段的身份接入设想。账号模式由运维人员在 PostgreSQL 创建账号。分析会消耗模型预算，暂不开放自助注册。浏览器使用随机会话，数据库只保存令牌摘要。每次请求查询会话、账号状态和角色，多一次数据库读取换来主动退出、禁用账号和角色变更在下次请求生效。若以后接入企业 SSO，可将外部 issuer 和 subject 映射到现有 users.id。

现有 CLI 在本机直接调用应用服务，没有 HTTP 请求。它在终端验证密码后使用同一个用户 UUID。仅在可信环境运行 CLI，持有数据库凭据的人能绕开应用层检查。远程客户端令牌留到引入 HTTP 客户端时设计。

密码使用 Argon2id，内存 19 MiB、迭代 2 次、并行度 1，参数参考 [OWASP 密码存储指南](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html)。浏览器使用 HttpOnly、SameSite=Strict 和 HTTPS 下的 Secure，参考 [OWASP 会话指南](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html)。写操作校验固定站点的 Origin 和 Host，启动分析的 EventSource 兼容同源 Fetch Metadata，参考 [OWASP CSRF 指南](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html)。

[配置、权限矩阵与局限](../architecture/phase-1.3/README.md)
