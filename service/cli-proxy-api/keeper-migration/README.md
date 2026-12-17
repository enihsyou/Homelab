# Keeper → oh-my-cpa 用量迁移

2026-12-15 在 kokomi 上从 Keeper v2.2.2 迁移到 oh-my-cpa v0.4.31。首次导入 36,527 条，启动订阅后补齐 Keeper ID 36528–36531。移交 Homelab 后两边均有 36,604 条。这些 ID 仅用于记录当时的操作，现有库已经完成迁移。

## 日常对账

在本目录执行。默认 Docker context 为 `kokomi`，可用 `--context 名称` 指定。Docker 主机须已有 `python:3.12-slim-bookworm`，脚本不会拉取镜像。

```powershell
uv run migrate.py --compare
```

两个卷都只读。按毫秒时间、请求 ID、模型、上游凭证索引、失败标记、Token 总数和延迟逐条比对，保留重复次数。同一请求可有多次执行。两边入库有几秒时差，发现尾部差异时稍后复查。对账列出前 50 个缺失的 Keeper ID，费用在迁移验证时另行核对。

## 复现迁移

需要 Git、Go 1.26 或更高版本、uv、Docker Compose 和 Linux amd64 Docker 主机。准备一份干净的上游源码。以下命令使用 PowerShell。

```powershell
$src = Join-Path $env:TEMP 'oh-my-cpa-v0.4.31'
gh repo clone WizisCool/oh-my-cpa $src -- --branch v0.4.31 --depth 1
uv run migrate.py $src
```

默认只读挂载 `cpa-usage-keeper-data`，在断网容器的内存盘中生成测试库，退出后释放。Go overlay 复用上游解码、密钥指纹、费用快照及聚合查询逻辑，固定源码提交 `f5b21f1b41d0fb9ced76399bc7f261066230ce92`。脚本检查请求明细、按北京时间和模型汇总的请求数、失败数、Token 和费用、重开数据库后的重复聚合及 SQLite 完整性。Keeper 归档表必须为空。只迁移用量明细和历史费用，不迁移错误日志、定价规则或额度历史。美元按每条记录四舍五入到纳美元。

以下两种操作会写入 `oh-my-cpa-data`，都从上级 Compose 配置取得原有 `OMCPA_MASTER_KEY`。先备份目标卷及对应的主密钥，确认目标服务与上述版本一致。密钥不写进脚本。

- 首次导入用 `uv run migrate.py $src --publish`。只在已创建且没有 `oh-my-cpa.db` 的目标卷上使用，先保持目标服务停止。完成后从上级目录启动 `docker --context kokomi compose up -d --no-deps oh-my-cpa`，两边都用 subscribe 模式。
- 补漏用 `uv run migrate.py $src --gap $first $last`。将两个变量设为反复对账确认整段缺失的 Keeper 记录 ID，包含首尾。脚本遇到区间不连续、目标中已存在相同请求或密钥分组无法匹配时中止。新记录由服务后续聚合，完成后再运行 `--compare`。不要把旧的迁移区间当成新缺口。
