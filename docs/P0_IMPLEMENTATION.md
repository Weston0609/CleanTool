# C 盘清理工具 — P0 四区实现说明（v1.0）

> 状态：P0 只读实现完成。P0 没有任何删除入口，不调用回收站、DISM、进程结束或注册表写入。
> 原则：未知 ≠ 可删；未知 = 保护。红灯硬保护优先于一切放行规则。
> 说明：本文为了可读性用 / 表示路径分隔符；代码内部使用 Windows 反斜杠。
> 规则源码：cleantool/catalog.py；判定源码：cleantool/paths.py、cleantool/engine.py。

## 1. P0 边界

P0 只做：

1. Windows 路径规范化，防止短名、尾点/尾空格、..、junction 绕过。
2. 机器可读的四区规则表：红 / 黄 / 绿 / 未知。
3. 只读扫描器：只从显式白名单根出发，产出可审计清单与 JSON。
4. 路径、规则、优先级、扫描器的自动化测试。

P0 明确不做：

- 不删除文件、不移动文件、不清空回收站。
- 不结束浏览器 / IDE / 游戏进程。
- 不请求管理员权限，不自动提权。
- 不执行 DISM、cleanmgr、Delete-DeliveryOptimizationCache 或包管理器命令。
- 不写注册表、不改服务、不改启动项。
- 不做全盘 C: 递归扫描，不做按扩展名猜测可删。
- 不做文件内容识别；不把“看起来像缓存”当成可删。

当前规模（python main.py selfcheck）：

~~~text
red=66 yellow=20 green=89 total=175 operations=6
~~~

deletable=true 只表示该绿色规则在 P1 有资格进入软删除流程；P0 没有删除执行器，扫描报告固定 deleted_anything=false。

## 2. 四区语义与硬逻辑

| 区 | 颜色 | P0 自动勾选 | deletable | P0 行为 | 执行方式 |
|---|---|---|---|---|---|
| 禁碰区 | 红 | 否 | false | 只识别、只报告 | 不提供直接删除入口；只能走 Windows 官方接口 |
| 放心区 | 绿 | 是（仅规则允许时） | true | 只读扫描、只读统计 | P1 才可能软删除；P0 零删除 |
| 谨慎区 | 黄 | 否 | false（P0） | 只定义、只报告 | 逐项确认；优先官方命令/接口 |
| 未知区 | 灰 | 否 | false | 默认保护 | 不提供删除入口 |

判定优先级：

~~~text
RED > YELLOW > GREEN > UNKNOWN
~~~

硬逻辑：

1. 红灯命中即红灯，即使同一路径也命中绿灯。
2. 黄灯优先于绿灯；黄灯规则必须是具体路径，不能用整个父目录覆盖其下绿灯。
3. 未命中任何规则 = unknown，deletable=false、auto_select=false。
4. 绿色规则必须同时满足 p0_actionable=true、deletable=true、auto_select=true 才可能被自动勾选。
5. 红色 / 黄色在 P0 一律 deletable=false、auto_select=false。
6. 路径无法规范化、规则无法解析、权限拒绝、重解析点，都不得降级为绿灯。
7. P0 没有删除函数；上述布尔值只是分级元数据，不是可执行授权。

## 3. 路径规范化与匹配

normalize_path 的顺序：

1. 去除首尾空白；去除成对外层引号。
2. 拒绝空路径、含 NUL 的路径。
3. 只展开白名单环境变量：%SystemDrive%、%SystemRoot%、%WINDIR%、%USERPROFILE%、%LOCALAPPDATA%、%APPDATA%、%ProgramData%、%ProgramFiles%、%ProgramFiles(x86)%、%TEMP%、%TMP%。
   其他 %VAR% 保持字面量，不展开，最终通常落到 unknown。
