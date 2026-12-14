# 隐私说明（CleanTool 1.6.2）/ Privacy Policy

> **English Summary**: CleanTool is a strictly offline, open-source Windows desktop utility. It collects **zero telemetry**, requires **no account**, contains **no ads or tracking SDKs**, and **never uploads user files, paths, logs, or diagnostics** to any server. All indexes, logs, settings, and staged rollback copies remain exclusively on your local machine under `%LOCALAPPDATA%\CleanTool` and can be completely deleted by the user at any time. The only optional network action occurs when a user manually triggers an explicit update check (`check-update`) against an HTTPS `latest.json` URL they provide, or invokes official local package managers (`npm`/`pip`/`scoop`/`yarn`/`pnpm`) that manage their own caches.

---

本工具是纯本地开源桌面程序：**默认不联网、无遥测、无账号、无广告、不上传任何文件内容或本机路径**。
下面详细列出它在本机写入什么、为什么要写、以及如何彻底删除。

## 1. 本机写入的数据

| 位置 | 内容 | 用途 |
| --- | --- | --- |
| `%LOCALAPPDATA%\CleanTool\index\*.sqlite` | 扫描索引：路径、大小、修改时间、规则命中结果 | 让列表、筛选、Top 50 不必每次重扫；不保存文件内容 |
| `%LOCALAPPDATA%\CleanTool\cache\` | 最近一次扫描的四区汇总缓存 | 加快启动首屏显示；仅存汇总数字，不存逐文件路径 |
| `%LOCALAPPDATA%\CleanTool\logs\` | 运行日志（诊断、错误码） | 出问题时排查；单文件有大小上限并滚动保留 |
| `%LOCALAPPDATA%\CleanTool\quarantine\` | 放心区（绿色）被隔离文件的副本 + `manifest.json` + `encryption.json` | 回档；默认保留 3 天（可在 3/7/14/30 天间配置），到期仍需显式释放，不自动删除 |
| `%LOCALAPPDATA%\CleanTool\quarantine-yellow\` | 谨慎区（黄色 P3.2.1）被隔离应用缓存副本 + `manifest.json` + `encryption.json` | 独立存放黄色隔离副本，与放心区隔离统计分开，支持显式恢复/释放 |
| `%LOCALAPPDATA%\CleanTool\user-stash\` | 用户暂存箱移入的文件/目录副本 + `manifest.json`（含 SHA-256 / 树哈希完整性校验值）+ 互斥锁文件 | 为手动暂存项提供可还原保护与完整性校验；绝不后台自动删除 |
| `%LOCALAPPDATA%\CleanTool\p3\p3-state.json`、`p3-history.jsonl`、`p3.log` | DISM 官方维护状态、历史与审计日志 | 说明执行结果；`p3.log` 超过 512 KiB 自动轮转 |
| `%LOCALAPPDATA%\CleanTool\p323\p323-state.json`、`p323-history.jsonl`、`p323.log` | Delivery Optimization 官方维护状态、历史与审计日志 | 说明执行结果；`p323.log` 超过 512 KiB 自动轮转 |
| `%LOCALAPPDATA%\CleanTool\p322\p322.log`、`p322-pip\p322-pip.log`、`p324\p324.log` | npm / pip / scoop / yarn / pnpm 官方命令审计日志 | 说明跑过什么命令与退出码；超过 512 KiB 自动轮转 |
| `%LOCALAPPDATA%\CleanTool\p4\p4-snapshots.jsonl` | 容量水位快照与卸载前后对比基线 | 属于状态证据记录，追加写入，不做日志轮转 |
| `%LOCALAPPDATA%\CleanTool\rulepack\overlay.json` | 你手动导入的离线规则解释包 | 仅覆盖既有规则的文字说明（`title`/`explain`/`why`），不改匹配模式或风险等级，可随时清除 |
| `%LOCALAPPDATA%\CleanTool\settings.json` | 保留天数、暂存上限、是否 EFS 加密、卸载跟踪模式 | 记住你的本地策略选择 |
| `%LOCALAPPDATA%\CleanTool\rollout-seed.txt` | 仅在使用离线灰度评估命令（`rollout-check`）时生成的本地匿名随机分桶种子 | 用于本机离线判定是否命中灰度比例，永远不上传 |
| `%LOCALAPPDATA%\CleanTool\reports\` | 你主动导出的完整报告或 `report` 模式下自动导出的卸载对比报告 | 仅在你触发时写入本地 |

隔离与暂存副本里可能包含被移入文件的原内容（例如浏览器模型缓存、VS Code 日志、Crashpad 转储或用户手动暂存的文件）。它们始终留在本机，工具仅在移入/恢复/永久删除前计算本地 SHA-256 校验值，不会上传任何内容，也不会把文件内容写进日志或报告。启用 EFS 加密后，副本以 Windows EFS 加密形式落盘，解密依赖当前 Windows 账户密钥（请妥善备份 EFS 证书；丢失系统账户/EFS 密钥会导致加密副本无法恢复）。

## 2. 不写入、不收集的东西

- 不读、不传浏览器历史、密码、Cookie、个人文档内容、聊天记录。
- 报告与诊断不含文件内容；`diagnostics` 默认脱敏（用户名、路径前缀被替换），导出的完整报告含本机路径，发人前请改用脱敏 JSON。
- 无崩溃上报、无使用统计、无广告 SDK、无后台静默联网更新器。

## 3. 外部命令与网络边界

- **主程序默认完全离线**：不主动连接任何服务器。
- **手动检查更新（可选）**：仅当用户在「设置与说明 → 版本与更新」或 CLI 手动运行 `check-update --source <https://.../latest.json>` 时，才会向用户指定的 HTTPS 地址发起只读请求，不上传任何设备或用户标识。
- **官方本地维护命令（可选）**：仅在用户显式确认后调用本机已安装的官方程序：`dism.exe`、PowerShell 的 `DeliveryOptimization\Delete-DeliveryOptimizationCache`、`npm`、`pip`、`scoop`、`yarn`、`pnpm`。这些程序按各自官方行为工作；是否联网由它们在执行时决定，与本工具无关。
- **离线规则包与灰度评估**：`rulepack-apply` 与 `rollout-check` 均只读取你手动提供的本地 JSON 文件，不发起任何 HTTP/HTTPS 请求。

## 4. 你随时可以彻底删除

关闭工具后，删除 `%LOCALAPPDATA%\CleanTool` 即清除全部本机数据（索引、缓存、日志、隔离与暂存副本、设置、规则解释覆盖、报告）。删除前请先确认恢复区中无需要还原的文件，删除后不可回档。

## 5. 隐私边界声明

本工具不收集、不传输、不出售任何个人信息；唯一的“本地数据”是它在本机为你保存的索引路径、运行日志与暂存副本，你拥有 100% 本地控制权。它不是云服务，也没有任何后端服务器。
