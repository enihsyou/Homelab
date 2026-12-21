# MCPHub

客户端使用 Bearer Token 连接 `https://mcphub.home.kokomi.site/mcp/$smart/shared`。PowerShell 中用单引号保留 `$smart`。Claude Code 设置 `alwaysLoad: false`。

在 [管理后台](https://mcphub.home.kokomi.site/) 维护 `shared` 分组。固定 Tavily、Exa 和 Parallel 三个付费搜索工具。分组 Instructions 引导模型先选一个搜索引擎，结果不足或需要交叉验证时再切换。时效事实、新闻和域名过滤用 Tavily，技术文档和示例用 Exa，多角度研究用 Parallel。已知 URL 时直接用 Exa 分段读正文，或用 Parallel 按目标摘录长文。

其余工具按需发现。MiniMax 用于图片理解，富途（`quote:read`）用于行情复盘，Grafana 用于只读查询和告警检查。修改看板使用有管理员权限的 GCX 命令行。工具描述和隐藏参数在上游服务的工具设置中维护，对引用该工具的所有分组生效。

在管理后台 Intelligence 中开启智能路由和渐进式披露。选择 OpenAI 兼容接口，填写硅基流动地址 `https://api.siliconflow.cn/v1` 和 API Key，模型使用 `BAAI/bge-m3`，维度为 1024，编码为 `float`。工具描述及检索词会发送到硅基流动。pgvector 连接由 Compose 的 `DB_URL` 提供。

首次部署到 kokomi 时需安装 OpenSSL，运行 `task init` 生成管理员和数据库密码、创建数据卷并启动服务。随后通过管理后台或 API 配置智能路由、创建私有 `shared` 分组、添加上游、授权并固定工具。为客户端签发仅允许访问 `shared` 的 Bearer Token，直接保存到客户端。

AI 在本仓库管理 MCPHub 时，可用 `admin` 和本地 `.env` 的 `ADMIN_PASSWORD` 向 `https://mcphub.home.kokomi.site/api/auth/login` 发送 POST 请求（JSON 字段 `username`、`password`），将返回的 `token` 放入后续请求的 `x-auth-token` 头。用 `/api/groups` 管理分组，`/api/servers` 管理上游，`/api/auth/keys` 管理客户端令牌。登录令牌只保留在内存中，避免输出凭据或完整响应。

日常运行 `task up`。更新时运行 `task pull`，从 `docker.sparkcr.cn` 拉取 MCPHub 和 pgvector，分别重标记为 `samanhappy/mcphub:latest` 和 `pgvector/pgvector:pg17` 后更新容器。

技能由客户端通过 Skillshare 分发。`shared` 使用默认的 `native` 模式，无额外的技能发现指令。

外部卷 `mcphub_data` 保存线上配置 `/data/mcp_settings.json`。备份该卷和本地 `.env`，两者均含敏感凭据。
