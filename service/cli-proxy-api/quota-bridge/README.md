# T3 Code 配额桥接

T3 Code 的 CLIProxyAPI 来源原生只读取 Codex、Claude 和 Grok 账号。这个服务通过 hub 的管理接口读取 Antigravity 和 MiniMax 的配额，转成 T3 Code 的 HTTP quota source 格式，并提供网页版进度条面板。

- `GET /quota`：T3 Code 使用的 JSON。账号按 provider 归入 `providerInstanceId`，顺序、开关、实例 id 映射和隐藏窗口都来自网页面板保存的配置。尚未保存配置时沿用旧默认：每个 provider 只返回 `priority` 最高的一个账号（并列时按文件名），账号顺序按 `priority` 降序、同优先级按 provider 排列；Antigravity 不展示 Claude & GPT (shared) 组（`3p-` 桶）。保存配置后，新出现的账号默认关闭，需要在面板里手动开启。
- `GET /api/all` 返回 Antigravity、MiniMax、Codex 和 GitHub Copilot 的全部活跃账号，使用与 `/quota` 相同的 Bearer 校验，无需查询参数。
- `GET /api/state`：浏览器面板使用的完整状态，包含所有可桥接账号、窗口、配置和 Provider 映射；需要与 `/quota` 相同的 Bearer token。
- `PUT /api/config`：保存面板配置（`instanceIdMap`、`accounts`、`hiddenWindows`），写入 `QUOTA_CONFIG_PATH`（默认 `/data/config.json`）。
- `GET /`：浏览器面板，每 60 秒刷新；可以拖拽调整账号顺序、开关账号和进度条窗口、修改 Provider 到 T3 实例 id 的映射，修改会自动保存。接口需要令牌时在页面输入一次，保存在浏览器本地。
- `GET /healthz`：存活检查，不访问 hub。

通过 `GET /v8/management/credentials` 读取账号列表。MiniMax 使用账号列表中的 `quota_plugin_id` 查询配额。`/quota` 和 `/api/state` 只查询 Antigravity 和 MiniMax，既不查询 Codex 和 Copilot，也不下载凭据文件。

| Provider | 读取方式 |
| --- | --- |
| Antigravity | `POST /v8/management/requests/api-call` 调 `retrieveUserQuotaSummary`，daily 失败时回退到 prod |
| MiniMax | `POST /v8/management/plugins/<id>/quota`，把返回的 `groups[].buckets[]` 转成窗口 |

## 统一配额接口

`GET /api/all` 只选取未被禁用且 `status` 缺省或为 `active` 的账号，忽略面板的账号开关、隐藏窗口和实例映射。Antigravity 仍跳过 `3p-` 桶。额外两种来源仅在请求这个接口时查询。

- Codex 通过 hub 的 `requests/api-call` 请求 `https://chatgpt.com/backend-api/wham/usage`，分别读取主窗口和次窗口。模型名取套餐 `plan_type`。
- Copilot 通过 `GET /v8/management/credentials/download?name=…` 读取账号文件，用其中的 `refresh_token` 请求 `https://api.github.com/copilot_internal/user`，只返回有限额且可用的快照。测试时可用 `COPILOT_API_URL` 或 `--copilot-api-url` 指向受信任的测试服务，该地址会收到令牌。

以下示例中，一个账号查询成功，另一个账号的查询被上游拒绝。单个账号失败时仍返回 HTTP 200，失败详情放在 `errors` 中。账号列表读取失败时返回 HTTP 502。

```json
{
  "version": 1,
  "cacheTtlSeconds": 300,
  "accounts": [{
    "id": "work.json",
    "provider": "codex",
    "account": "work",
    "label": "work",
    "windows": [{
      "id": "codex-primary",
      "kind": "session",
      "label": "plus · 5h",
      "model": "plus",
      "interval": "5h",
      "remainingRatio": 0.85,
      "usedPercent": 15.0,
      "resetsAt": "2027-01-02T05:00:00.000Z"
    }]
  }],
  "errors": [{"id": "octo.json", "provider": "copilot", "error": "upstream returned HTTP 403"}]
}
```

`remainingRatio` 是剩余比例（0 到 1），`usedPercent` 是已用百分比（0 到 100）。常见周期为 `5h`、`1d`、`1w`、`30d`，其他周期按秒数或窗口名表示。没有有效重置时间时省略 `resetsAt`。

`/quota`、`/api/state` 和 `/api/all` 共用进程内缓存。账号列表和每个账号的配额各自从查询完成时起缓存 300 秒，失败结果也会缓存。先请求 `/quota` 再请求 `/api/all` 时，只会补查尚未缓存的账号。用 `QUOTA_CACHE_TTL_SECONDS` 或 `--cache-ttl` 修改秒数，设为 0 可关闭缓存。

## 运行

在 `service/cli-proxy-api` 下执行。需要 `.env` 中已有 `MANAGEMENT_KEY` 和 `QUOTA_BRIDGE_TOKEN`，且 `docker` 网络已存在。

```sh
docker compose up -d --no-deps --build cpa-quota-bridge
docker compose logs --tail 20 cpa-quota-bridge
```

Caddy 在现有 `cli-proxy-api.home.kokomi.site` 站点下用 `handle_path /quota-bridge/*` 反代到 `cpa-quota-bridge.docker:8080`，所以接口是 https://cli-proxy-api.home.kokomi.site/quota-bridge/quota，面板是 https://cli-proxy-api.home.kokomi.site/quota-bridge/。改完 Caddy 配置后在 `service/caddy` 执行 `task reload`。

本地直接运行需要提供 hub 密钥，默认监听 `127.0.0.1:8787`：

```sh
CPA_MANAGEMENT_KEY='...' uv run --no-project python quota-bridge/quota_bridge.py
```

环境变量：`CPA_URL`（hub 地址）、`CPA_MANAGEMENT_KEY`（必填）、`QUOTA_HTTP_TOKEN`（可选 Bearer 校验）、`QUOTA_HOST`、`QUOTA_PORT`、`CPA_TIMEOUT`、`QUOTA_CACHE_TTL_SECONDS`（上游配额缓存时间，默认 `300` 秒 / 5 分钟，限制上游最高刷新频率）、`QUOTA_INSTANCE_ID_MAP`、`QUOTA_CONFIG_PATH`。

`QUOTA_INSTANCE_ID_MAP` 用来把账号上报的 `providerInstanceId` 改成 T3 里的实例 id，格式是逗号分隔的 `provider=instanceId`，例如 `minimax=acpRegistry_minimax_code`。T3 的会话看板按 `providerInstanceId` 相等来匹配 HTTP 配额源，所以要让 MiniMax 线程的看板显示额度，就得把 MiniMax 账号上报成对应的 ACP 实例 id。它只作为首次初始化的默认映射；在面板保存过配置后，以 `QUOTA_CONFIG_PATH` 中的配置为准，面板里也可以直接修改映射。

Compose 挂载外部卷 `cpa-quota-bridge-data` 到 `/data`，配置保存在其中的 `config.json`，容器重启和重建后仍然保留。首次部署时 `task init` 会创建该卷并把目录所有者设为容器用户 `10001:102`；已有部署需要手动创建卷并设置权限：

```sh
docker volume create cpa-quota-bridge-data
docker run --rm --network none -v cpa-quota-bridge-data:/data --entrypoint sh eceasy/cli-proxy-api -ec 'chown 10001:102 /data && chmod 0750 /data'
```

## 测试

在 `service/cli-proxy-api/quota-bridge` 下执行：

```sh
uv run --no-project python -B -m unittest test_quota_bridge
```
