# CPA 用量对账

`cpa-usage-reconciler` 启动即检查一次，之后每 10 分钟重新检查。检测容器只挂载两个只读卷，不接收管理密钥，不写入收件箱。仅在外部网络 `metrics` 上提供 `:9101/metrics`，Prometheus 每 30 秒抓取缓存结果。

每轮按天读取最近 89 天的明细，避开 Keeper 的 90 天归档边界，跳过最近 2 分钟。仅比较 Oh My CPA 的 default 实例。按毫秒时间、请求 ID、模型、凭证索引、失败标记、总 Token 和延迟逐条匹配，保留重复次数。费用不参与匹配。两边都没收到的事件无法检测。

## 运行

在 `service/cli-proxy-api` 下执行。两个数据卷与 `metrics` 网络须已存在。镜像使用 Oh My CPA 的 UID 10001 和 Keeper 的组 102，升级后如遇权限问题先核对两个数据库及 WAL 的属主。

```sh
docker compose up -d --no-deps --build cpa-usage-reconciler
docker compose logs --tail 10 cpa-usage-reconciler
```

首次接入时在 `service/prometheus` 执行 `task reload`。Grafana 托管规则位于「CPA 用量」文件夹，直接通知「飞书 Webhook」，不依赖独立 Alertmanager。规则由 GCX 配置，Compose 不会重建规则。

| 告警 UID | 触发条件 |
| --- | --- |
| cpa-usage-missing | 同方向、同一条执行在连续两次成功检查中缺失，按 missing_from 区分缺失方。重启后重新累计 |
| cpa-usage-monitor | 抓取失败、指标消失、上轮检测失败或超过 15 分钟无成功更新，持续 2 分钟 |
| cpa-usage-pipeline | 任一服务超过 2 分钟的未处理消息（含失败）或未聚合明细持续存在 11 分钟 |

指标统一以 `cpa_usage_reconcile_` 开头。先看 `success` 和 `last_success_timestamp_seconds`。失败时保留上轮结果。再看 `missing`、`confirmed_missing`、`confirmed_tokens` 和 `oldest_missing_timestamp_seconds`。原始消息有保留期限，Keeper 清理时会删除当日前已处理的消息，Oh My CPA 默认保留 7 天。观察期间不做自动补录。

## 测试与离线演练

在本目录执行 `uv run --no-project python -B -m unittest test_reconcile offline.test_replay`。未指定 REPLAY_HELPER 时会跳过加密往返测试。

`offline/` 不进入镜像。演练函数只接受两份匿名 SQLite 内存库和已确认的差异，跳过歧义及已知执行，使用上游实现处理 Oh My CPA 收件箱密文。演练只排队，不启动消费者，不提供生产写入命令。正式开放前仍需验证目标版本、原始消息保留情况、备份恢复和原生消费者处理结果。

在 Oh My CPA v0.5.1 的临时源码副本中构建测试助手。以下命令在 Bash 中执行，OMC_SRC 指向该副本，测试自动生成临时密钥。

```sh
mkdir -p "$OMC_SRC/cmd/rehearse"
cp offline/payload.go "$OMC_SRC/cmd/rehearse/"
(cd "$OMC_SRC" && go build -o ./replay-helper ./cmd/rehearse)
REPLAY_HELPER="$OMC_SRC/replay-helper" uv run --no-project python -B -m unittest test_reconcile offline.test_replay
```
