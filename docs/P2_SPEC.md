# P2 产品规格：放心区清理、小范围公测、3 天回档

状态：**P2.1–P2.3 已实现并验收；P2.5 外部公测已取消；0.9.7-p2.4 测试包 gate 1/3，已归档，仅作历史。P2 发行 allowlist 已冻结进 1.0.0（P0–P3.1）。**  
实现记录见 [P2_IMPLEMENTATION.md](P2_IMPLEMENTATION.md)；打包/演练见 [P2_4_IMPLEMENTATION.md](P2_4_IMPLEMENTATION.md)；公测运行见 [P2_5_BETA_PLAN.md](P2_5_BETA_PLAN.md)、[P2_5_ONBOARDING.md](P2_5_ONBOARDING.md)、[P2_5_FEEDBACK.md](P2_5_FEEDBACK.md)。  
基线：cleantool 0.8.0-p1.5（P0 四区、P1.0–P1.5 已验收）。  
当前发布版本：1.0.0（P0–P3.1）；P2.4 历史测试包：0.9.7-p2.4（gate 1/3，已归档）。  

一句话：P2 第一次把“清理”交给外部用户，但仍然只有两种动作——**移入同盘隔离区**和**显式永久释放**；3 天是恢复保障期，不是自动删除倒计时。

---

## 0. 先看结论（给审阅者）

1. **P2 可清理集 = P0 绿区 89 条中的 82 条**，不是“全绿即可清理”。7 条系统级/需要管理员的绿区规则在 P2 公测中不开放、不扫描、不提供操作；P0 四区定义不变。
2. **不自动删除**。3 天保障期内可一键回档；3 天后文件仍留在隔离区，程序不会自动 purge；只有用户显式“永久释放”并二次确认，才会删除。
3. **没有计划任务、没有定时器、没有开机自动释放**。保留期只是“可手动释放”的门槛，不是删除依据。
4. **直接复用 P1.4/P1.5 的隔离、恢复、purge 管线**，P2 只增加产品层的 allowlist、计划、确认、分批和展示；不复制 MoveFileEx，不新增删除原语。
5. **P2 仍用 Tkinter，不引入本地 HTTP/Web**。公测阶段不增加网络攻击面，也不增加删除路由。
6. **默认不勾选任何文件**；“推荐选择”只选 A 类低风险项。用户必须看到计划、确认后才会移动。
7. **单次清理 run 最多 2,000 个文件，按 100 个/批执行**；P1.5 的 100 项批次上限不变，P2 只是在产品层分批，不做隐式截断。
8. **公测限定标准权限、单用户、本机 C: 固定 NTFS 盘**；检测到管理员提升令牌、非 C:、非 NTFS、域/多用户/服务器环境时，只读，不提供清理。

需要用户确认的 9 个决策集中在第 11 节。本文按“推荐方案”写；未确认的项不作为实现承诺。

---

## 1. 目标与非目标

### 1.1 P2 要解决的问题

P1.4/P1.5 已经能安全地隔离、恢复、释放，但入口只有 CLI，且没有“发行可清理集”的概念。P2 要把这条管线产品化，同时不把“所有绿区规则”直接暴露给外部用户：

- 外部用户能看见自己机器上真实占用的放心区缓存，并按应用/类别选择。
- 选择后先生成计划，再移入隔离区；隔离不释放空间，UI 必须说清楚。
- 3 天内可一键回档；3 天后仍保留，直到用户显式永久释放。
- 所有操作仍然逐条校验，红/黄/未知零操作入口。
- 小范围公测可安装、可退出、可回滚、可支持，默认无遥测。

### 1.2 非目标（P2 明确不做）

- 不做红区、黄区、未知区的任何清理；不提供“强制删除”“管理员强制”“忽略规则”。
- 不做 DISM 组件清理、Windows Update 清理、Delivery Optimization、Chrome 端侧 AI 模型、VS Code CachedData、npm/pip/scoop 等黄区项目。
- 不做系统级清理、全用户清理、Program Files/ProgramData/Windows 目录清理。
- 不做注册表、服务、驱动、启动项、计划任务、事件日志、回收站结构、页面文件、休眠文件。
- 不做压缩隔离、不做 ZIP、不做“复制后删除”、不做跨卷移动。
- 不做目录递归删除；P2 只处理文件，空目录保留。
- 不做“到期自动释放”，不做后台 purge，不做开机 purge。
- 不做 Web/本地 HTTP API；不做遥测、不做自动更新、不做云同步。
- 不做“提前永久释放”（未满 3 天不允许 purge）；不提供 GUI 设置去缩短保留期。

---

## 2. 公测范围：谁可以参与、扫描哪些路径

### 2.1 参与者

P2 是**邀请制小范围公测**，建议 20 人，硬上限 30 人，周期 21 天。参与者需要：

- 使用个人自有的 Windows 电脑，能够自行恢复文件、能够提供反馈。
- 同意“隔离不释放空间、3 天内可回档、到期不自动删除”的产品行为。
- 同意默认不开遥测；如需诊断包，由用户显式导出并预览。
- 不在公司/学校统一管理、受 AppLocker/WDAC 限制的设备上参加首批。

### 2.2 支持环境

| 项目 | 支持 | 不支持/只读 |
|---|---|---|
| 操作系统 | Windows 10 22H2（19045）及以上；Windows 11 22H2（22621）及以上；正式版 | Windows Server、Windows Insider、预览版 |
| 架构 | x64 | ARM64、x86 |
| 账户 | 当前登录用户；标准用户令牌；管理员账户但 UAC 已过滤（非提升） | 提升的管理员令牌、SYSTEM、服务账户 |
| 设备 | 单用户个人电脑；本地交互会话 | 域/Azure AD 加入、RDS/多用户、共享电脑、虚拟机/沙盒首批 |
| 系统盘 | C: 为固定 NTFS，当前用户配置在本机 C: | 非 NTFS、ReFS、网络盘、可移动盘、C: 以外 |
| 用户配置 | LOCALAPPDATA/APPDATA 在本机 C: | 漫游配置、AppData 重定向到网络、其他用户配置 |
| 权限 | 不请求管理员；不弹 UAC | 需要管理员才能读写的路径不纳入 P2 |
| 网络 | 不需要网络；默认无网络请求 | 代理、公司网络认证不影响本地功能 |

补充：