4. 统一 / 为反斜杠；去掉 Windows 扩展长度前缀（以两个反斜杠加问号开头的形式）。
5. 拒绝有歧义或非法的路径组件：任何组件以 . 或空格结尾、包含 ADS 冒号、包含 < > " | ? * 或控制字符（且不是 . / .. / 盘符）直接失败，按 unknown 保护。
   这样 C:/Windows/Temp. 不会被 GetFullPathNameW 静默折叠成 C:/Windows/Temp，C:/Windows/Temp/a:b 也不会被当成普通缓存文件。
6. 调用 GetFullPathNameW 消掉 .、..、相对段。
7. 若路径存在，调用 GetLongPathNameW 把 PROGRA~1 这类 8.3 短名还原为长名。
8. 去掉尾部反斜杠（根路径 C:/ 除外）。
9. 比较时统一小写；只做路径组件边界匹配，不做字符串包含。
10. 失败返回 canonical_ok=false 的 unknown；扫描器不会尝试进入。

限制：

- 不做 realpath 跟随来扩大白名单；classify 只用 realpath 与规范化路径做比较，若路径本身或祖先穿越 reparse point，则降级为 UNKNOWN；扫描器遇到 reparse point 直接跳过并计数。
- 不存在的路径也能按字符串得到判定；但扫描器只统计实际存在的文件。短名路径若目标不存在，GetLongPathNameW 无法还原，通常 unknown。
- P0 只扫描 %SystemDrive%（默认 C:）。D:、UNC、网络路径即使被 classify 调用，也可能 unknown；它们不在 P0 扫描范围，绝不因此被当成可删。
- C:/Windows/TempX 不命中 C:/Windows/Temp；C:/Windows/Temp./x 直接失败为 unknown，不会命中 C:/Windows/Temp。

匹配方式：

| match | 含义 | 用途 |
|---|---|---|
| exact | 规范化后完全相等 | pagefile.sys、MEMORY.DMP |
| subtree | 等于根，或位于其下 | 临时目录、缓存目录、红区目录 |
| glob | 整个路径匹配通配符；* 不跨分隔符，** 跨层 | thumbcache_*.db |
| glob_subtree | 路径本身或任一祖先匹配通配符 | 浏览器多 Profile、ProgramData/*/InstallerCache |

excludes 是规则级排除；排除解析失败时 fail-closed：绿色/黄色规则不生效，红色规则继续保护。

## 4. 四区规则目录

### 4.1 禁碰区（RED，66 条）

红区不是“建议不要删”，而是规则层不提供直接删除入口。

Windows 核心（10）：System32、SysWOW64、WinSxS、Installer、System32/config、DriverStore、servicing、assembly、Fonts、INF。

系统根对象（10）：pagefile.sys、swapfile.sys、hiberfil.sys、System Volume Information、$MFT、$Extend、$Recycle.Bin、Recovery、Boot、EFI。

程序与安装器缓存（5）：Program Files、Program Files (x86)、ProgramData/Package Cache、ProgramData/*/InstallerCache、ProgramData/Microsoft/VisualStudio/Packages。

用户数据与聊天记录（9）：Documents、Desktop、Pictures、Downloads、OneDrive、Documents/Tencent Files、Documents/xwechat_files、Documents/WeChat Files、用户根目录/xwechat_files。

凭据与密钥（10）：.ssh、.gnupg、APPDATA/Microsoft/Crypto、APPDATA/Microsoft/Protect、LOCALAPPDATA/Microsoft/Credentials、APPDATA/Microsoft/Credentials、APPDATA/Microsoft/Vault、LOCALAPPDATA/Microsoft/Vault、ProgramData/Microsoft/Crypto、ProgramData/Microsoft/Protect。

安全软件 / OEM（22）：Windows Defender、Windows Security Center、McAfee、Norton、Kaspersky、Avast、AVG、Bitdefender、Trend Micro、Sophos、CrowdStrike、SentinelOne、Carbon Black、Cortex XDR、ESET、Dell、HP、Lenovo、ASUS、Acer、MSI、Samsung。

说明：

