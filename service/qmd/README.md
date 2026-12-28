# QMD 私有检索

在 [MCPHub](../mcphub/README.md) 的私有 `shared` 分组中按需调用两个工具。

- `qmd-memory_search` 只需一行 `query`，默认搜索全部记忆，返回最多 3 条摘录和来源。需要限定来源时，可将 `collection` 设为 `Obsidian`、`Persona`、`codex-mac` 或 `codex-windows`。
- `qmd-memory_get` 接收搜索结果中的 `source`，可跨设备读取最近一次入库的正文，无需本机路径。默认返回 2,000 个字符，最多 4,000 个，续读时将 `next` 原样传给 `offset`。读取不调用模型。

[检索服务](qmd-mcp/) 通过 QMD SDK 组合全文和向量搜索，关闭扩写与重排。文档片段和检索词会发给硅基流动 `BAAI/bge-m3`，入库和读取时均不做凭据检测或脱敏。请在同步前排除敏感文件，查询中也请勿包含凭据。

## 同步与索引

[Syncthing](syncthing/) 使用官方镜像。先在接收端按下表配置只接收文件夹，再在源设备上共享。配对时核对双方设备 ID，手动指定接收地址 `tcp://<LAN_IP>:22000`。管理接口仅通过容器间的 Unix 套接字访问。

| 集合 | 源设备 | 文件夹 ID | 接收目录 |
| --- | --- | --- | --- |
| Obsidian | Mac 和 Windows 共享的同一笔记库 | 沿用现有 ID | `/receive/vault` |
| Persona | Mac，复用 `~/.dotfiles` | `dotfiles` | `/receive/dotfiles` |
| codex-mac | Mac，只发送 | `qmd-codex-mac` | `/receive/codex-mac` |
| codex-windows | Windows，只发送 | `qmd-codex-windows` | `/receive/codex-windows` |

两台电脑的 Codex 各自只共享 `~/.codex/memories_v2/rollout_summaries`。笔记和对话摘要按[忽略规则](syncthing/markdown.stignore)保留 Markdown。源端删除会传播，恢复依靠源端备份。

Persona 复用 Mac 上的 `dotfiles` 共享，避免重复监听子目录。Docker 端按[忽略规则](syncthing/persona.stignore)选择下载，QMD 按[索引规则](qmd-mcp/memory.mjs)再次筛选。范围限于 `personas/genki-kanojo/` 下的 `SOUL.md`、`MEMORY.md`、`journal/*.md`、`lore/*.md` 和共享世界书 `personas/lore/*.md`。

Syncthing 按整个文件夹授权。接收端能看到共享内全部文件的元数据，也有权请求其内容。只接收模式阻止本地修改回传，忽略规则控制下载。需限制访问权限时，应单独共享允许访问的目录。

QMD 启动时和每隔 30 分钟更新一次。同步未完成、存在本地偏离或无法确认整库删除时保留原索引。嵌入服务不可用时可继续全文搜索。

## 添加目录

- 已有规则覆盖的子目录会自动同步和入库。例如在 `personas/lore/` 新增 Markdown 词条即可。扩大筛选范围时，同时更新接收端忽略规则和 QMD 的 `selection()`，用[测试](qmd-mcp/test.mjs)确认允许和排除的文件。
- 新增独立集合时，在 [folders](qmd-mcp/server.mjs) 中登记集合名、接收目录和 Syncthing 文件夹 ID。普通 Markdown 目录可沿用默认索引规则，在 [start.sh](syncthing/start.sh) 的目录列表中加上接收目录名即可。已有共享可复用原 ID，环境专用 ID 通过 Compose 从 `.env` 传入。
- 运行 `task test` 和 `task up`。更改接收规则后重启 Syncthing，确认接收目录已有 `.stignore`，再配置只接收并让源端共享。同步完成后运行 `task refresh`，用 `memory_search` 和 `memory_get` 核对范围。新增集合自动参与全局搜索。

## 部署与维护

1. 复制 [.env.example](.env.example) 为 `.env`，填写 Docker 主机的局域网地址和笔记库的 Syncthing Folder ID。确认当前 Docker context 指向目标主机，依次运行 `task images`、`task test` 和 `task init`。
2. 将硅基流动专用密钥通过标准输入交给 `task key`，再运行 `task up`。密钥保存在外部卷 `qmd_index` 中。轮换时重新注入并执行 `docker compose restart qmd`。
3. 用 `docker exec qmd-sync syncthing cli show system` 核对设备，按上表配对和共享。运行 `task refresh` 手动更新，用 `docker compose logs qmd` 查看各集合的处理结果。
4. 将 MCPHub 接入 `qmd_mcp` 网络，添加私有 Streamable HTTP 上游 `qmd`，地址为 `http://qmd:8181/mcp`。在私有 `shared` 分组只选 `memory_search` 和 `memory_get`，保持按需发现。

更新镜像用 `task pull`，部署本地改动用 `task up`。若只修改了 Syncthing 启动脚本或忽略规则，部署后执行 `docker compose restart syncthing` 让它重新加载。

重建时保留三个外部卷。`qmd_identity` 保存 Syncthing 设备证书与私钥、配对和文件夹配置、同步数据库，丢失设备密钥后需要重新配对。`qmd_receive` 保存接收的 Markdown，`qmd_index` 保存检索索引和嵌入密钥。