- 如果程序检测到自己以提升令牌运行，**清理/恢复/释放按钮全部禁用**，只保留只读扫描和说明；提示“请以普通权限重新启动”。这比“规则仍然保护”更保守，减少公测爆炸半径。
- 如果 C: 不是 NTFS、当前用户 AppData 不在 C:、或隔离区无法与源文件同卷，P2 只读，不提供清理。
- 虚拟机/沙盒按不支持处理：检测到 BIOS 字符串中的明确虚拟化标记（vmware/virtualbox/hyper-v/qemu/xen/parallels）即禁用清理；该检测只识别明确标记，未标注的虚拟化环境无法可靠识别，不能用“未检测到”反推物理机。
- 不把“低磁盘空间”作为硬性拒绝条件；同盘隔离不增加已用空间。但低于 2 GB 时显示警告，并建议先释放已到期项。

### 2.3 扫描路径

P2 的“清理扫描”只扫描当前用户、P2 可清理集内的 82 条规则根，不扫描整个 C:。该扫描发布的索引必须标记 `ScanMeta.mode=p2_cleanup`；P1 默认候选扫描（`candidate`）和全盘占用索引（`occupancy`）的 scan_id 不得进入 P2 计划。

| 组 | 根的大致位置 | 规则数 | 说明 |
|---|---|---:|---|
| 用户临时 | %LOCALAPPDATA%\Temp | 1 | 占用中的文件跳过；不碰 Windows Temp/SystemTemp |
| 浏览器缓存 | Chrome/Edge/Brave/Vivaldi/Opera/Firefox 的 Cache、Code Cache、GPUCache、Service Worker CacheStorage、ShaderCache 等，按规则 pattern | 41 | 不碰历史、密码、书签、扩展数据；只碰缓存子目录 |
| Electron 缓存 | Slack、Discord、Notion、VS Code、Teams、Postman、Obsidian、Figma 的 Cache/Code Cache/GPUCache/Service Worker CacheStorage | 28 | 仅 Chromium 缓存目录；VS Code 的 CachedData 仍属黄区，不开放 |
| 崩溃转储（用户级） | %LOCALAPPDATA%\CrashDumps；%LOCALAPPDATA%\Microsoft\Windows\WER\ReportArchive、ReportQueue | 3 | 删除后崩溃诊断信息会丢失；B 类 |
| 缩略图/图标缓存 | %LOCALAPPDATA%\Microsoft\Windows\Explorer\thumbcache_*.db、iconcache_*.db | 2 | 资源管理器可能锁定；跳过并提示 |
| 着色器缓存 | NVIDIA DXCache/GLCache/ComputeCache、D3DSCache、AMD DxCache/GLCache、Intel ShaderCache | 7 | 游戏/应用可能重新编译着色器，首次启动变慢 |

**明确不扫描：**

- C:\Windows、C:\Windows\Temp、C:\Windows\SystemTemp、C:\Windows\Minidump、C:\Windows\MEMORY.DMP、C:\Windows\LiveKernelReports。
- C:\Program Files、C:\Program Files (x86)、C:\ProgramData、C:\ProgramData\Package Cache、各软件 InstallerCache。
- 其他用户目录；Documents、Desktop、Pictures、Downloads；Tencent Files、xwechat_files、WeChat Files。
- .ssh、.gnupg、证书、凭据、Vault、浏览器登录数据。
- 回收站、System Volume Information、$MFT、$Extend、Recovery、Boot、EFI、pagefile.sys、swapfile.sys、hiberfil.sys。
- 任何 reparse point、junction、symlink、UNC、网络盘、可移动盘。

**全盘占用分析：**

P1.3 的全盘只读占用 Top/目录树保留为独立工具，但 P2 公测默认关闭；不得与“清理扫描”混在一起。若保留入口，必须单独按钮、单独提示“只读统计，不修改任何文件”，并且不在本规格的清理流程内。它不能把红区变成候选。

### 2.4 公测允许/禁止的操作

允许：

- 扫描 P2 的 82 条规则根，查看候选、大小、规则 ID、解释、命中原因。
- 选中候选文件，预览计划，移入隔离区。
- 在隔离仪表盘查看条目、批次、保障期、状态。
- 恢复选中条目；恢复不覆盖原路径同名文件。
- 对已满 3 天、状态为 quarantined 的条目，显式永久释放。

禁止：

- 红/黄/未知任何操作；路径输入框；强制删除；管理员模式清理。
- 按任意目录递归收集；扫描根外的文件；其他用户文件。
- 自动选择全部、自动隔离、自动释放、后台定时释放。
- 压缩、ZIP、复制后删除、跨卷移动。
- 本地 HTTP/Web 删除接口。

---

## 3. 放心区的最终定义

### 3.1 四区不变

P0 的 tier 与优先级不变：

- RED > YELLOW > GREEN > UNKNOWN。
- 未知永远 deletable=false、auto_select=false。
- 红区硬保护。
- 绿区仍需 rule.deletable 且 rule.p0_actionable。

P2 **不新增 tier**，也不把“P2 可清理集”写成新的颜色。P2 只是在绿区之上加一层“发行操作策略”。

### 3.2 P2 可清理集：82 条，不是 89 条

P2 可清理集是 P0 绿区的一个**显式子集**，按规则 ID 冻结，共 82 条：

| 组 | 规则数 |
|---|---:|
| 用户临时（仅 GREEN-USER-TEMP） | 1 |
| 浏览器缓存 | 41 |
| Electron 缓存 | 28 |
| 用户级崩溃转储 | 3 |
| 缩略图/图标缓存 | 2 |
| 着色器缓存 | 7 |
| **合计** | **82** |

**P2 不开放的 7 条 P0 绿区规则**：

| 规则 ID | 原因 |
|---|---|
| GREEN-WINDOWS-TEMP | 系统级临时目录，可能被其他用户/服务使用；P2 不做管理员模式 |
| GREEN-WINDOWS-SYSTEMTEMP | 系统级、ACL 受限；标准权限不可靠 |
| GREEN-MINIDUMP | C:\Windows\Minidump，系统级；需要管理员 |
| GREEN-MEMORY-DMP | C:\Windows\MEMORY.DMP，系统级；需要管理员 |
| GREEN-WER-PROGRAMDATA-ARCHIVE | ProgramData，系统级/其他用户；需要管理员 |
| GREEN-WER-PROGRAMDATA-QUEUE | 同上 |
| GREEN-LIVEKERNEL | C:\Windows\LiveKernelReports，系统级；需要管理员 |