- DriverStore 比原始清单的 FileRepository 更宽，避免 DriverStore/Temp 等旁路；仍然只保护，不删除。
- pagefile.sys / hiberfil.sys 只能通过系统设置或 powercfg 管理；$Recycle.Bin 只能通过 Shell/回收站接口清空。
- 未列出的 ProgramData 安全/OEM 目录不是绿灯，默认 unknown 保护；红区清单是显式清单，不声称穷尽所有厂商。
- RED-EFI 只覆盖 C:/EFI 这一挂载形态；真实 EFI 系统分区通常不挂载为 C 盘目录，属于 P0 范围外。

### 4.2 放心区（GREEN，89 条）

绿色只表示“缓存/临时数据，P1 可考虑软删除”，不表示 P0 会删。绿色规则全部满足 p0_actionable=true、deletable=true、auto_select=true。

临时目录（3）：%TEMP%、%SystemRoot%/Temp、%SystemRoot%/SystemTemp。占用中的文件不应删除；P0 只读，P1 也必须逐文件跳过并记录。

浏览器缓存（40）：

| 浏览器 | 规则数 | 覆盖的缓存子目录 |
|---|---|---|
| Chrome | 10 | Cache、Code Cache、GPUCache、Service Worker/CacheStorage、GrShaderCache、ShaderCache、DawnGraphiteCache、DawnWebGPUCache、Media Cache、Application Cache |
| Edge | 10 | 同 Chrome |
| Brave | 5 | Cache、Code Cache、GPUCache、Service Worker/CacheStorage、GrShaderCache |
| Vivaldi | 4 | Cache、Code Cache、GPUCache、Service Worker/CacheStorage |
| Opera（Roaming） | 4 | Cache、Code Cache、GPUCache、Service Worker/CacheStorage |
| Opera（Local） | 4 | 同上 |
| Firefox | 3 | cache2、startupCache、shader-cache |

Chrome/Edge/Brave/Vivaldi/Firefox 使用 glob_subtree 覆盖多个 Profile。

明确不碰：History、Bookmarks、Login Data、Cookies、Web Data、Local Storage、IndexedDB、Extensions、Network、密码/会话/书签/扩展数据。它们不在上述缓存子目录内，通常判 unknown；若落入红区则判红。

Electron 应用缓存（28）：

| 应用 | 规则数 | 覆盖 |
|---|---|---|
| Slack | 4 | Cache、Code Cache、GPUCache、Service Worker/CacheStorage |
| Discord | 4 | 同上 |
| Notion | 4 | 同上 |
| VS Code | 4 | 同上（仅这四个 Chromium 缓存；CachedData 等在黄区） |
| Teams | 4 | 同上 |
| Postman | 4 | 同上 |
| Obsidian | 2 | Cache、Code Cache |
| Figma | 2 | Cache、Code Cache |

这些规则只匹配缓存子目录，不匹配整个应用数据目录。Local Storage、IndexedDB、登录态、工作区数据不在绿色范围。

崩溃转储与 WER（8）：LOCALAPPDATA/CrashDumps、Windows/Minidump、Windows/MEMORY.DMP（exact 文件）、LOCALAPPDATA/Microsoft/Windows/WER/ReportArchive、LOCALAPPDATA/Microsoft/Windows/WER/ReportQueue、ProgramData/Microsoft/Windows/WER/ReportArchive、ProgramData/Microsoft/Windows/WER/ReportQueue、Windows/LiveKernelReports。

缩略图 / 图标缓存（2）：LOCALAPPDATA/Microsoft/Windows/Explorer/thumbcache_*.db、iconcache_*.db。只匹配文件，不删整个 Explorer 目录。

着色器缓存（7）：NVIDIA/DXCache、NVIDIA/GLCache、NVIDIA/ComputeCache、D3DSCache、AMD/DxCache、AMD/GLCache、Intel/ShaderCache。

其他（1）：LOCALAPPDATA/Microsoft/Windows/INetCache。

### 4.3 谨慎区（YELLOW，20 条 + 6 个官方操作）

黄色在 P0 只定义、只展示、不执行；全部 p0_actionable=false、deletable=false、auto_select=false。

