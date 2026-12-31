# QMD 私有检索

在 [MCPHub](../mcphub/README.md) 的私有 `shared` 分组中提供三个只读工具。

- `qmd-memory_search` 只需一行 `query`，默认搜索全部记忆，返回最多 3 条摘录、日期和来源。用可选的 `collection` 限定集合。
- `qmd-memory_recent` 无需关键词，按时间倒序列出有效文档。可指定 `collection`、`since`、`until`（北京时间 YYYY-MM-DD，含首尾两天）和 `limit`（默认 10，最多 50）。`total` 为截取前的匹配数。查最近收录用默认 `by=indexed`，查某天的工作用 `by=activity`。返回时间为 UTC，后者取 Codex 文件名里的会话时间或其他文档的修改时间。入库时间取路径和当前内容首次入库时间中较晚者，复用已存在的内容时无法还原每次改写的时间。只读本地索引。
- `qmd-memory_get` 接收上述结果中的 `source`，可跨设备读取最近一次入库的正文，无需本机路径。默认返回 2,000 个字符，最多 4,000 个，续读时将 `next` 原样传给 `offset`。读取不调用模型。

```text
MacBook Pro               Windows
├─ Obsidian Vault         ├─ Obsidian Vault
├─ Persona (selected)     └─ Codex V2 summaries
└─ Codex V2 summaries                │
           │                         │
           └─────── Syncthing ───────┘
                        ↓
┌── Docker host / service/qmd ──────────────────┐
│      qmd-sync (Syncthing, receive only)       │
│          │                         │          │
│     qmd_receive               Sync events     │
│  (read-only mount)           (Unix socket)    │
│          ↓                         ↓          │
│              qmd (QMD SDK + MCP)              │
│        Index on sync + 30 min fallback        │
│       SQLite: full-text + vector index        │
│                                               │
│    MCP requests               Embeddings      │
└──────────┼─────────────────────────┼──────────┘
           ↑                         ↓
    MCPHub / shared             SiliconFlow
           ↑                    BAAI/bge-m3
      AI clients
```

[检索服务](qmd-mcp/) 从全文和向量搜索的前 20 个候选中，优先展示与首条同集合、覆盖相同关键词的较新记录。只有一个匹配词时仅比较前三条。多个词部分命中时，用已命中的词在本地全文索引补查，补入的摘录还需覆盖更多查询词。最多提升一条，保留原首条。Codex 摘要按文件名中的会话时间比较，其他文档按索引记录的修改时间比较，日期使用 UTC。查现行规则时仍需核对生效版本。

QMD 不使用查询扩写或模型重排。文档片段和检索词会发给硅基流动 `BAAI/bge-m3`，入库和读取时均不做凭据检测或脱敏。请在同步前排除敏感文件，查询中也请勿包含凭据。

## 同步与索引

[Syncthing](syncthing/) 使用官方镜像。先在接收端按下表配置只接收文件夹，再在源设备上共享。配对时核对双方设备 ID，手动指定接收地址 `tcp://<LAN_IP>:22000`。管理接口仅通过容器间的 Unix 套接字访问。

| 集合 | 源设备 | 文件夹 ID | 接收目录 |
| --- | --- | --- | --- |
| Obsidian | Mac 和 Windows 共享的同一笔记库 | 沿用现有 ID | `/receive/vault` |
| Persona | Mac，复用 `~/.dotfiles` | `dotfiles` | `/receive/dotfiles` |
| codex-mac | Mac，只发送 | `qmd-codex-mac` | `/receive/codex-mac` |
| codex-windows | Windows，只发送 | `qmd-codex-windows` | `/receive/codex-windows` |

两台电脑的 Codex 各自只共享 `~/.codex/memories_v2/rollout_summaries`。笔记和对话摘要按[忽略规则](syncthing/markdown.stignore)保留 Markdown。源端删除会传播，恢复依靠源端备份。

Persona 复用 Mac 上的 `dotfiles` 共享，避免重复监听子目录。[集合清单](qmd-mcp/folders.json)同时控制接收端下载范围和 QMD 索引范围。默认收录共享档案 `personas/USER.md`、共享世界书 `personas/lore/*.md` 和 `personas/genki-kanojo/` 下的设定、记忆、日记与世界书。

