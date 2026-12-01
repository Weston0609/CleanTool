# 隐私说明（C 盘清理助手 1.6.0-p4）

本工具是本地桌面程序：**不联网、无遥测、无账号、不上传任何文件内容**。
下面列出它在本机写入什么、为什么要写、以及怎么删。

## 1. 本机写入的数据

| 位置 | 内容 | 用途 |
| --- | --- | --- |
| `%LOCALAPPDATA%\CleanTool\index\*.sqlite` | 扫描索引：路径、大小、修改时间、规则命中结果 | 让列表、筛选、Top 50 不必每次重扫；不保存文件内容 |
| `%LOCALAPPDATA%\CleanTool\cache\` | 最近一次扫描的四区汇总缓存 | 加快启动首屏显示；仅存汇总数字，不存逐文件路径 |
| `%LOCALAPPDATA%\CleanTool\logs\` | 运行日志（诊断、错误码） | 出问题时排查；单文件有大小上限并滚动保留 |
| `%LOCALAPPDATA%\CleanTool\quarantine\` | 放心区（绿色）被隔离文件的副本 + `manifest.json` + `encryption.json` | 回档；默认保留 3 天（可在 3/7/14/30 天间配置），到期仍需显式释放，不自动删除 |
| `%LOCALAPPDATA%\CleanTool\quarantine-yellow\` | 谨慎区（黄色 P3.2.1）被隔离应用缓存副本 + `manifest.json` + `encryption.json` | 独立存放黄色隔离副本，与放心区隔离统计分开，支持显式恢复/释放 |
| `%LOCALAPPDATA%\CleanTool\p3\p3-state.json`、`p3-history.jsonl`、`p3.log` | DISM 官方维护状态、历史与审计日志 | 说明执行结果；`p3.log` 超过 512 KiB 自动轮转 |
| `%LOCALAPPDATA%\CleanTool\p323\p323-state.json`、`p323-history.jsonl`、`p323.log` | Delivery Optimization 官方维护状态、历史与审计日志 | 说明执行结果；`p323.log` 超过 512 KiB 自动轮转 |
| `%LOCALAPPDATA%\CleanTool\p322\p322.log`、`p322-pip\p322-pip.log`、`p324\p324.log` | npm / pip / scoop / yarn / pnpm 官方命令审计日志 | 说明跑过什么命令与退出码；超过 512 KiB 自动轮转 |
| `%LOCALAPPDATA%\CleanTool\p4\p4-snapshots.jsonl` | 容量水位快照与卸载前后对比基线 | 属于状态证据记录，追加写入，不做日志轮转 |
| `%LOCALAPPDATA%\CleanTool\rulepack\overlay.json` | 你手动导入的离线规则解释包 | 仅覆盖既有规则的文字说明（`title`/`explain`/`why`），不改匹配模式或风险等级，可随时清除 |
| `%LOCALAPPDATA%\CleanTool\settings.json` | 保留天数、暂存上限、是否 EFS 加密、卸载跟踪模式 | 记住你的本地策略选择 |
| `%LOCALAPPDATA%\CleanTool\rollout-seed.txt` | 仅在使用离线灰度评估命令（`rollout-check`）时生成的本地匿名随机分桶种子 | 用于本机离线判定是否命中灰度比例，永远不上传 |
| `%LOCALAPPDATA%\CleanTool\reports\` | 你主动导出的完整报告或 `report` 模式下自动导出的卸载对比报告 | 仅在你触发时写入本地 |

隔离副本里可能包含被隔离文件的原内容（例如浏览器模型缓存、VS Code 日志、Crashpad 转储）。它们始终留在本机，工具不会读取其内容、不会上传，也不会把内容写进日志或报告。启用 EFS 加密后，副本以 Windows EFS 加密形式落盘，解密依赖当前 Windows 账户密钥（请妥善备份 EFS 证书；丢失系统账户/EFS 密钥会导致加密副本无法恢复）。

## 2. 不写入的东西

- 不读、不传浏览器历史、密码、Cookie、文档内容、聊天记录。
- 报告与诊断不含文件内容；`diagnostics` 默认脱敏（用户名、路径前缀被替换），导出的完整报告含本机路径，发人前请改用脱敏 JSON。
- 无崩溃上报、无使用统计、无广告 SDK、无后台静默联网更新器。

## 3. 外部命令与网络

工具本身不发起网络请求。它调用的都是本机已安装的官方程序：`dism.exe`、PowerShell 的 `DeliveryOptimization\Delete-DeliveryOptimizationCache`、`npm`、`pip`、`scoop`、`yarn`、`pnpm`。这些程序按各自行为工作（例如 npm/pip 清理缓存后，下次安装可能需要重新下载）；是否联网由它们在执行时决定，与本工具无关。

离线规则包（`rulepack-apply`）与离线灰度评估（`rollout-check`）均只读取你手动提供的本地 JSON 文件，不发起任何 HTTP/HTTPS 请求。

## 4. 你随时可以删

关闭工具后，删除 `%LOCALAPPDATA%\CleanTool` 即清除全部本机数据（索引、缓存、日志、隔离副本、设置、规则解释覆盖、报告）。删除后不可回档。

## 5. 边界

本工具不收集、不传输个人信息；唯一的“个人数据”是它在本机记下的路径与隔离副本，删除方式见上。它不是云服务，也没有服务端。