| 类别 | 规则数 | 内容 |
|---|---|---|
| Chrome 端侧 AI 模型 | 3 | OptGuideOnDeviceModel、optimization_guide_model_store、按 Profile 的 optimization_guide_model_store；约 4GB，删后可能重下 |
| VS Code 非 Chromium 缓存 | 3 | CachedData、logs、Crashpad；约 1–2GB，需关闭 VS Code |
| Windows 更新 / 升级 | 4 | SoftwareDistribution/Download、两处 Delivery Optimization、Windows.old |
| 包管理器缓存 | 5 | npm、pip、Scoop、Yarn、pnpm；优先官方命令 |
| Windows 日志 | 3 | Logs/CBS、Logs/DISM、Logs/WindowsUpdate；排障需要 |
| 旧版本残留 | 2 | LOCALAPPDATA/Programs/*/app-*、APPDATA/*/app-*；只作候选 |

官方操作（不是路径删除）：

| 操作 ID | 命令 | 说明 |
|---|---|---|
| OP-DISM-COMPONENT-CLEANUP | Dism.exe /Online /Cleanup-Image /StartComponentCleanup | 2–4GB，通常几分钟、最长可到 30 分钟，管理员；清理 WinSxS 旧组件，不直接删 WinSxS |
| OP-DISM-RESETBASE | Dism.exe ... /ResetBase | 之后无法卸载已安装更新；更激进 |
| OP-WU-CLEANUP | cleanmgr /sageset:1 + cleanmgr /sagerun:1 | 官方磁盘清理流程 |
| OP-NPM-CACHE | npm cache clean --force | 官方命令 |
| OP-PIP-CACHE | python -m pip cache purge | 官方命令 |
| OP-SCOOP-CACHE | scoop cache rm * | 官方命令 |

WinSxS 是红区路径；DISM 是黄区操作。两者不矛盾：红区禁止直接删，黄区只说明官方接口。

### 4.4 未知区（UNKNOWN）

以下全部 unknown，deletable=false、auto_select=false：

- 未命中任何规则的文件/目录。
- 路径无法规范化（含 NUL、空路径、尾点/尾空格组件）。
- 非白名单 %VAR% 未被展开，导致路径不落在规则内。
- 非 C: 盘、UNC、网络路径（不在 P0 扫描范围）。
- 规则解析失败（正常目录由 assert_catalog 阻止，运行期仍按保护处理）。
- 扫描器遇到 reparse point：跳过并计数，不进入目标。
- 权限拒绝：denied 单独计数；不把没权限显示成 0 字节，也不因为 0 文件就推断可删。

未知不是待确认可删，而是默认保护。P0 不提供未知区的删除入口。

## 5. 已解决的冲突

1. VS Code 同时在绿区和黄区：拆开。仅 Cache、Code Cache、GPUCache、Service Worker/CacheStorage 为绿；CachedData、logs、Crashpad 为黄。前者是 Chromium 可重建缓存，后者可能影响扩展宿主/排障。
2. WinSxS 红区 vs DISM 黄区：路径规则和操作规则分开。RED-WINSXS 保护路径；OP-DISM-* 是官方操作，P0 不执行。
3. Chrome AI 模型目录名不统一：三种都列黄，避免只认一个。
4. 红区同类缺口：补入 servicing、assembly、Fonts、INF、WeChat Files、xwechat_files 用户根目录、OneDrive、Vault/Crypto/Protect 的 Local/ProgramData 变体，以及更多安全/OEM 厂商。
5. 回收站不等于安全软删除：P0 不删除；P1 计划用同盘隔离区 + manifest + 恢复，而不是依赖回收站。
6. 权限拒绝不等于空目录：扫描器把 PermissionError 计入 denied，普通 OSError 计入 errors；类别可能仍是绿色规则，但报告必须显示 denied。
7. %TEMP% 可能被重定向：规则使用 %TEMP% 的实际值；若运行环境把 %TEMP% 指到子目录，扫描范围就是该子目录，不会自动扩大到父目录。
8. 红色优先于绿色：即使某路径同时落在绿色缓存规则和红色用户目录下，也判红；classify 按 Tier.order 排序，红在最前。

