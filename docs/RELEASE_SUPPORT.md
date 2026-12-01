# C 盘清理助手 1.6.0-p4 支持说明

## 1. 这个版本是什么

1.6.0-p4 是 P0–P6 的开发候选构建：包含只读扫描、82 条放心区 allowlist 的隔离/回档/显式释放、只读全盘占用索引、固定 DISM StartComponentCleanup 官方维护、谨慎区只读地图、6 条谨慎区应用缓存（Chrome AI 三条 + VS Code CachedData/日志/Crashpad）的独立隔离与显式释放、npm/pip/scoop/yarn/pnpm 官方缓存命令、Delivery Optimization（DO）官方缓存清理、P4 容量水位与卸载三选一跟踪、保留期（3/7/14/30 天）/绿+黄联合暂存上限/可选 EFS 加密，以及 P5 离线规则解释包、离线灰度评估与隐私说明。
它不是外部公测版，也没有 Windows Update 下载缓存或 Windows.old 的直接删除入口、到期自动释放或后台联网更新器；DO 真实删除、第二台机器验收与正式代码签名三道门仍待关闭。

## 2. 出问题先做这些检查

1. 确认版本：`CleanTool.bat --version`，应为 `cleantool 1.6.0-p4`。
2. 运行 `CleanTool.bat selfcheck`，确认 `selfcheck: OK`（`red=66 yellow=21 green=97 total=184 operations=6`）。
3. 运行 `CleanTool.bat p321-status`，确认黄色策略 `enabled=True`、`entries=6`。
4. 运行 `CleanTool.bat p322-status` 与 `CleanTool.bat p322-pip-status`，确认 npm/pip 是否可用；这两个命令都不执行清理。
5. 运行 `CleanTool.bat p323-status` 与 `CleanTool.bat p323-preview`，确认 DO cmdlet、UAC 策略与固定命令；这两个命令都不执行删除。
6. 运行 `CleanTool.bat diagnostics --log-lines 20`，先预览，再决定是否发送。
7. 记录你点过的页面、按钮、文件路径、错误文字和时间；不要手动删除隔离区或索引目录。

诊断默认脱敏：盘符路径替换为 `<path>`，账户目录替换为 `%USERPROFILE%`，主机名/账户名替换为 `<redacted>`；不含文件内容、不联网。

## 3. 常见问题

### 3.1 扫描失败：OperationalError: unable to open database file

通常是数据目录不可写，或程序被放在受限目录/受限会话中。
1.6.0-p4 启动时会先检查 `index`、`logs`、`quarantine` 三个目录；失败时横幅直接给出具体路径和系统错误，并禁用扫描按钮。
先确认不是从管理员终端或受限沙盒启动；把程序放在普通用户可写目录，双击“启动.bat”。
仍失败时，关闭程序，把 `%LOCALAPPDATA%\CleanTool` 改名备份，再启动；不要直接删除隔离区。

### 3.2 清理页没有“删除”按钮

这是设计。清理页只有“生成计划（不移动）”和“执行计划（移入隔离区）”。永久释放只在“隔离与回档”页，且必须满保留期、选中条目、输入“释放”。

### 3.3 隔离后 C: 可用空间没有变

隔离是同盘移动，不释放空间。只有显式释放后才会释放；不要为了看到空间变化而提前释放。

### 3.4 保留期满后会自动删除吗

不会。默认 3 天（可选 3/7/14/30 天）是回档保障窗口；到期只是“可以手动释放”，不会自动删除，也不会自动清理隔离区。

### 3.5 换电脑/重装系统还能回档吗

不能。绿色隔离区在本机 `%LOCALAPPDATA%\CleanTool\quarantine`，黄色隔离区在 `%LOCALAPPDATA%\CleanTool\quarantine-yellow`；换机或重装前请先恢复要保留的文件。

### 3.6 官方维护为什么需要 UAC

DISM 是系统组件维护，必须以管理员权限运行。主程序保持普通权限；每次操作单独弹出 UAC，提升的只是 Microsoft 签名的 `dism.exe`。若系统策略让管理员“不提示直接提升”，工具会 fail-closed 禁用该页。

