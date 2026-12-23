# CPA 用量对账与补录

OMC 是 CPA 唯一的 usage 消费者。CPA 有订阅者时只广播，没人订阅才放进内存队列，积压只能取走一次。保留 3,600 秒，CPA 进程退出会清空积压。Keeper 保留在 legacy profile，不要同时启动。Usage Stats 通过宿主回调独立落库。

检测容器只读挂载两个卷，无管理密钥。启动即检查，之后每 10 分钟检查一次，Prometheus 每 30 秒抓取 metrics 网络的 :9101/metrics。按北京时间毫秒、模型、凭证索引、失败标记、总 Token 和耗时比较执行次数，保留重复。Stats request_id 是执行 ID，不能与 OMC 请求 ID 直接比较。同一毫秒且所有字段相同的执行无法区分，两侧同时漏掉也无法发现。

Stats 留存 30 天，对账取最近 29 天与 STATS_SINCE 之后的交集，跳过最新 2 分钟。更换 Stats 库时按实际启用时间调整 STATS_SINCE。仅对比 OMC default 实例。Stats 卷根目录授予组 10001 穿越权限（0710），数据库和 WAL 需对检测用户可读。OMC 使用 UID 10001。

Grafana「CPA 用量对账」沿用飞书 Webhook。cpa-usage-missing 连续两轮同一差异才告警，重启后重新累计。cpa-usage-monitor 检查抓取、检测状态和成功时间。cpa-usage-pipeline 检查 OMC 收件箱和聚合积压。停止 Keeper 后无需改抓取地址。

## 收到缺失告警时

从本目录运行，需要 Docker 客户端指向部署引擎。先让 OMC 原生补拉，脚本会忽略最近 20 分钟。只补 Stats 有而 OMC 没有的记录。没有自动接入告警写入。

```sh
uv run --no-project python repair.py --dry-run
uv run --no-project python repair.py --rehearse
uv run --no-project python repair.py --apply --accept-partial
```

默认预览。演练只读挂载生产卷，把 OMC 复制到容器 tmpfs，在副本移除成功和失败样本，使用上游解码、加密、处理器和聚合逻辑复核。演练比较样本身份、Token 和费用，副本原有汇总未减去模拟删除的记录，不用它核算全库总价。

正式写入前，在 OMC 卷生成 oh-my-cpa.db.pre-stats-时间戳 备份并执行 quick_check。重新加锁对账，写入标有 backfill:usage-stats 的加密 pending Inbox，OMC 自行处理。脚本最多等 60 秒核验处理、聚合进度和剩余差异。成功或无需处理返回 0。非零退出应检查输出，若已提交请先核实处理状态。备份含敏感信息，按实际空间管理。不要开放 Docker socket 给告警回调。

**部分恢复**。以 Stats trace_id 代替请求 ID，保留执行 ID。客户端地址、端点、User-Agent、部分错误分类和详细计量可能缺失，费用由当前 OMC 重新计算。只在接受这些限制时执行。超出 20 条、有反向差异、同毫秒歧义、无法唯一拆分缓存与推理 Token、重复执行 ID、身份缺失、非空 measurements、Inbox 堆积等情况拒绝写入。CPA 上尚未取出的消息或延迟到达的请求仍可能重复，确认原生补拉已结束再应用。

## 构建和验证

监控与修复使用独立镜像。前者在上级目录执行 `docker compose up -d --no-deps --build cpa-usage-reconciler`。后者仅支持已验证的 OMC v0.5.1 镜像 revision 和 linux/amd64，脚本从运行容器读取密钥并经标准输入传给无网络的临时容器。升级后先重新验证版本、数据库结构和密钥处理。

```sh
export OMC_SRC="$(mktemp -d)"
gh repo clone WizisCool/oh-my-cpa "$OMC_SRC" -- --depth 1 --branch v0.5.1
bash build-repair.sh
(cd "$OMC_SRC" && go build -o ./replay-helper ./cmd/rehearse/payload.go)
REPLAY_HELPER="$OMC_SRC/replay-helper" uv run --no-project python -B -m unittest test_reconcile offline.test_replay
```

offline/replay.py 保留旧 Keeper 原始消息的离线演练，不参与线上检测。
