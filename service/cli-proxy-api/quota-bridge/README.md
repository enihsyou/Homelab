# T3 Code 配额桥接

T3 Code 的 CLIProxyAPI 来源原生只读取 Codex、Claude 和 Grok 账号。这个服务通过 hub 的管理接口读取其余账号的配额，转成 T3 Code 的 HTTP quota source 格式，并提供网页版进度条面板。

- `GET /quota`：T3 Code 使用的 JSON。账号按 provider 归入 `providerInstanceId`，顺序、开关、实例 id 映射和隐藏窗口都来自网页面板保存的配置。尚未保存配置时沿用旧默认：每个 provider 只返回 `priority` 最高的一个账号（并列时按文件名），账号顺序按 `priority` 降序、同优先级按 provider 排列；Antigravity 不展示 Claude & GPT (shared) 组（`3p-` 桶）。保存配置后，新出现的账号默认关闭，需要在面板里手动开启。
- `GET /api/state`：浏览器面板使用的完整状态，包含所有可桥接账号、窗口、配置和 Provider 映射；需要与 `/quota` 相同的 Bearer token。
- `PUT /api/config`：保存面板配置（`instanceIdMap`、`accounts`、`hiddenWindows`），写入 `QUOTA_CONFIG_PATH`（默认 `/data/config.json`）。
- `GET /`：浏览器面板，每 60 秒刷新；可以拖拽调整账号顺序、开关账号和进度条窗口、修改 Provider 到 T3 实例 id 的映射，修改会自动保存。接口需要令牌时在页面输入一次，保存在浏览器本地。
- `GET /healthz`：存活检查，不访问 hub。

通过 `GET /v8/management/credentials` 读取账号列表。插件账号使用凭据中的 `quota_plugin_id` 选择对应插件。

| Provider | 读取方式 |
| --- | --- |
| Antigravity | `POST /v8/management/requests/api-call` 调 `retrieveUserQuotaSummary`，daily 失败时回退到 prod |
| MiniMax 等插件配额 | `POST /v8/management/plugins/<id>/quota`，把返回的 `groups[].buckets[]` 转成窗口 |
| Copilot | 通过 `GET /v8/management/credentials/download` 下载该账号的 auth 文件，用其中 GitHub 令牌调 `api.github.com/copilot_internal/user`，只展示有限的额度快照 |

Codex、Claude、Grok 由 T3 Code 原生读取并显示为泳道进度条，这里跳过以免重复。禁用账号、缺少项目或令牌的账号会记日志后跳过。令牌只在内存中使用，不写日志也不出现在响应里。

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

环境变量：`CPA_URL`（hub 地址）、`CPA_MANAGEMENT_KEY`（必填）、`QUOTA_HTTP_TOKEN`（可选 Bearer 校验）、`QUOTA_HOST`、`QUOTA_PORT`、`CPA_TIMEOUT`、`QUOTA_INSTANCE_ID_MAP`、`QUOTA_CONFIG_PATH`。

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