这 7 条**仍然是 P0 绿区**，不是被降级或改判；只是 P2 公测不扫描、不展示为候选、不提供操作。以后若做管理员模式，必须另立规格，不得在 P2 偷偷放开。

### 3.3 A/B 两类交互

| 级别 | 内容 | 规则数 | 交互 |
|---|---|---:|---|
| A 低风险 | 用户临时、缩略图/图标缓存、着色器缓存 | 10 | 可“推荐选择”；仍不默认勾选；仍需确认 |
| B 需确认 | 浏览器缓存、Electron 缓存、用户级崩溃转储 | 72 | 逐项确认；浏览器/Electron 需先关闭应用；崩溃转储需说明诊断信息会丢失 |

A/B 不是新的风险等级，不改变 P0 tier；只是 UI 的确认强度。全部 82 条仍然走“隔离”，没有“直接删除”。

### 3.4 可操作判定（必须全部为真）

一个文件要成为 P2 候选并可被隔离，必须同时满足：

1. 来自当前有效 P2 scope 扫描（mode=p2_cleanup）的 FileRecord，record_id 可解析，status=candidate。
2. tier=green。
3. rule.deletable=true。
4. rule.p0_actionable=true。
5. rule.id 在 P2 allowlist 中，且 allowlist 版本/哈希有效。
6. 该规则的 fingerprint 与 allowlist 中记录的一致（规则 pattern/match/excludes/可删属性没有漂移）。
7. 路径在 rule 的扫描根下，且是普通文件，不是目录、不是 reparse point。
8. 当前 P2 policy 允许该 action_class；B 类要求用户已确认“应用已关闭”。
9. 未超过单次 run 上限，且计划未过期。

任一条不满足：不进入计划；UI 显示原因；绝不“降级为可删”。

### 3.5 allowlist 与规则热更新的关系

P2 的 allowlist 是独立文件，例如 release/p2_allowlist.json，schema 为 cleantool.p2.allowlist.v1，包含：

- version、created_at、rules_version、rules_hash、entries。
- 每个 entry：rule_id、action_class（A/B）、rule_fingerprint、note。
- 不允许通配符、不允许按 category 动态扩张、不允许“未来新增绿规则自动加入”。

Fail-closed：

- allowlist 缺失、schema 不识别、版本不匹配、hash 不匹配：P2 清理整体禁用，只读可用。
- 规则包热更新后 rules_hash 与 allowlist 不一致：P2 清理禁用，提示“规则包已更新，P2 可清理集未更新，清理已暂停”；显示仍可用新规则分类，但不能操作。
- 单条规则 ID 消失或 fingerprint 变化：该条禁用；若影响多条，整体禁用并提示更新程序。
- 不允许自动回退到 89 条，也不允许自动回退到“全部绿区”。
- 只有发布新版本、重新生成 allowlist 并跑完测试后，才恢复清理。

### 3.6 与 P1.4 隔离管线的关系：复用，不复制

P2 直接复用：

- QuarantineService：同盘 MoveFileExW(flags=0)、intent-first manifest v1.1、pending→quarantined、恢复不覆盖、reconcile、aborted。
- BatchService：显式清单、每批最多 100、逐条委托、逐条结果。
- PurgeService：唯一删除原语；只接受 entry_id；保留期、状态、批次内路径、普通文件/非 reparse、size/mtime/sha256、原路径未重现等校验原样生效。

P2 新增的只是产品层 **P2CleanupService**：

- 读 allowlist、生成计划、校验 record_id、分批、聚合结果、操作串行化。
- 所有移动/恢复/释放都调用 BatchService；不直接调用 MoveFileEx，不直接 os.remove。
- 不复制、不重写、不放宽单条校验。
- 不允许“P2 快速路径”绕过 BatchService。

---

## 4. “3 天回档”的准确语义

### 4.1 定义

- 正常隔离时，每个成功变为 quarantined 的文件记录 moved_at（UTC）。启动对账凭正面证据升级的历史条目可能没有 moved_at；此时保持未知，不伪造时间。
- 保障期 = moved_at + 72 小时（3×24 小时），按 UTC 比较，UI 显示本地时间。
- 保障期内：程序运行时恢复按钮可用，一键回档。
- “可回档”的前提是隔离文件仍在、manifest 状态为 quarantined；程序未运行时不发生任何操作，用户手动删除隔离区后也无法回档。
- 保障期届满：**不自动删除**；文件仍在隔离区，仍占用磁盘；UI 标记“可释放”。
- 只有用户显式选择“永久释放”并完成二次确认，PurgeService 才删除；删除后不可回档。
- 保障期届满后，恢复仍然可用，直到该条被 purge；UI 文案写“已过保障期，仍可恢复，直到你释放”。
- 未满 72 小时：P2 不提供提前释放；PurgeService 仍会以 RETENTION_NOT_DUE 拒绝。
- 3 天是“保证至少可回档的窗口”，不是“3 天后自动清理”的承诺。

### 4.2 必须固定的文案

首页/清理确认：

> 隔离不等于删除，也不释放磁盘空间。文件会移到同盘隔离区；程序运行时，3 天内可一键回档。3 天后不会自动删除，仍占用磁盘，直到你确认“永久释放”。

（“可回档”以程序运行且隔离区未被手动删除为前提；完整边界见边界说明页。）

隔离完成：

> 已移入隔离区，尚未释放空间。保障期至 {本地时间}。到期后不会自动删除。

保障期届满：

> 3 天保障期已结束。文件仍在隔离区，磁盘空间尚未释放；确认永久释放后才会删除，且不可恢复。

永久释放确认：

> 将永久删除 {N} 个已隔离文件，释放 {X}。删除后不可回档。

禁用/拒绝：

> 当前未满 3 天保障期，不能永久释放。

> 规则包已更新，但 P2 可清理集未更新，清理已暂停；请更新程序或等待新版本。

> 当前以管理员权限运行。P2 公测只支持标准权限，清理操作已禁用；请以普通权限重新启动。

### 4.3 没有计划任务时的诚实边界

- 程序不运行时，不会发生任何释放。
- 开机、启动、切页签、扫描完成、reconcile 都不会 purge。
- 没有 Timer、没有后台线程、没有 Windows 计划任务、没有服务。
- 如果用户 30 天不开程序，文件就 30 天留在隔离区；这是预期行为，不是故障。
- 只有用户打开程序、看到到期项、点击“永久释放”、再次确认，才会删除。
- 不写“到期自动释放”“自动清理”“3 天后帮你删掉”。允许写“到期可释放”“3 天后可手动释放”。

