# C 盘清理工具 — P0 风险分级规范（草案 v0.1，历史）

> 状态：历史草案，保留用于追溯设计讨论。实际实现、规则计数与验收结果以 docs/P0_IMPLEMENTATION.md 和代码为准。
> 原则：未知 ≠ 可删；未知 = 保护。红灯硬保护优先于一切放行规则。

## 1. P0 范围

P0 只做四件事：

1. 路径规范化（防止短名、junction、尾点空格等绕过）。
2. 机器可读的四区规则表（红/绿/黄/未知）。
3. 只读扫描器：只从显式白名单根目录出发，产出可审计清单。
4. 规则测试：每条绿灯路径、每条红灯路径、每种绕过手法都有用例。

P0 明确不做：删除、清空回收站、结束进程、调用 DISM、请求管理员权限、GUI 执行按钮。
黄色区在 P0 只定义，不执行。

## 2. 四区语义

| 区 | 颜色 | 自动勾选 | 可删除 | P0 行为 | 执行方式 |
|---|---|---|---|---|---|
| 禁碰区 | 红 | 否 | false | 只识别、只报告 | 不提供直接删除入口；只能走 Windows 官方接口 |
| 放心区 | 绿 | 是 | true | 只读扫描、生成计划 | P1 隔离；P1.4b 起仅显式单条永久释放 |
| 谨慎区 | 黄 | 否 | false（P0） | 只定义、只报告 | 逐项确认；优先官方命令 |
| 未知区 | 灰 | 否 | false | 默认保护 | 不提供删除入口 |

判定优先级（保守优先）：

```
RED > YELLOW > GREEN > UNKNOWN
```

- 红灯命中即红灯，即使同时命中绿灯。
- 黄灯必须比绿灯更具体；禁止用“整个父目录”做黄灯，否则会覆盖其下绿灯。
- 未命中任何规则 = unknown，deletable=false，auto_select=false。
- 任何异常（路径无法规范化、权限拒绝、重解析点）都不得降级为绿灯；按 unknown 或对应红灯处理。

## 3. 路径规范化与匹配

匹配前必须完成：

1. 只展开固定白名单环境变量：`%SystemDrive%`、`%USERPROFILE%`、`%LOCALAPPDATA%`、`%APPDATA%`、`%PROGRAMDATA%`、`%TEMP%`、`%WINDIR%`。
2. 统一分隔符、大小写不敏感比较；保留原始路径用于显示。
3. 用 `GetFullPathNameW` + `GetLongPathNameW` 取得长路径，消掉 `PROGRA~1` 这类 8.3 短名。
4. 消掉 `.`、`..`、尾随空格/点；拒绝设备路径、UNC、非 C: 盘（P0 范围外，按 unknown 保护）。
5. 规则按“路径组件边界”匹配，不做字符串包含匹配。例如 `C:\Windows\TempX` 不得命中 `C:\Windows\Temp`。
6. `*` 只匹配一层目录名；`**` 才匹配多层。绿灯尽量不用 `**`。
7. 扫描/删除都不得跟随 reparse point（junction/symlink）。遇到即跳过并记录，不能进入目标。
8. 无法规范化的路径一律 unknown，禁止猜测为绿灯。

## 4. 规则目录

### 4.1 禁碰区（RED）

系统核心：

- `C:\Windows\System32`（含子树）
- `C:\Windows\SysWOW64`
- `C:\Windows\WinSxS`
- `C:\Windows\Installer`
- `C:\Windows\System32\config`
- `C:\Windows\System32\DriverStore\FileRepository`
- 建议补充（待确认）：`C:\Windows\servicing`、`C:\Windows\assembly`、`C:\Windows\Fonts`、`C:\Windows\INF`

系统根对象：

- `C:\pagefile.sys`、`C:\swapfile.sys`、`C:\hiberfil.sys`
- `C:\System Volume Information`
- `C:\$MFT`、`C:\$Extend`、`C:\$Recycle.Bin` 结构
- `C:\Recovery`、`C:\Boot`、EFI 分区

程序目录：

- `C:\Program Files`（整棵子树）
- `C:\Program Files (x86)`（整棵子树）
- `C:\ProgramData\Package Cache`
- 各软件 InstallerCache（按厂商显式清单；未列出的 ProgramData 子目录默认 unknown 保护）