### 3.7 官方维护会删我的文档吗

不会。它只执行固定的 `DISM StartComponentCleanup`，不接收路径、通配符或自定义命令；结果不进入四个隔离数字，`deleted_anything` 恒为 false。它不可回档，可能要求重启。

### 3.8 谨慎区清理为什么只有 6 条

1.6.0 开放 Chrome 端侧 AI 三条、VS Code CachedData、VS Code 日志与 Crashpad，共 6 条。其余 15 条黄色规则里，npm/pip/scoop/yarn/pnpm 走各自官方命令，DO 走官方 cmdlet，Windows 更新缓存、Windows.old、旧应用数据与 Spotify 离线缓存只做只读路线，不提供删除按钮。

### 3.9 为什么提示 Chrome/VS Code 正在运行

移动缓存前必须确认应用已退出。检测到进程或无法读取进程快照时，工具会拒绝执行，不提供强制继续。关闭应用后重新扫描，再生成计划。

### 3.10 黄色清理会进入绿色四个数字吗

不会。黄色隔离/释放单独统计，不改变绿色候选、已隔离、隔离区占用和已释放四个数字。黄色缓存释放后可能被应用重新生成，这是正常现象。

### 3.11 降级到 1.0.0 会怎样

1.0.0 不认识 v1.2 黄色隔离 manifest，会拒绝整批，不列出、不恢复、不释放、不改写。降级前请先在 1.6.0-p4 中处理完对应页面的隔离条目。

### 3.12 为什么 SmartScreen 提示未知发布者

1.6.0-p4 尚未用正式证书代码签名。请核对 SHA256 后再运行；不要关闭 Defender、不要添加宽泛排除项来绕过提示。

### 3.13 npm 缓存清理能回档吗

不能。npm 缓存由 npm 自己删除，本工具不保留副本；执行前只会显示固定命令和推断的缓存目录，默认不执行。只有勾选确认后才运行；未勾选时按钮保持禁用。可能影响后续安装速度并需要联网重新下载依赖。

### 3.14 为什么 npm 页面是灰的

找不到 `node.exe` 或 `npm-cli.js`，或当前进程已经提升权限。工具不会下载 Node.js、不会猜路径、不会提权执行；请安装官方 Node.js 后用普通权限重新打开。

### 3.15 pip 缓存清理能回档吗

不能。pip 缓存由 pip 自己删除，本工具不保留副本；执行前只显示固定命令和 pip 自报的缓存目录，默认不执行。只有勾选确认后才运行；未勾选时按钮保持禁用。可能影响后续安装速度并需要联网重新下载依赖。

### 3.16 为什么 pip 页面是灰的

找不到 `py.exe`/`python.exe`/`python3.exe`，或该解释器没有 pip，或当前进程已经提升权限。工具不会下载 Python、不会扫描注册表、不会猜路径、不会提权执行；请安装官方 Python 后用普通权限重新打开。

### 3.17 DO 缓存清理能回档吗

不能。DO 清理调用 Microsoft 签名的 `powershell.exe` 固定 System32 模块路径执行 `DeliveryOptimization\Delete-DeliveryOptimizationCache -Force`，删除的是未固定的 Delivery Optimization 缓存，不可回档，也不能取消。固定（pinned）文件保留；Windows 可能在需要时重新下载。结果不进入绿色/黄色四个隔离数字。

### 3.18 为什么 DO 页面是灰的

可能是 UAC 被设置为“不提示直接提升”、当前进程已提升、`powershell.exe` 不存在，或系统没有 `Delete-DeliveryOptimizationCache` cmdlet。运行 `p323-preview` 查看具体原因码。

### 3.19 横幅提示“数据目录不可写”怎么办

这是启动预检的 fail-closed 结果。按横幅里的路径检查当前账户是否有写权限；不要用管理员权限启动主程序。修好权限后点“重新扫描”会重新检测；如果提示超时（TIMEOUT），请重启工具再试。

