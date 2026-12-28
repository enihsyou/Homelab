# QMD 私有检索

在 [MCPHub](../mcphub/README.md) 的私有 `shared` 分组中按需调用两个工具。

- `qmd-memory_search` 接收一行 `query`，返回最多 3 条摘录和来源。默认搜索全部内容，指定 `collection` 可限定到 `Obsidian`、`codex-mac` 或 `codex-windows`。
- `qmd-memory_get` 按结果中的 `source` 读取索引正文。默认返回 2,000 个字符，最多 4,000 个，续读时将 `next` 原样传给 `offset`。读取不调用模型。

[检索服务](qmd-mcp/) 通过 QMD SDK 组合全文和向量搜索，固定关闭扩写与重排。Gitleaks 检查文件路径、标题、正文和检索词。通过检查的文档片段与检索词会发给硅基流动 `BAAI/bge-m3`。检测可能漏掉凭据，也不会隐去个人信息。敏感笔记请在同步前排除。

## 同步与索引

[Syncthing](syncthing/) 使用官方镜像。先在接收端按下表配置只接收文件夹，再在源设备上共享。配对时核对双方设备 ID，手动指定接收地址 `tcp://<LAN_IP>:22000`。管理接口仅通过容器间的 Unix 套接字访问。

| 集合 | 源设备 | 文件夹 ID | 接收目录 |
| --- | --- | --- | --- |
| Obsidian | Mac 和 Windows 共享的同一笔记库 | 沿用现有 ID | `/receive/vault` |
| codex-mac | Mac，只发送 | `qmd-codex-mac` | `/receive/codex-mac` |
| codex-windows | Windows，只发送 | `qmd-codex-windows` | `/receive/codex-windows` |

两台电脑各自只共享 `~/.codex/memories_v2/rollout_summaries`。接收端按[忽略规则](syncthing/markdown.stignore)保留 Markdown。源端删除会传播，恢复依靠源端备份。

QMD 启动时和每隔 30 分钟更新一次。同步未完成、存在本地偏离或无法确认整库删除时保留原索引。命中凭据的文档会从检索结果撤下，接收卷仍保留文件。嵌入服务不可用时可继续全文搜索。

## 部署与维护

1. 复制 [.env.example](.env.example) 为 `.env`，填写局域网地址和笔记库的 Syncthing Folder ID。在 `kokomi` 上依次运行 `task images`、`task test` 和 `task init`。
2. 将硅基流动专用密钥通过标准输入交给 `task key`，再运行 `task up`。密钥保存在外部卷 `qmd_index` 中。轮换时重新注入并执行 `docker compose restart qmd`。
3. 用 `docker exec qmd-sync syncthing cli show system` 核对设备，按上表配对和共享。运行 `task refresh` 手动更新，用 `docker compose logs qmd` 查看各集合的处理结果。
4. 将 MCPHub 接入 `qmd_mcp` 网络，添加私有 Streamable HTTP 上游 `qmd`，地址为 `http://qmd:8181/mcp`。在私有 `shared` 分组只选 `memory_search` 和 `memory_get`，保持按需发现。

更新镜像用 `task pull`，部署本地改动用 `task up`。若只修改了 Syncthing 启动脚本或忽略规则，部署后执行 `docker compose restart syncthing` 让它重新加载。重建时保留 `qmd_identity`、`qmd_receive` 和 `qmd_index` 三个外部卷。