用户个人目录：

- `%USERPROFILE%\Documents`
- `%USERPROFILE%\Desktop`
- `%USERPROFILE%\Pictures`
- `%USERPROFILE%\Downloads`
- 建议补充（待确认）：OneDrive 重定向后的同名目录

聊天数据：

- `%USERPROFILE%\Documents\Tencent Files`
- `%USERPROFILE%\Documents\WeChat Files`（建议补充）
- `%USERPROFILE%\Documents\xwechat_files`
- `%USERPROFILE%\xwechat_files`（建议补充）

凭据与密钥：

- `%USERPROFILE%\.ssh`
- `%USERPROFILE%\.gnupg`
- `%APPDATA%\Microsoft\Crypto`
- `%APPDATA%\Microsoft\Protect`
- `%LOCALAPPDATA%\Microsoft\Credentials`
- `%LOCALAPPDATA%\Microsoft\Vault`
- `%PROGRAMDATA%\Microsoft\Crypto`
- `%PROGRAMDATA%\Microsoft\Protect`

安全软件 / OEM：

- `%PROGRAMDATA%\Microsoft\Windows Defender`
- `%PROGRAMDATA%\Microsoft\Security Center`
- 厂商显式清单（待补全）：McAfee、Norton、Kaspersky、Bitdefender、ESET、Avast、AVG、Trend Micro、Sophos、CrowdStrike、SentinelOne、Carbon Black、Cortex XDR，以及 Dell/HP/Lenovo/ASUS/Acer/MSI/Samsung 等 OEM 目录。
- 未在清单内的 ProgramData 目录不是绿灯，默认 unknown 保护。

### 4.2 放心区（GREEN）

临时目录：

- `%TEMP%`
- `C:\Windows\Temp`
- `C:\Windows\SystemTemp`（可能需要管理员；拒绝访问只报告，不当作 0 字节）

浏览器缓存（仅以下四类，不碰书签/密码/历史/扩展数据）：

- Chrome：`%LOCALAPPDATA%\Google\Chrome\User Data\*\Cache`
- Chrome：`...\*\Code Cache`
- Chrome：`...\*\GPUCache`
- Chrome：`...\*\Service Worker\CacheStorage`
- Edge：`%LOCALAPPDATA%\Microsoft\Edge\User Data\*` 下同样四类

Electron 应用缓存（仅同样四类）：