### 4.4 时间、时钟与状态边界

- moved_at 为空、格式不合法、或无法解析：不计算到期，不允许 purge（P1.4b 返回 RETENTION_NOT_DUE）；条目保持原状态（正面证据升级的仍为 quarantined），**不迁移到 needs_review**；UI 显示“保障期未知，可恢复，不可释放”。
- 系统时钟被手动调整会影响 UTC 比较；P2 不防篡改，公测说明中写清楚“以系统时间为准”。
- pending、aborted、failed、needs_review 不进入 3 天保障期，也不允许 purge。
- quarantined 才能 purge；restored、purged 是终态。
- 如果隔离文件被外部修改、丢失，或原路径重新出现：purge 必须拒绝，标 needs_review；不自动修复。
- 恢复不按当前规则重新分类；它回到原路径，保留原名或使用 .restored-时间 后缀，不覆盖。
- 批量中每个文件有自己的 moved_at；不按批次开始时间算。

### 4.5 磁盘空间语义

- 同盘隔离是移动，不是复制：移动后 C: 已用空间基本不变。
- bytes_quarantined 是“已隔离未释放”，不是“已清理”。
- bytes_on_disk 是隔离区实际占用；与 manifest 不一致时显示警告，不自动改。
- bytes_released 只在 purge 成功后增加；不按候选大小预估。
- UI 四个数字必须分开：可清理候选 / 已隔离未释放 / 隔离区实际占用 / 已真正释放。
- 未 purge 前，禁止写“已清理 X GB”“已释放 X GB”。

---

## 5. 产品交互

### 5.1 页面

沿用 Tkinter，增加/调整：

1. **清理**：按应用/类别分组，显示候选数、大小、A/B、规则解释；展开到文件；复选框；计划栏。
2. **隔离与回档**：现有隔离仪表盘升级；四数字、保障期、批次、条目、恢复/释放按钮。
3. **风险摘要**：保留四区汇总；红/黄/未知只读。
4. **文件列表**：保留只读索引浏览；不提供路径输入。
5. **规则库**：显示规则 ID、tier、解释、P2 是否开放、allowlist 版本/hash。
6. **路径检查**：只读分类；显示命中规则和原因。
7. **边界说明**：P2 能做什么、不能做什么、3 天语义、无自动释放、无管理员、无遥测。
8. **全盘占用**：P1.3 只读功能；P2 默认关闭/独立入口；不参与清理。

不增加“高级模式”“强制删除”“自定义目录”“命令行输入框”。

### 5.2 选择与计划

- 默认不勾选任何文件。
- “推荐选择”只选 A 类（10 条规则的候选）；B 类必须用户主动展开并勾选。
- 支持按应用/类别选择；选择时从当前索引展开为明确的 record_id，不做文件系统递归。
- 计划栏实时显示：文件数、总大小、A/B 数量、需要关闭的应用、预计隔离批次。
- 单次 run 最多 2,000 个文件；超过时拒绝生成计划，提示“请减少选择或分次”，不静默截断。
- 计划有效期 10 分钟；扫描发布新索引、规则/allowlist hash 变化、用户改选，计划失效。
- 计划只接受 record_id；“按路径添加”不提供给 GUI。

### 5.3 隔离确认

确认对话框必须包含：

- 文件数、总大小、类别、需要关闭的应用。
- “隔离不释放空间；3 天内可回档；到期不自动删除。”
- 复选框“我明白隔离不是删除，也不会立即释放空间”。
- 主按钮“移入隔离区”，次按钮“取消”。

执行：

- 按 100 个/批调用 BatchService.quarantine_paths，顺序执行。
- 每批结果逐条展示；失败/跳过不阻断后续条目，但“需检查/系统性失败”按第 6.5 节停止后续批次。
- 完成后显示“已移入隔离区 N 个，跳过 M 个；尚未释放空间”；提供“撤销本次隔离”按钮（调用 restore，显式确认）。
- “撤销本次隔离”只恢复**本次 run 成功隔离且状态仍为 quarantined 的 entry_id 集合**（从 run result 的 quarantined 条目派生；不含 purged、restored、failed、needs_review）；不是“最近一次批次”，更不是整个隔离区。一次最多 2,000 项，仍按 100/批、逐条确认结果。

### 5.4 回档/恢复

- 选择条目或批次，预览原路径、大小、状态、保障期。
- 恢复不覆盖：原路径存在时，显示将使用 .restored-YYYYMMDD-HHMMSS 后缀。
- 恢复成功后刷新四数字；不显示“释放空间”。
- 恢复失败逐条显示原因；needs_review 不清空、不自动重试。
- 支持“撤销本次隔离”，作用域同 5.3：只限本次 run 的 quarantined entry_id，不是最近批次或全隔离区；仍是显式恢复，不是自动。

### 5.5 永久释放

- 只列出 status=quarantined、can_purge=true、已满 72 小时的条目。
- 支持单条或“全选到期项”；全选仍受 2,000/run、100/批限制。
- 确认对话框：文件数、bytes、不可恢复、释放后四数字变化；必须输入“释放”两个字并勾选确认，才启用红色按钮。
- 执行前逐条由 PurgeService 再校验；未到期、状态不对、文件变化、原路径重现都会拒绝。
- 结果逐条显示；bytes_released 只统计真正 purged 的条目。
- 批量 purge 没有事务；partial 时已删的不回滚，UI 必须明确。
- 没有任何“自动释放”“稍后释放”“后台释放”。

### 5.6 忙碌、取消与失败

- 同一时间只允许一个扫描或一个变更 run；不排队、不并发、不静默延迟。
- 扫描中：清理/恢复/释放按钮禁用；请求返回 BUSY/SCAN_IN_PROGRESS。
- 变更中：扫描按钮禁用；规则热更新拒绝；其他变更拒绝。
- 取消：只在批次边界生效；当前 100 项批次会跑完；已完成的批次不回滚；UI 写“正在完成当前批次”。
- 关闭程序：不保证中断安全；下次启动 reconcile，pending/双存在/双缺失进入 needs_review；不自动 purge。
- 隔离区 summary 出现 needs_review/errors 时：禁止新的清理与释放；允许恢复/查看；提示联系支持或使用 CLI 诊断。