## 6. 测试与验收

运行：

~~~bat
python main.py selfcheck
python -m unittest discover -s tests -v
python main.py classify "C:/Windows/Temp/a.tmp"
python main.py scan --max-seconds 30
python main.py gui
~~~

当前结果：

- python -m unittest discover -s tests -v：33 个测试全部通过。
- python main.py selfcheck：red=66 yellow=20 green=89 total=175 operations=6。
- GUI 构造冒烟：CleanToolApp() 创建/update()/destroy() 通过。
- 只读扫描：P0 报告 deleted_anything=false；扫描只发生在显式规则根。

测试矩阵：

| 用例 | 期望 |
|---|---|
| C:/Windows/System32/drivers/etc/hosts | red |
| C:/PROGRA~1/SomeApp/cache（长名存在时） | red |
| C:/Windows/System32./foo | unknown（尾点拒绝，不折叠） |
| %TEMP%/a.tmp | green |
| %TEMP%/.ssh/id_rsa | red（红优先） |
| C:/Windows/TempX/a | unknown（组件边界） |
| C:/Windows/Temp/a.tmp | green |
| Chrome/User Data/Default/Cache/x | green |
| Chrome/User Data/Default/History | unknown/受保护 |
| Chrome/User Data/OptGuideOnDeviceModel/x | yellow |
| APPDATA/Code/Cache/x | green |
| APPDATA/Code/CachedData/x | yellow |
| C:/Users/X/Documents/a.docx | red |
| C:/Users/X/Documents/Tencent Files/a.db | red |
| C:/Random/a.bin | unknown |
| C:/Windows/SystemTemp（无权限） | 绿色规则但 denied>0，不显示为 0 字节 |

规则自审计：

tests/test_catalog.py 对每条规则构造一个自身探针路径并调用 classify，断言判定 tier 与规则 tier 一致、命中的 rule_id 就是该规则。任何新增规则如果被红区完全覆盖、或与同级规则冲突，测试会失败。

## 7. P1 之前不能做的事

- 不能把 deletable=true 当作删除授权直接调用删除 API。
- 不能在 P0 GUI 里加删除按钮。
- 不能依赖回收站作为唯一安全网。
- 不能在没有 per-file manifest 的情况下批量删除。
- 不能结束进程；需要关闭应用时，只提示用户手动关闭。
- 不能把 denied 当 0 字节，也不能把扫描超时/截断报告当作完整清单。

## 8. P1 建议

1. 同盘隔离区（例如 C:/$CleanToolQuarantine/<run-id>/）+ manifest：原路径、大小、mtime、hash、规则 ID、删除时间、结果。
2. 逐文件删除，逐文件记录成功/失败/占用；失败不阻断其他文件。
3. 恢复功能：按 manifest 原路径恢复；隔离区满/跨盘时拒绝执行，而不是静默永久删除。
4. 官方操作单独通道：DISM、Windows Update、Delivery Optimization、包管理器命令，均需显式确认和管理员权限。
5. 进程占用检测：只提示请先关闭 Chrome/VS Code，不自动结束。
6. 规则版本化与签名：规则变更可审计，避免远程下发导致误删。

## 9. 已知限制

- 规则是白名单式保守策略：未覆盖的可清理项会落入 unknown，表现为不推荐清理，这是有意的假阴性，不是漏删。
- 红区安全/OEM 清单不可能穷尽所有厂商；未列出的目录仍由 unknown 保护，但不会显示为红色。
- RED-EFI 只覆盖 C:/EFI 这一挂载形态；真实 EFI 系统分区通常不挂载为 C 盘目录，属于 P0 范围外。
- 短名还原依赖路径存在；不存在的短名路径无法保证还原，按 unknown/保护处理。
- P0 不检测进程是否运行；requires_closed 只是元数据，P1 必须真正检查。
- 扫描有 max_seconds、每类别文件数、目录展开上限；截断会显式标记 truncated=true，不能当作完整统计。
