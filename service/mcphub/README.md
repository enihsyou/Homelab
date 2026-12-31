# MCPHub

客户端使用 Bearer Token 连接 `https://mcphub.home.kokomi.site/mcp/$smart/shared`。PowerShell 中用单引号保留 `$smart`。Claude Code 设置 `alwaysLoad: false`。

在 [管理后台](https://mcphub.home.kokomi.site/) 维护私有分组 `shared`。调整前先核对线上分组和上游配置。实际启用范围以线上配置为准。

## Shared 工具取舍

分组固定展示三个网页搜索工具和两个私有记忆工具。客户端入口另有 `search_tools`、`describe_tool`、`call_tool`。固定工具会增加每次列出的参数和描述，按需工具主要影响检索结果。常用且用途明确的工具才固定，低频但有独特价值的工具按需保留。短期零调用不足以决定停用。

### 搜索与网页阅读

Shared 的工具发现和选用规则统一维护在 dotfiles 全局 `AGENTS.md` 的「工具发现」中，分组 Instructions 留空。部分客户端不会主动把 `initialize.instructions` 交给模型，按需工具的描述也要检索后才可见。全局规则让模型在首次检索前就知道该找什么。

| 用途 | 工具 | 选择依据 |
| --- | --- | --- |
| 固定搜索 | `tavily-tavily_search` | 时效事实、新闻、时间范围、限定域名 |
| 固定搜索 | `exa-web_search_exa` | 按语义找技术文档、代码示例或特定页面 |
| 固定搜索 | `parallel-web_search` | 围绕同一研究目标组合多个检索词 |
| 按需阅读 | `exa-web_fetch_exa` | 批量读取 Markdown，长文按返回的 `offset` 续读 |
| 按需摘录 | `parallel-web_fetch` | 用 `objective` 定位长文中的证据，隐藏 `full_content` 避免整篇进入上下文 |
| 按需识图 | `minimax-understand_image` | 给缺少视觉能力的客户端提供图片理解和 OCR |

五家提取工具都能读出 Docker Compose 启动顺序文档和中文 Promise 教程的关键内容。测试 RFC 9110 时，Exa 能续读，Parallel 能按问题找到 404 的定义，全文模式则返回约 47.6 万字符。Tavily 和 TinyFish 没命中目标章节，Firecrawl 超时。这组样本只覆盖公开技术文档。

- 2026-12-31 在 MCPHub 禁用了 TinyFish 上游和 MiniMax 的 `web_search`，保留 MiniMax 识图和 OCR。此前 Shared 已排除这两项。MiniMax 搜索在 12 月 18–21 日的 32 次调用中超时 8 次。
- Firecrawl 保留上游配置，未加入 Shared。需要选择器、截图或复杂页面抓取时，用实际目标页复测再启用。
- Parallel 已改用 OAuth。核对调用记录时先看 Run History，再到 Billing → Usage 核对费用。本次实测搜索返回 1 次用量，费用为 0 美元。

### 行情与监控

- 富途（14 个，`quote:read`）用于短线复盘。最近 N 根用 `quote_cur_kline`，最后一根可能尚未收盘。指定区间用 `quote_history_kline`。保留交易日、复权、筹码分布、资金流、板块、证券信息和批量快照，另保留 `stock_snapshot` 提示词。实时行情走其他 API，不固定报价。期权、排行榜、逐笔、盘口、财报和评级不在当前分析范围内。
- Grafana（14 个）只读查询数据源、Prometheus 指标、看板和告警。优先读摘要、面板查询或指定字段，按需取完整 JSON。修改看板用管理员权限的 GCX。文档、注解和版本历史暂不开放，需要截图时先确认已部署 Image Renderer。

### 调整与验证

先区分分组白名单、固定展示和上游设置。只调整 Shared 的启停时改分组。Description 和 `hiddenParams` 会影响引用该工具的所有分组。描述写清选用条件，保留必要的中英文检索词。只隐藏可选参数，保留分页、时间范围等关键控制项。本次重写了 34 个描述，隐藏了 35 个参数。

改完用新会话确认全局规则已加载，`initialize.instructions` 只保留网关默认说明，再检查 `tools/list` 的固定工具及参数。用 `search_tools` 试搜「历史K线」「最近 N 根K线」「网页正文提取」和 `grafana alert`，确认首选分别为历史 K 线、最近 K 线、Exa 正文和 Grafana 告警。只有前三项直接带参数定义，其余先用 `describe_tool`。调用时传结果中的完整 `toolName`。

### 私有记忆检索

[QMD](../qmd/README.md) 仅在私有 `shared` 中固定展示 `qmd-memory_search` 和 `qmd-memory_get`。将分组内 `qmd` 的 `tools` 与 `pinnedTools` 都设为 `["memory_search", "memory_get"]`，新连接的 `tools/list` 应直接列出这两个工具。使用独立网络 `qmd_mcp`，首次启动 MCPHub 前需创建该外部网络（已有 QMD 部署可复用）。MCPHub 和 QMD 接入该网络，向量库仍留在原网络。

## 部署与维护

在管理后台 Intelligence 中开启智能路由和渐进式披露。选择 OpenAI 兼容接口，填写硅基流动地址 `https://api.siliconflow.cn/v1` 和 API Key，模型使用 `BAAI/bge-m3`，维度为 1024，编码为 `float`。工具描述及检索词会发送到硅基流动。pgvector 连接由 Compose 的 `DB_URL` 提供。

首次部署到 kokomi 时需安装 OpenSSL，运行 `task init` 生成管理员和数据库密码、创建数据卷并启动服务。随后通过管理后台或 API 配置智能路由、创建私有 `shared` 分组、添加上游、授权并固定工具。为客户端签发仅允许访问 `shared` 的 Bearer Token，直接保存到客户端。

AI 在本仓库管理 MCPHub 时，可用 `admin` 和本地 `.env` 的 `ADMIN_PASSWORD` 向 `https://mcphub.home.kokomi.site/api/auth/login` 发送 POST 请求（JSON 字段 `username`、`password`），将返回的 `token` 放入后续请求的 `x-auth-token` 头。用 `/api/groups` 管理分组，`/api/servers` 管理上游，`/api/auth/keys` 管理客户端令牌。登录令牌只保留在内存中，避免输出凭据或完整响应。

日常运行 `task up`。更新时运行 `task pull`，通过 [共享拉取任务](../Taskfile.yml) 拉取 MCPHub 和 pgvector，分别重标记为 `samanhappy/mcphub:latest` 和 `pgvector/pgvector:pg17` 后更新容器。

技能由客户端通过 Skillshare 分发。`shared` 使用默认的 `native` 模式，无额外的技能发现指令。

外部卷 `mcphub_data` 保存线上配置 `/data/mcp_settings.json`。备份该卷和本地 `.env`，两者均含敏感凭据。