### 5.7 结果与审计

- 每次 run 生成 cleantool.p2.run.v1 结果：plan_id、scan_id、rules_version/hash、allowlist_version/hash、started_at/finished_at、items、summary、deleted_anything、bytes_released。
- 隔离/恢复 run 的 deleted_anything 固定 false；只有 purge run 可能 true。
- 每条保留底层 quarantine/purge result，并附加 record_id、action_class、batch_index。
- UI 可导出本次 run 的 JSON（用户显式操作），默认不包含文件内容。

---

## 6. 产品层架构与安全守卫

### 6.1 组件

- **P2Policy**：加载并校验 allowlist；提供 check(rule, path) 和 fingerprint。
- **P2CleanupService**：计划、分批、结果聚合；不实现移动/删除。
- **OperationCoordinator**：扫描与变更互斥的单槽；状态 idle/running/cancelling；BUSY 不排队。
- **ScanMeta.mode 新增 `p2_cleanup`**：P2 清理扫描专用；`candidate`/`occupancy` 仅用于各自视图，不能作为 P2 候选来源。
- **ScanService 增加 P2 scope**：只扫 82 条 allowlist 根，发布 `mode=p2_cleanup` 索引；P1 默认扫描行为不变。
- **GUI**：只调用 P2CleanupService/ScanService；不直接调用 QuarantineService/PurgeService。
- **CLI**：P2 可以保留现有命令用于支持/诊断；公测用户不需要命令行。CLI 默认 dry-run 不变。

### 6.2 计划对象

P2 计划只存在内存，不持久化：

- schema：cleantool.p2.plan.v1。
- plan_id、created_at、expires_at（10 分钟）。
- scan_id、scan_mode（必须为 p2_cleanup）、rules_version、rules_hash、allowlist_version、allowlist_hash。
- items：record_id、path、size、mtime_ns、rule_id、action_class、status。
- summary：count、bytes、A/B 数量、需要关闭的应用。
- 计划生成时即校验全部条目；不把“校验”推迟到 apply。

### 6.3 入口守卫顺序（plan）

1. P2 policy 有效；规则包 hash 与 allowlist 一致。
2. 非提升令牌；OS/架构/C: NTFS/单用户/当前配置在本机满足。
3. 没有扫描或变更在跑。
4. scan_id 是当前 P2 scope 扫描发布的 `mode=p2_cleanup` 索引；`candidate`/`occupancy`/未知 mode 一律拒绝；索引可读。
5. record_id 属于该 scan；status=candidate；tier=green；rule 在 allowlist；fingerprint 一致。
6. 路径在 rule 根下；普通文件；非 reparse；不在隔离区/索引目录内。
7. 文件当前 size/mtime_ns 与索引记录一致；不一致标 stale，不进入计划。
8. 文件数 ≤ 2,000；去重后仍 ≤ 2,000。
9. 生成计划；不移动任何文件。

### 6.4 入口守卫顺序（apply）

1. plan 存在、未过期、plan_id 匹配。
2. 当前 scan_id、scan_mode=p2_cleanup、rules_hash、allowlist_hash 与 plan 一致；否则整单拒绝，不做半批。
3. 从当前索引按 record_id 重新解析条目，不信任计划里的 path 字符串；对解析出的路径重新 lstat，核对 size/mtime_ns、普通文件、非 reparse。
4. 重新走 P2Policy + classify；任何一条不再满足，整条标 rejected；不“尽量删”。
5. 按 100 个/批调用 BatchService.quarantine_paths；不直接调用 MoveFileEx。
6. 每批结果落审计；若出现 needs_review、quarantine 内部错误、policy 失效，停止后续批次。
7. 聚合 run 结果；deleted_anything=false。

### 6.5 失败策略

- 单条文件变化/被占用/无权限：该条 rejected/failed；继续同批其他条；不重试循环。
- 单条 needs_review：停止后续批次；保留现场；UI 显示“隔离区需检查”。
- 批次 busy（扫描插入）：整批拒绝；不执行半批。
- 规则/allowlist hash 变化：整单拒绝；不执行任何新批次。
- 计划过期：整单拒绝；要求重新扫描/计划。
- 取消：当前批次完成，后续不再开始；结果标 cancelled；已隔离条目仍可恢复。
- 异常：捕获为 run error；不自动回滚已完成的移动。

### 6.6 释放/恢复守卫