Syncthing 按整个文件夹授权。接收端能看到共享内全部文件的元数据，也有权请求其内容。只接收模式阻止本地修改回传，忽略规则控制下载。需限制访问权限时，应单独共享允许访问的目录。

QMD 通过 Unix 套接字订阅 Syncthing 事件。文件夹发生变动并回到空闲状态后，只更新对应集合。启动时、事件流重连后和每隔 30 分钟检查全部集合。同步未完成、存在本地偏离或无法确认整库删除时保留原索引。嵌入服务不可用时可继续全文搜索。

## 管理目录

在本目录用 `task folder` 查看集合、接收目录、Folder ID 或其变量名，以及收录范围。[管理脚本](folders.mjs)需要 Node.js 22.12 或更新版本。已有规则覆盖的文件会自动入库。

**新增独立共享**时，先核对源端 Syncthing 的 Folder ID。以下示例二选一。集合名区分大小写，以英文字母开头，可含数字、下划线和短横线。接收目录自动取小写集合名，例如 `/receive/projects`。

```sh
task folder -- add Projects qmd-projects --all
task folder -- add Projects qmd-projects README.md 'notes/*.md'
```

`--all` 递归收录 Markdown，沿用[默认排除规则](syncthing/markdown.stignore)。按路径收录时，路径相对共享根目录，`*.md` 仅匹配该层。复用已有私有 ID 时，把值放入本服务的 `.env`，例如设置 `PROJECTS_FOLDER_ID`，再用单引号包裹的 `'$PROJECTS_FOLDER_ID'` 代替示例里的 `qmd-projects`。请勿在该环境文件中放密钥。

**扩大已有共享的收录范围**时，向同一个集合追加文件或目录。不能为同一 Folder ID 重建第二个集合。重复添加路径会去重。

```sh
task folder -- include Projects 'design/*.md'
```

以上命令只改集合清单。核对变更后运行以下命令。部署时自动生成下载规则，重启接收端后生效。

```sh
task test
task up
docker compose restart syncthing
```

新共享还需在双方核对设备 ID 并配对。等接收端健康后，将下方占位符替换为已配对源设备的完整 ID，再在源端把对应文件夹共享给 QMD Sync。

```sh
task folder -- share Projects '<DEVICE_ID>'
```

`share` 校验已部署的下载规则，按需创建只接收文件夹，仅追加指定设备。可重复运行或逐台添加。同步完成后用 `memory_search`、`memory_get` 验证范围。缩小范围或移除集合需要另行核对旧副本和索引，脚本不会自动清理。

如果发送端一直显示同步未完成，先检查待传项。若只剩已接收笔记的父目录，运行 `docker compose restart syncthing`。[启动脚本](syncthing/markdown.sh)按已有目录生成规则，使 Syncthing 登记目录本身，同时排除非 Markdown 文件。

## 部署与维护

1. 复制 [.env.example](.env.example) 为 `.env`，填写 Docker 主机的局域网地址和笔记库的 Syncthing Folder ID。确认当前 Docker context 指向目标主机，依次运行 `task images`、`task test` 和 `task init`。
2. 将硅基流动专用密钥通过标准输入交给 `task key`，再运行 `task up`。密钥保存在外部卷 `qmd_index` 中。轮换时重新注入并执行 `docker compose restart qmd`。
3. 用 `docker exec qmd-sync syncthing cli show system` 核对设备，按上表配对并逐个运行 `task folder -- share 集合名 设备ID`，再从源端共享。运行 `task refresh` 手动更新，用 `docker compose logs qmd` 查看各集合的处理结果。
4. 将 MCPHub 接入 `qmd_mcp` 网络，添加私有 Streamable HTTP 上游 `qmd`，地址为 `http://qmd:8181/mcp`。在私有 `shared` 分组固定展示 `memory_search` 和 `memory_get`，按需发现 `memory_recent`。

更新镜像用 `task pull`，部署本地改动用 `task up`。若只修改了 Syncthing 启动脚本或忽略规则，部署后执行 `docker compose restart syncthing` 让它重新加载。

重建时保留三个外部卷。`qmd_identity` 保存 Syncthing 设备证书与私钥、配对和文件夹配置、同步数据库，丢失设备密钥后需要重新配对。`qmd_receive` 保存接收的 Markdown，`qmd_index` 保存检索索引和嵌入密钥。