### 3.20 黄色缓存重新生成后，释放/恢复会怎样

- 释放：仍然允许。原路径出现新文件不会阻止释放隔离区里的旧副本；释放只删除隔离副本，不触碰新缓存。
- 恢复：如果原路径已经有新文件，工具会拒绝恢复并显示 `RESTORE_TARGET_EXISTS`，不会覆盖新文件，也不会留下 `.restored-*` 文件。
- 绿色条目的行为不同：原路径重新出现同名对象时，永久释放仍会被拒绝，需人工复核；恢复仍使用改名方式避免覆盖。

### 3.21 开发缓存（P3.4）为什么只做 scoop/yarn/pnpm

这三家有可验证的官方缓存命令（`scoop cache rm *`、`yarn cache clean`、`pnpm store prune`），本工具只调用它们，不直接删文件。Windows Update 下载缓存、Windows.old 与旧应用数据没有同等入口，所以只做只读路线说明。三者缓存删除后无法回档；工具默认只预览，勾选确认才执行，失败不重试。

### 3.22 容量水位（P4）会不会删东西

不会。P4 只读剩余空间、写本地快照、记录卸载前后差值；模块内没有删除、移动、子进程或提权调用，`deleted_anything` 恒为 false。水位读不出来时显示 `unknown`，不会显示 `0`。

### 3.23 完整报告和诊断 JSON 有什么区别

完整报告（支持与诊断页“导出完整报告”，或 `report --out`）汇总水位、隔离区数量、谨慎区策略、最近快照和审计日志尾巴（含 DO 审计），**含本机路径**，适合自己留档。诊断 JSON 默认脱敏，适合外发排查。两者都只读，不删除任何文件。

### 3.24 隔离策略（保留期 / 暂存上限 / EFS）

隔离设置存在 `%LOCALAPPDATA%\CleanTool\settings.json`，可用图形界面“隔离与回档”页顶部或 `quarantine-settings` 命令查看与修改。

- 保留期：默认 3 天，可改 7/14/30 天或 0–365 的整数；仅决定何时允许显式释放，不会自动删除。
- 暂存上限：默认 5 GB，`0` 表示不限制。按**绿+黄隔离区合并占用**校验，超限拒绝并保留原文件。
- EFS 加密：默认关闭。开启后对新隔离副本启用 Windows EFS 加密，回档前自动解密；即使后续关闭 EFS 开关，已加密旧条目仍可正常解密恢复。若丢失 Windows 账户 EFS 密钥，加密副本将无法解密。

### 3.25 卸载跟踪三选一

P4 页签与 `p4-mode` 提供三种模式：只记基线（`baseline`，可连续记录不阻塞）、记基线并对比（`compare`，默认）、对比并自动导出完整报告（`report`）。模式持久化在 `settings.json`。本工具不替你卸载软件，也不删文件。

### 3.26 离线规则包与离线灰度评估

- 离线规则解释包只允许修改既有规则的 `title`/`explain`/`why`（每字段 ≤4000 字），不能新增规则或改 `pattern`/`tier`/`auto_select`/`deletable`，且不改变基础 `rules_hash`（不会影响 P2/P3.2.1 策略）。导入时强制校验 schema、规则 ID 与 `payload_sha256`，覆盖写入 `rulepack\overlay.json`，下次启动生效，随时可用 `rulepack-clear` 清除。
- 离线灰度评估（`rollout-check --manifest <path>`）仅读取本地 JSON 清单做确定性分桶评估，不联网、不上传任何设备标识。

## 4. 不要做的事

- 不要右键“以管理员身份运行”主程序；P3 的 UAC 由官方维护页单独发起。
- 不要手动删除 `quarantine`、`quarantine-yellow`、`index`、`cache` 或 `logs` 目录来“修复”问题。
- 不要用 `retention-days=0` 或任何提前释放参数处理真实文件。
- 不要把 `archive/` 里的旧包当作 `1.6.0-p4`。
- 不要把内部测试报告写成外部公测结论。