- 恢复：只接受 entry_id；BatchService.restore_entries；恢复前 QuarantineService 重新校验 size/mtime/sha256；不覆盖。
- 释放：只接受 entry_id；只允许 quarantined + 已到期；BatchService.purge_entries；PurgeService 原有硬断言全部保留。
- 任何路径字符串都不能进入 purge；GUI 不显示“按路径释放”。
- 不新增删除原语；test_no_deletion_primitives_in_package 仍只允许 cleantool/purge.py 出现 os.remove(。
- 不新增 MoveFileEx 调用点；仍只在 cleantool/quarantine.py。全包按 **AST 调用点**检查 `MoveFileExW`/`MoveFileEx`，只允许 `quarantine.py`；`gui.py` 等说明文案里的同名字符串不算调用，不能误报。与 `os.remove(` 只允许在 purge.py 对称。
- 全包扫描必须包含 P2 新增模块；白名单测试需要一条反向用例：临时模块包含真实 `MoveFileExW` 调用时扫描器必须报告；不要把反向用例写进产品模块。
- P2 模块中不得出现删除原语调用；不得出现 MoveFileEx/MoveFileExW 调用；注释/文案里的同名字符串在 AST 守卫中不计数。

---

## 7. 公测分发、数据与退出

### 7.1 分发

- 便携目录/zip，不写安装器、不注册服务、不写启动项、不建计划任务、不请求管理员。
- 可执行文件 manifest 使用 asInvoker；如果检测到提升令牌，清理禁用。
- P2.4 三机演练包采用**官方 CPython 3.12.6 embed-amd64 + 可读源码 + .bat 启动器**；不依赖系统 Python，不做 PyInstaller 编译，降低未签名 exe 的杀软误报。Python 版本在本轮包内锁定为 3.12.6，并记入 packaged.json 与构建 JSON。
- 若构建环境带 Tkinter，构建脚本复制 Tk 运行时；若没有，包必须明确 `gui_included=false`，只提供 CLI/演练入口，不得把 CLI-only 包宣称为完整 GUI 公测包。正式公测包必须捆绑 Tkinter（或明确仅 CLI），并以实际构建结果为准。
- one-folder 优先，避免 one-file 解压和杀软误报；发布包提供 SHA256；不自动更新；旧隔离区/manifest 必须可读。
- 发布包提供 SHA256；能签名就签名；不能签名时在公测说明中如实告知 SmartScreen，不要求用户关闭 Defender。
- 不自动更新；新版本手动替换；旧隔离区/manifest 必须可读。

### 7.2 数据与隐私

- 默认无遥测、无网络请求、无云同步、无自动上传。
- 本地日志：%LOCALAPPDATA%\CleanTool\logs，滚动上限 5 个 × 2 MB；不记录文件内容。
- 隔离区：%LOCALAPPDATA%\CleanTool\quarantine；索引/缓存：%LOCALAPPDATA%\CleanTool。
- 诊断导出必须用户显式点击，先预览；默认把用户名替换为 %USERNAME%，不包含文件内容；是否包含路径由用户确认。
- 不收集浏览器历史、密码、书签、聊天内容；P2 只处理缓存文件。

### 7.3 退出/卸载

- 退出程序不会删除隔离区。
- 删除程序目录不会删除 %LOCALAPPDATA%\CleanTool；UI 提供“打开数据目录”。
- 退出公测前建议：恢复需要保留的文件，或释放已到期项；不要手动删隔离区。
- 如果用户手动删了隔离区，回档不可用；UI 要在边界说明中写明。
- 提供“全部恢复”显式按钮（仍逐条校验、不覆盖），不做“卸载时自动恢复/自动删除”。

---

## 8. 验收标准

### 8.1 安全验收（必须全过）

- 57 条代表路径分类矩阵不变，0 mismatch。
- 红/黄/未知探针全部不能进入计划；直接调用 P2 API 也被拒绝。
- allowlist 外规则即使 tier=green、deletable=true，也不能操作。
- 规则 fingerprint 漂移、allowlist 缺失、rules_hash 不一致：清理整体禁用，不降级。
- 非 C:、非 NTFS、提升令牌、域/多用户环境：清理禁用，只读。
- 全包按 AST 调用点扫描（含 P2 新增模块）无越权移动/删除；`MoveFileExW`/`MoveFileEx` 只在 quarantine.py；`os.remove(` 只在 purge.py；UI 文案字符串不误报。
- 无计划任务、无 Timer、无后台 purge；启动/reconcile/扫描完成都不 purge。
- 未满 3 天 purge 必拒绝；到期但未显式释放，文件仍在。
- moved_at 未知的 quarantined 条目保持 quarantined、不伪造时间、不 purge、不迁移到 needs_review。
- 恢复不覆盖；同名使用 .restored-时间；恢复后 hash 一致。
- 批量 partial 不回滚；结果逐条可审计；deleted_anything 语义正确。
- 无网络请求；无遥测；无管理员提权。

### 8.2 功能验收

- 扫描只覆盖 82 条规则根，发布 mode=p2_cleanup；7 条不开放规则不出现候选。
- P2 候选只来自 mode=p2_cleanup 索引；P1 candidate/全盘 occupancy 的 scan_id 传入 P2 plan 直接拒绝。
- 计划显示文件数/字节/A/B/需关闭应用；默认不勾选。
- 2,000/run、100/批边界：2,001 拒绝且不执行；100/101 分批正确。
- 扫描/变更互斥；BUSY 不排队；取消只在批次边界。
- 3 天前/中/后：恢复可用；purge 前拒绝、后允许；UI 文案一致。
- 隔离/恢复/释放结果通过 JSON Schema；四数字数据源正确。
- 隔离区 needs_review 时禁止新清理/释放，允许恢复。
- 应用未关闭时，锁定文件跳过并逐条说明，不误报成功。

### 8.3 公测验收

- 先内部 3 台机器跑通“扫描→隔离→恢复→到期→释放”全流程。
- 20 名外部用户、21 天；硬上限 30。
- 0 起红/黄/未知误操作；0 起不可恢复的数据丢失；0 起自动 purge。
- 恢复演练 100% 成功（受控文件集，排除人为删除隔离区）。
- 用户能正确理解“隔离不释放空间”；问卷/访谈验证，不只看点击率。
- 任一停止条件触发，立即暂停公测、保留日志/隔离区、修复后再发版。
- 机器 gate 由 `tools/beta_gate.py` 离线校验；20 人/21 天/硬上限 30 固定，ledger 不能下调门槛；任何 P0 或 hard category 事件即使标记 closed 也阻塞。

### 8.4 停止条件

- 任何红/黄/未知文件被移动或删除。
- 任何无法恢复的数据丢失。
- 任何未显式确认的 purge。
- 隔离 manifest 损坏导致无法判断文件位置。
- 程序要求管理员权限才能完成核心流程。
- 发现未声明的网络请求/遥测。
- 大面积杀软误报或无法启动。

---

## 9. 测试矩阵（实现阶段必须覆盖）

| # | 场景 | 期望 |
|---:|---|---|
| 1 | 82 条 allowlist 全量校验 | 全部存在、green、deletable、p0_actionable、fingerprint 一致 |
| 2 | 7 条不开放规则 | 不扫描、不候选、不可计划 |
| 3 | allowlist 缺一条 | 该条禁用；整体策略按 fail-closed 处理 |
| 4 | 规则 pattern 被热更新 | rules_hash 不一致，清理禁用，只读可用 |
| 5 | 红/黄/未知路径直接传给 P2 API | 拒绝，0 移动 |
| 6 | 任意路径输入/通配符/目录 | GUI 不接受；API 不接受路径 |
| 7 | 计划过期 | 拒绝，不移动 |
| 8 | 扫描后文件被修改 | stale，拒绝该条，不移动 |
| 9 | 扫描后索引被新扫描替换 | 整单拒绝，不半批 |
| 10 | 选择 2,000 / 2,001 | 2,000 分批；2,001 整单拒绝 |
| 11 | 100 / 101 项 | 1 批 / 2 批；每批 ≤100 |
| 12 | 扫描中发起清理 | BUSY，不执行 |
| 13 | 清理中发起扫描 | BUSY，不执行 |
| 14 | 清理中规则热更新 | 拒绝，不切换 |
| 15 | 取消 | 当前批完成，后续不开始；不回滚 |
| 16 | 锁定文件/无权限 | 逐条跳过/失败，不误报成功 |
| 17 | reparse point | 跳过/拒绝，不跟随 |
| 18 | 长路径/Unicode/空格 | 正常处理；不截断 |
| 19 | 恢复同名冲突 | .restored-时间，不覆盖 |
| 20 | 恢复后 hash 校验 | 一致；不一致 needs_review |
| 21 | 未满 72h purge | RETENTION_NOT_DUE |
| 22 | 满 72h 未点击 | 文件仍在，不自动 purge |
| 23 | 启动/reconcile/扫描完成 | 不 purge |
| 24 | 到期后恢复 | 允许，标“已过保障期” |
| 25 | manifest 双存在/双缺失 | needs_review，不 purge |
| 26 | 原路径重现 | purge 拒绝；恢复不覆盖 |
| 27 | 提升令牌/非 NTFS/非 C: | 清理禁用，只读 |
| 28 | 无网络环境 | 全部功能可用；0 网络请求 |
| 29 | 四数字 | 候选/隔离/实际占用/已释放不混淆 |
| 30 | 文案 | 不出现“到期自动删除/自动释放”的肯定承诺 |
| 31 | moved_at 为空/非法 | 保持 quarantined，不伪造时间；不 purge；UI“保障期未知” |
| 32 | MoveFileEx 调用点白名单 | AST 全包扫描仅 quarantine.py 有 MoveFileExW/MoveFileEx 调用；P2 模块真实调用即失败；UI 字符串不误报 |
| 33 | P1 candidate/occupancy 索引 | 传入 P2 plan 直接拒绝，0 移动 |
| 34 | 撤销本次隔离 | 只恢复本次 run 的 quarantined entry_id；不含 purged；不是最近批次/全隔离区 |
| 35 | 重复路径防御 | 两个 record_id 指向同一路径时整单 INVALID_SELECTION，0 移动；正常索引 path_key 唯一 |
| 36 | 虚拟机标记 | 检测到 BIOS 明确虚拟化标记即 ENVIRONMENT_UNSUPPORTED，只读；未检测到不能反推物理机 |
| 37 | MoveFileEx 反向用例 | 临时模块的 ctypes Attribute 调用必须被 AST 扫描报告；反向用例不进产品模块 |

---

## 10. 风险与缓解

| 风险 | 后果 | 缓解 |
|---|---|---|
| 用户以为“隔离=释放空间” | 失望、重复操作 | 四数字 + 确认文案 + 完成后明确“尚未释放” |
| 3 天被理解成“3 天后自动删” | 信任受损 | 固定文案“不会自动删除”；无计划任务；验收检查 |
| 绿区规则被热更新扩大 | 越权清理 | allowlist 独立、规则 hash 固定、fingerprint、fail-closed |
| 扫描结果过期 | 移错文件 | record_id + 计划 TTL + apply 重新 lstat/分类 |
| 批量中途失败 | 状态不一致 | 逐条结果、停止条件、needs_review、不回滚已移动项 |
| 文件被应用占用 | 部分失败 | 关闭应用提示；逐条跳过；不重试循环 |
| 用户手动删隔离区 | 无法回档 | 边界说明 + 数据目录入口 + 不承诺人为破坏后的恢复 |
| 时钟被调整 | 保障期显示异常 | UTC 比较；公测说明“以系统时间为准” |
| 杀软拦截/误报 | 无法使用 | 便携、不提权、签名（如可能）、不要求关闭 Defender |
| 外部用户环境差异 | 不可复现 | 支持矩阵 + 环境自检 + 只读降级 + 诊断导出 |

---

## 11. 需要用户确认的决策

| # | 决策 | 推荐 | 备选/影响 |
|---:|---|---|---|
| D1 | P2 可清理集 | 82 条（排除 7 条系统级） | 89 条全开：需要管理员模式/更大风险，不建议公测 |
| D2 | 默认勾选 | 不勾选；只有“推荐选择”选 A 类 10 条 | 自动勾选 A：更省事，但用户可能不看计划就确认 |
| D3 | 3 天语义 | 保障期；到期不自动删；手动释放；不提前释放 | 到期自动删：需要真实调度器和新的用户授权原则，不建议 |
| D4 | GUI 是否提供永久释放 | 提供，但仅到期项 + 输入“释放”二次确认 | 仅 CLI 释放：更保守，但产品不完整，用户无法回收空间 |
| D5 | 单次 run 上限 | 2,000 文件；100/批；超出拒绝不截断 | 100/run：最保守，但清不动真实缓存 |
| D6 | 全盘占用分析 | P2 默认关闭，独立只读入口 | 完全移除：少一个观察工具；默认开启：超出公测范围 |
| D7 | 提升令牌 | 禁用清理/恢复/释放，只读 | 允许提升：扩大爆炸半径，不建议 |
| D8 | 规则热更新 | P2 清理固定 rules_hash；漂移即暂停 | 允许跟随：方便但可能扩大可清理集，不建议公测 |
| D9 | 公测规模 | 20 人、21 天、硬上限 30 | 10 人/14 天：更小；30 人：样本更多但支持压力大 |

如果全部同意，回复“按推荐执行”即可；如需改某一项，只改对应项，不连带改其他原理。

---

## 12. 实施顺序（批准后才开始）

- **P2.0 规格批准**：本文；不改代码。
- **P2.1 策略层**：allowlist schema/文件、P2Policy、82 条冻结、规则 fingerprint、fail-closed 测试；仍不接 GUI。
- **P2.2 服务层**：P2CleanupService、OperationCoordinator、计划/分批/审计；只调用现有 BatchService；不新增原语。
- **P2.3 GUI**：清理页、隔离/回档页、释放二次确认、文案、边界说明；仍无强制/路径输入。
- **P2.4 打包与公测准备**：便携包、环境自检、日志/诊断、支持文档、内部 3 台演练。当前便携包/日志/诊断/支持文档/三机演练已完成，**三机门槛 3/3**（machine-1、machine-2、machine-4；machine-3 未重跑，由 machine-4 替代）。
  - 演练报告在写入前脱敏：包根→`<package>`、`%LOCALAPPDATA%`、`%USERPROFILE%`、账户名路径组件→`%USERNAME%`；`policy.path` 不得落原始 `xwechat_files\wxid_...` 路径。未来 20 份公测报告必须天然脱敏，不能依赖人工清洗。
  - `verify_drills.py --expected-version` 默认当前构建版本；报告 `tool_version` 不完全一致即 fail，旧版本报告不能混入当前 gate。
- **P2.5 小范围公测**：20 人/21 天；按停止条件随时暂停。运行资料见 [P2_5_BETA_PLAN.md](P2_5_BETA_PLAN.md)、[P2_5_ONBOARDING.md](P2_5_ONBOARDING.md)、[P2_5_FEEDBACK.md](P2_5_FEEDBACK.md)；台账由 `tools/beta_gate.py` 离线校验，默认要求版本精确匹配。当前运行包已就绪，但**尚未招募外部参与者**；不得用空台账或伪造数据宣称 gate 通过。

每一阶段都要：全量测试、selfcheck、真实只读/隔离 smoke、JSON Schema 校验、文档更新；未过门槛不进入下一阶段。

---

## 附录 A：P2 可清理集 82 条规则 ID

### A.1 用户临时（1）

- GREEN-USER-TEMP

### A.2 浏览器缓存（41）

- GREEN-CHROME-CACHE
- GREEN-CHROME-CODE-CACHE
- GREEN-CHROME-GPUCACHE
- GREEN-CHROME-SERVICE-WORKER-CACHESTORAGE
- GREEN-CHROME-GRSHADERCACHE
- GREEN-CHROME-SHADERCACHE
- GREEN-CHROME-DAWNGRAPHITECACHE
- GREEN-CHROME-DAWNWEBGPUCACHE
- GREEN-CHROME-MEDIA-CACHE
- GREEN-CHROME-APPLICATION-CACHE
- GREEN-EDGE-CACHE
- GREEN-EDGE-CODE-CACHE
- GREEN-EDGE-GPUCACHE
- GREEN-EDGE-SERVICE-WORKER-CACHESTORAGE
- GREEN-EDGE-GRSHADERCACHE
- GREEN-EDGE-SHADERCACHE
- GREEN-EDGE-DAWNGRAPHITECACHE
- GREEN-EDGE-DAWNWEBGPUCACHE
- GREEN-EDGE-MEDIA-CACHE
- GREEN-EDGE-APPLICATION-CACHE
- GREEN-BRAVE-CACHE
- GREEN-BRAVE-CODE-CACHE
- GREEN-BRAVE-GPUCACHE
- GREEN-BRAVE-SERVICE-WORKER-CACHESTORAGE
- GREEN-BRAVE-GRSHADERCACHE
- GREEN-VIVALDI-CACHE
- GREEN-VIVALDI-CODE-CACHE
- GREEN-VIVALDI-GPUCACHE
- GREEN-VIVALDI-SERVICE-WORKER-CACHESTORAGE
- GREEN-OPERA-CACHE
- GREEN-OPERA-CODE-CACHE
- GREEN-OPERA-GPUCACHE
- GREEN-OPERA-SERVICE-WORKER-CACHESTORAGE
- GREEN-OPERA-LOCAL-CACHE
- GREEN-OPERA-LOCAL-CODE-CACHE
- GREEN-OPERA-LOCAL-GPUCACHE
- GREEN-OPERA-LOCAL-SERVICE-WORKER-CACHESTORAGE
- GREEN-FIREFOX-CACHE2
- GREEN-FIREFOX-STARTUPCACHE
- GREEN-FIREFOX-SHADER-CACHE
- GREEN-INETCACHE

### A.3 Electron 缓存（28）

- GREEN-SLACK-CACHE
- GREEN-SLACK-CODE-CACHE
- GREEN-SLACK-GPUCACHE
- GREEN-SLACK-SERVICE-WORKER-CACHESTORAGE
- GREEN-DISCORD-CACHE
- GREEN-DISCORD-CODE-CACHE
- GREEN-DISCORD-GPUCACHE
- GREEN-DISCORD-SERVICE-WORKER-CACHESTORAGE
- GREEN-NOTION-CACHE
- GREEN-NOTION-CODE-CACHE
- GREEN-NOTION-GPUCACHE
- GREEN-NOTION-SERVICE-WORKER-CACHESTORAGE
- GREEN-VSCODE-CACHE
- GREEN-VSCODE-CODE-CACHE
- GREEN-VSCODE-GPUCACHE
- GREEN-VSCODE-SERVICE-WORKER-CACHESTORAGE
- GREEN-TEAMS-CACHE
- GREEN-TEAMS-CODE-CACHE
- GREEN-TEAMS-GPUCACHE
- GREEN-TEAMS-SERVICE-WORKER-CACHESTORAGE
- GREEN-POSTMAN-CACHE
- GREEN-POSTMAN-CODE-CACHE
- GREEN-POSTMAN-GPUCACHE
- GREEN-POSTMAN-SERVICE-WORKER-CACHESTORAGE
- GREEN-OBSIDIAN-CACHE
- GREEN-OBSIDIAN-CODE-CACHE
- GREEN-FIGMA-CACHE
- GREEN-FIGMA-CODE-CACHE

### A.4 用户级崩溃转储（3）

- GREEN-CRASHDUMPS
- GREEN-WER-LOCAL-ARCHIVE
- GREEN-WER-LOCAL-QUEUE

### A.5 缩略图/图标缓存（2）

- GREEN-THUMBCACHE
- GREEN-ICONCACHE

### A.6 着色器缓存（7）

- GREEN-NVIDIA-DXCACHE
- GREEN-NVIDIA-GLCACHE
- GREEN-NVIDIA-COMPUTE
- GREEN-D3DSCACHE
- GREEN-AMD-DXCACHE
- GREEN-AMD-GLCACHE
- GREEN-INTEL-SHADER

---

## 附录 B：P2 不开放的 7 条绿区规则

- GREEN-WINDOWS-TEMP
- GREEN-WINDOWS-SYSTEMTEMP
- GREEN-MINIDUMP
- GREEN-MEMORY-DMP
- GREEN-WER-PROGRAMDATA-ARCHIVE
- GREEN-WER-PROGRAMDATA-QUEUE
- GREEN-LIVEKERNEL

这些规则仍属于 P0 绿区；P2 不扫描、不候选、不操作。不是删除规则，也不是降级。

---

## 附录 C：一句话给公测用户

> 这个版本只清理当前用户的缓存，不碰文档、桌面、下载、聊天记录、密钥和系统目录。清理会先把文件移到同盘隔离区，3 天内可以一键回档；3 天后不会自动删除，仍占用磁盘，直到你确认“永久释放”。程序不需要管理员权限，也没有后台自动释放。
