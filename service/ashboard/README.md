# ashboard 局域网部署

在构建机上确认 `docker context show` 返回 `kokomi`，然后运行 `dashboard-deploy`。脚本用本机 `~/GitHub/ashboard` 的当前源码构建镜像，通过本目录的 Compose 文件更新服务。看板开始响应后，脚本会显示 AI 分析状态和分析师数量，并尝试刷新正在运行的电视大屏。

日常更新只需再次运行同一命令。外部卷 `ashboard_data` 挂载在 `/data`，其中的 `ashboard-analysis` 保存分析师、凭据、报告和行情快照。迁移时请连同这个卷一起备份，妥善保护备份。

## 首次配置 AI 分析

1. 在本目录的 `.env` 中设置独立的随机管理密钥 `ASHBOARD_ANALYSIS_ADMIN` 和允许的 Webhook 来源 `ASHBOARD_ANALYSIS_ORIGINS`。来源只填协议、域名和端口，多个来源用逗号分隔。保留已有的语音密钥，文件权限设为 `600`。当前终端已导出的同名变量优先。
2. 运行 `dashboard-deploy`。打开 [局域网看板](https://ashboard.home.kokomi.site/)，进入「看板设置 → AI 分析服务」，用管理密钥添加局域网专用的 Workflow 入口。将看板显示一次的分析师密钥保存到执行 Workflow 的机器。开发环境使用另一套入口和密钥。
3. 确保 T3 Connect 在线，Workflow 执行机能通过看板的 HTTPS 域名领取任务和提交报告。打开一只沪深股票的「AI 分析」，发起分析并确认收到报告。正常运行无需本机开发服务器。

若脚本显示已启用但有 0 位分析师，先检查外部卷和看板设置。已接入的实例无需在每次部署时重新注册。管理密钥只保护分析师配置，能访问看板的用户都能发起模型调用，请限制在受信任的网络内。