- Slack：`%APPDATA%\Slack\`
- Discord：`%APPDATA%\discord\`
- Notion：`%APPDATA%\Notion\`
- VS Code：`%APPDATA%\Code\`（冲突见第 5 节）

崩溃转储：

- `%LOCALAPPDATA%\CrashDumps`
- `C:\Windows\Minidump`
- `C:\Windows\MEMORY.DMP`

缩略图缓存：

- `%LOCALAPPDATA%\Microsoft\Windows\Explorer\thumbcache_*.db`（仅文件，不删整个 Explorer 目录）

着色器缓存：

- `%LOCALAPPDATA%\NVIDIA\DXCache`
- `%LOCALAPPDATA%\NVIDIA\GLCache`
- `%LOCALAPPDATA%\D3DSCache`

### 4.3 谨慎区（YELLOW，P0 只定义）

官方接口类（不是路径删除）：

- DISM 组件清理：`Dism /Online /Cleanup-Image /StartComponentCleanup`（2–4GB，通常几分钟、最长可到 30 分钟，管理员）
- Windows 更新缓存：`C:\Windows\SoftwareDistribution\Download`（先停 wuauserv）
- Delivery Optimization：官方 `Delete-DeliveryOptimizationCache`，或对应缓存目录

路径类：

- Chrome 端侧 AI 模型：`%LOCALAPPDATA%\Google\Chrome\User Data\OptGuideOnDeviceModel`
- Chrome 端侧 AI 模型（旧/变体）：`%LOCALAPPDATA%\Google\Chrome\User Data\optimization_guide_model_store`
- VS Code 非 Chromium 缓存：`CachedData`、`CachedExtensionVSIXs`、`CachedConfigurations`、`CachedProfilesData`、`logs` 等（待确认）
- 旧版本软件残留目录：`app-1.2.3` 这类命名，只能作为候选，逐项确认，不自动勾选
- 包管理器缓存：npm、pip、scoop 等，优先用官方命令清理

### 4.4 未知区（UNKNOWN）

- 未命中任何规则的文件/目录。
- 规则无法解析、路径无法规范化、权限不足、重解析点。
- 一律 deletable=false、auto_select=false，不显示“删除”按钮，只显示“受保护”。

## 5. 必须先解决的冲突

1. **VS Code 同时出现在绿区和黄区**：绿色清单说 Electron 缓存可删，黄色清单说 VS Code 缓存 1–2GB 需关程序后清理。建议：仅 `Cache`、`Code Cache`、`GPUCache`、`Service Worker\CacheStorage` 为绿；`CachedData`、`CachedExtensionVSIXs` 等为黄。
2. **WinSxS 是红区，DISM 是黄区**：两者不矛盾。红区禁止直接删 WinSxS；黄区是调用官方 DISM 的“操作”，不是路径删除。规则表要把“路径规则”和“操作规则”分开。
3. **Chrome AI 模型目录名不统一**：至少存在 `OptGuideOnDeviceModel` 与 `optimization_guide_model_store` 两种，必须都列为黄，不能只认一个。
4. **红区清单有同类缺口**：`C:\Windows\servicing`、`assembly`、`Fonts`、`INF`，以及 `WeChat Files`、OneDrive 重定向目录。建议补入红区；至少要保持 unknown 保护。
5. **回收站不等于安全软删除**：超大文件/大量文件可能被系统直接永久删除，且缺少逐文件结果。建议 P1 用同盘隔离区 + manifest + 恢复，而不是依赖回收站。
6. **权限拒绝不等于空目录**：`C:\Windows\SystemTemp` 非管理员会直接 Access Denied。必须区分“0 字节”和“没权限”，否则报告会误导用户。

## 6. P0 验收标准

- 红灯用例 100% 不得判绿；短名/尾点/junction 绕过用例 100% 不得判绿。
- 每个绿灯规则至少一个真实路径用例；每个黄灯规则至少一个“只报告不删除”用例。
- 未命中路径 100% unknown 且 deletable=false。
- 扫描器遇到 reparse point 不进入；遇到拒绝访问记录 error，不记 0 字节。
- 扫描全过程零删除、零进程结束、零注册表写入。

### 测试矩阵（草案）

| 用例 | 期望 |
|---|---|
| `C:\Windows\System32\drivers\etc\hosts` | red |
| `C:\PROGRA~1\SomeApp\cache` | red（短名归一） |
| `C:\Windows\System32.\foo` | red（尾点归一） |
| `%TEMP%\a.tmp` | green |
| `%TEMP%\.ssh\id_rsa` | red（红优先） |
| `C:\Windows\TempX\a` | unknown（边界不匹配） |
| `C:\Windows\Temp\a.tmp` | green |
| `%LOCALAPPDATA%\Google\Chrome\User Data\Default\Cache\x` | green |
| `%LOCALAPPDATA%\Google\Chrome\User Data\Default\History` | unknown/受保护（不碰） |
| `%LOCALAPPDATA%\Google\Chrome\User Data\OptGuideOnDeviceModel\x` | yellow |
| `%APPDATA%\Code\Cache\x` | green（待确认） |
| `%APPDATA%\Code\CachedData\x` | yellow（待确认） |
| `C:\Users\X\Documents\a.docx` | red |
| `C:\Users\X\Documents\Tencent Files\a.db` | red |
| `C:\Random\a.bin` | unknown |
| `C:\Windows\SystemTemp`（无权限） | error，不判 green 0B |

## 7. 非目标（P0）

- 不做全盘 `C:\` 递归扫描；只从显式白名单根出发，避免未知区噪声和误触。
- 不做文件内容识别、不做“按扩展名猜可删”。
- 不做自动结束浏览器/IDE 进程。
- 不做永久删除，不调用 `SHFileOperation` 的永久删除路径。

---

待确认项集中在第 5 节与第 3 个问题：VS Code 绿/黄拆分、红区补充范围、P0 是否严格只读。确认后再写规则引擎与扫描器。
