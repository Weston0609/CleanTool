# P3.2 规格：谨慎区只读地图与后续执行门槛

- 状态：**P3.2.0 已实现；P3.2.1 已实现；P3.2.2 的 npm 与 pip 两个增量已实现并包含在 1.4.0-p3.2.2 候选包；P3.2.3 的 Delivery Optimization 官方 cmdlet 已实现并纳入 1.5.0-p3.2.3 候选；1.2.0/1.3.0 已归档，1.4.0 待归档**
- 日期：2026-11-29
- 适用版本：1.0.0 之后的下一阶段（v1.1）
- 前置：P0–P3.1 已冻结进 1.0.0；P2.5 外部公测已取消；P3.2.0 只读地图、P3.2.1 黄色应用缓存隔离、P3.2.2 npm 与 pip 官方命令已落地；P3.2.3 与 P4 未开始。P3.2.1 规格见 [P3_2_1_SPEC.md](P3_2_1_SPEC.md)，P3.2.2 实现见 [P3_2_2_IMPLEMENTATION.md](P3_2_2_IMPLEMENTATION.md)。

---

## 1. 为什么先写规格，不直接做“黄区清理”

P0 的黄色区有 20 条规则，但它们的风险并不相同：

- 有的只是应用缓存，关掉应用后可以重建；
- 有的是 Windows 更新/旧系统目录，只能走 Microsoft 官方接口；
- 有的是包管理器缓存，应该用包管理器自己的命令；
- 有的是旧版本软件残留，无法证明“旧版本一定不再使用”；
- 有的是系统日志，删掉会降低排障能力。

如果把它们统一做成“黄色 = 可以清”，就会绕开 P0 的“逐项确认”，也会让用户误以为黄色和绿色一样安全。P3.2 的第一条硬规则是：

> **黄色区默认不提供删除入口；P3.2.0 只做只读地图，不做执行。**

执行必须按类别拆成独立增量，每一类单独评审、单独测试、单独确认。不得用“黄区批量清理”这种笼统入口。

---

## 2. 不变量（不得被 P3.2 破坏）

1. P0 四区判定不变：RED > YELLOW > GREEN > UNKNOWN；未知永远保护。
2. 黄色区不是绿色区：不进入 P2 的 82 条 allowlist，不自动勾选，不进入四数字的“可清理候选”。
3. P2 的隔离/回档/显式释放逻辑不变；purge.py 仍是唯一永久删除入口。
4. P3.1 的固定 DISM 操作不变；P3.2 不得把普通文件清理混进提权进程。
5. 主 GUI、扫描、分类、计划、隔离、恢复、purge 仍以普通权限运行。
6. 不新增 os.remove / os.unlink / shutil.rmtree / DeleteFileW / RemoveDirectoryW / MoveFileExW 调用点；将来若需要移动黄区文件，必须单独评审隔离管线，不得复制一套移动原语。
7. 不执行 takeown / icacls 强行改权限，不结束系统进程来“解锁”，不用 cleanmgr /sageset 注册表技巧伪造官方入口。
8. 任何“预计释放多少”的数字都必须标明是观测值还是可执行量；黄色区在 P3.2.0 一律不承诺可释放。

---

## 3. 20 条黄色规则的分类

P3.2.0 只做分类和只读统计，不执行。分类是“建议路线”，不是“已授权操作”。

### 3.1 应用缓存（未来可走隔离，当前只读）

| 规则 | 路径 | 建议路线 | 说明 |
|---|---|---|---|
| YELLOW-CHROME-AI-1 | %LOCALAPPDATA%\Google\Chrome\User Data\OptGuideOnDeviceModel | app_cache | Chrome 端侧 AI 模型；删除后 Chrome 可能重新下载 |
| YELLOW-CHROME-AI-2 | %LOCALAPPDATA%\Google\Chrome\User Data\optimization_guide_model_store | app_cache | 同上，目录名随 Chrome 版本变化 |
| YELLOW-CHROME-AI-3 | %LOCALAPPDATA%\Google\Chrome\User Data\*\optimization_guide_model_store | app_cache | profile 级模型目录；必须逐个 profile 确认 |
| YELLOW-VSCODE-CACHEDDATA | %APPDATA%\Code\CachedData | app_cache | VS Code 缓存；关 VS Code 后才会释放句柄 |

> 应用缓存首批只保留 Chrome 端侧 AI 三条与 VS Code CachedData。VS Code logs/Crashpad 与系统日志一样有排障价值，归入 observe，不进入应用缓存路线。
>
> 这些目录在 P3.2.0 里只显示大小、文件数、coverage 与阻塞原因；不提供“隔离”按钮。

### 3.2 Windows 官方维护（未来只走官方接口）

| 规则 | 路径 | 建议路线 | 说明 |
|---|---|---|---|
| YELLOW-WU-DOWNLOAD | %SystemRoot%\SoftwareDistribution\Download | official_system | Windows 更新下载缓存；不能直接删，需停服务/官方清理 |
| YELLOW-DELIVERY-OPT | %SystemRoot%\SoftwareDistribution\DeliveryOptimization | official_system | Delivery Optimization 缓存 |
| YELLOW-DELIVERY-OPT-NET | %SystemRoot%\ServiceProfiles\NetworkService\AppData\Local\Microsoft\Windows\DeliveryOptimization | official_system | 网络服务账户下的 DO 缓存 |
| YELLOW-WINDOWS-OLD | %SystemDrive%\Windows.old | official_system | 旧系统；必须用 Microsoft 官方入口，当前不提供按钮 |

> P3.2 不新增 cleanmgr 或 /ResetBase 入口。Windows.old 的官方 CLI/API 入口未验证前，只有只读展示，没有操作按钮。

### 3.3 包管理器缓存（未来用官方命令，当前只读）

| 规则 | 路径 | 建议路线 | 说明 |
|---|---|---|---|
| YELLOW-NPM-CACHE | %LOCALAPPDATA%\npm-cache | package_manager | npm cache clean --force；不在本工具里直接删目录 |
| YELLOW-PIP-CACHE | %LOCALAPPDATA%\pip\Cache | package_manager | pip cache purge |
| YELLOW-SCOOP-CACHE | %USERPROFILE%\scoop\cache | package_manager | scoop cache rm * |
| YELLOW-YARN-CACHE | %LOCALAPPDATA%\Yarn\Cache | package_manager | yarn cache clean |
| YELLOW-PNPM-STORE | %LOCALAPPDATA%\pnpm\store | package_manager | pnpm store prune；不是普通缓存目录 |

> 执行第三方命令属于新的执行面：必须固定可执行文件、固定参数、无 shell、无用户输入拼接、超时、显示原始输出、失败不重试。P3.2.0 不执行。

### 3.4 系统日志（建议长期只观察）

| 规则 | 路径 | 建议路线 | 说明 |
|---|---|---|---|
| YELLOW-CBS-LOG | %SystemRoot%\Logs\CBS | observe | 组件服务日志；删了会降低排障能力 |
| YELLOW-DISM-LOG | %SystemRoot%\Logs\DISM | observe | DISM 日志；P3.1 失败时要用 |
| YELLOW-WU-LOG | %SystemRoot%\Logs\WindowsUpdate | observe | Windows Update 日志 |
| YELLOW-VSCODE-LOGS | %APPDATA%\Code\logs | observe | 日志；排障价值高，长期只观察 |
| YELLOW-VSCODE-CRASHPAD | %APPDATA%\Code\Crashpad | observe | 崩溃转储；可能含敏感信息，长期只观察 |

> 这些日志通常不大，清理收益低、支持价值高。P3.2 不建议提供清理入口。

### 3.5 旧版本软件残留（默认长期只观察）

| 规则 | 路径 | 建议路线 | 说明 |
|---|---|---|---|
| YELLOW-OLD-APP-LOCAL | %LOCALAPPDATA%\Programs\*\app-* | observe | 无法证明旧版本不再使用；可能被启动器/快捷方式引用 |
| YELLOW-OLD-APP-ROAMING | %APPDATA%\*\app-* | observe | 可能含用户配置，不是纯缓存 |

> 不做“按目录名 app-1.2.3 判定旧版本”的自动删除。若将来要做，必须引入应用所有权、安装记录、快捷方式/启动项引用检查，并单独评审。

---

## 4. P3.2.0：只读谨慎区地图

### 4.1 目标

让用户看到“黄色区有什么、为什么不能一键清、建议走哪条路”，同时不产生任何执行入口。

### 4.2 数据模型

YellowItem（只读，聚合，不保存逐文件路径）：

- rule_id：20 条黄色规则之一；
- category：chrome_ai / vscode / windows_update / windows_upgrade / package_manager / windows_logs / old_app；
- title：规则标题；
- path：规范化后的扫描根或匹配目录；
- exists：是否存在；
- is_dir：是否目录；
- size_bytes：已测得逻辑大小；
- file_count / dir_count：已测得数量；
- denied_count：拒绝访问的子项数；
- reparse_skipped：跳过的重解析点数量；
- coverage：complete / partial / missing / blocked；
- route：app_cache / official_system / package_manager / observe；
- route_label：给用户看的中文说明；
- classified：规则是否在路线表里；未知黄色规则为 false，默认 observe；
- requires_closed：规则声明的“需要关闭的应用”，只是事实字段，不做进程检测；
- blockers：例如“应用可能正在运行”“需要官方接口”“收益低/支持价值高”；
- error_count：读取/规范化失败数；
- observed_at：本次观测时间；
- deletable：**恒为 false**；
- auto_select：**恒为 false**。

不保存文件内容、不计算哈希、不读取文档/聊天内容。

### 4.3 扫描规则

- 只从 20 条黄色规则的显式根进入；不扫描整个 C:。
- 支持 exact / subtree / glob / glob_subtree，但只读取元数据（名称、大小、mtime、属性）。
- 不跟随 reparse point；遇到 reparse 记 skipped_reparse，不进入。
- 拒绝访问记 denied_count，不记 0 字节；coverage=partial。
- 单个规则可设置时间/条目预算；超时/取消/条目上限标 partial，保留已测得下限，不发布半份“完整”结果。
- 顶层 totals 按规范化路径跨规则去重；单条 item 的大小可能重叠，不能相加当总量。
- 规则包热更新后新增的黄色规则若不在路线表，默认 route=observe、classified=false、route_label=“只观察（未分类）”，不得因新规则自动获得执行路线。
- 不调用 subprocess，不执行 npm/pip/scoop/yarn/pnpm，不调用 DISM/cleanmgr。
- 不修改、不移动、不删除任何文件；结果 JSON 的 deleted_anything 恒为 false。

### 4.4 入口

- CLI：p32-scan（只读扫描）、p32-list --in <报告>（读取已导出的报告，不扫描、不读缓存）；默认 JSON 输出，便于审计。
- p32-scan 默认不落盘；--out 才写报告。服务层在内存保留本次结果，跨进程必须用 p32-list --in。
- GUI：新增“谨慎区（只读）”页；只显示表格、路线标签、blockers、coverage；**没有清理/隔离/释放按钮**。
- 结果不进入四数字；不写 P2 缓存；不改变 P2/P3.1 状态。
- 如果 P2 扫描或 P3.1 DISM 正在运行，P3.2.0 扫描返回 BUSY，不并发；BUSY 结果不带任何 0 数字。

### 4.5 文案

页面顶部固定写：

> 黄色区默认不提供删除入口。这里只展示占用和风险路线，不执行清理。  
> 应用缓存需要先关闭应用；Windows 更新/旧系统必须走官方接口；包管理器缓存应使用其官方命令；系统日志和旧版本残留默认只观察。

不得出现“可释放 X GB”“一键清理”“推荐删除”等措辞。

> “应用可能正在运行”在 P3.2.0 是静态提示；不检测进程、不强制关闭应用。

---

## 5. 后续执行增量（不在 P3.2.0 实现）

### 5.1 P3.2.1：应用缓存隔离（已实现）

候选规则：Chrome AI 三条、VS Code CachedData。VS Code logs/Crashpad 已归入 observe，不作为首批执行对象。  
前置条件：

1. 关闭应用检测：Chrome 检查 chrome.exe，VS Code 检查 Code.exe；检测不到进程不等于文件不被占用，移动失败要逐条报错。
2. 新增“黄色发行 allowlist”，按 rule_id 冻结，不复用 P2 的 82 条绿色 allowlist。
3. 隔离 manifest 升级为 v1.2：新增 policy_id（例如 p3.2-app-cache-1）和 tier=yellow；不得把黄色条目伪装成绿色。
4. 仍复用同盘移动/恢复/显式释放管线；不复制 MoveFileExW。
5. 72h 保障期是否适用于应用缓存，需要单独决定；应用缓存删了会重建，但仍应可回档。
6. 默认 dry-run/预览；逐条结果；不自动勾选。

> 这一增量会修改隔离校验的“只允许绿色”硬断言，属于高风险改动，必须单独评审，不能在 P3.2.0 顺手做。

### 5.2 P3.2.2：包管理器官方命令（npm + pip 已实现，其余候选）

前置条件：

1. 固定可执行文件解析（PATH/已知安装位置），找不到就禁用；
2. 固定参数表，无 shell、无用户输入拼接；
3. 超时、退出码、原始输出截断、失败不重试；
4. 不请求管理员权限；
5. 明确提示“可能重新下载依赖/需要联网”；
6. 先只做 npm 或 pip 一个，验证后再扩展。

> 执行第三方命令会引入供应链/网络/遥测面，优先级低于应用缓存。

实现状态（2026-11-29）：npm 与 pip 已实现，见 [P3_2_2_IMPLEMENTATION.md](P3_2_2_IMPLEMENTATION.md)。

- npm：固定 `node.exe` + `npm-cli.js` + `cache clean --force`；无 shell、无路径输入、默认预览、显式确认、300 秒超时、失败不重试、非提权；`deleted_anything=false`，结果用 `external_command` 标注；npm 缓存无法回档。
- pip：只接受 `CLEANTOOL_PIP_PYTHON`、`%SystemRoot%\py.exe`、PATH 上的 py/python/python3；`py.exe` 固定 `-3`，固定 `-m pip --disable-pip-version-check --no-input cache purge`；不覆盖 `PIP_CACHE_DIR`；探测 15 秒、执行 300 秒、失败不重试、非提权；`deleted_anything=false`，结果用 `external_command` 标注；pip 缓存无法回档。

scoop/yarn/pnpm 仍未开始，必须逐个评审。

### 5.3 P3.2.3：Windows 官方维护（DO 已实现，其余候选）

- Delivery Optimization 已实现：固定 `Delete-DeliveryOptimizationCache -Force`，每次 UAC，不使用 `-IncludePinnedFiles`，不可回档；见 [P3_2_3_SPEC.md](P3_2_3_SPEC.md) 与 [P3_2_3_IMPLEMENTATION.md](P3_2_3_IMPLEMENTATION.md)。
- Windows Update 下载缓存与 Windows.old 仍未实现；必须先验证 Microsoft 官方入口（文档/API/CLI），不能用注册表技巧或直接删目录；
- 需要 UAC 的，沿用 P3.1 的“每次 UAC、固定操作 ID、提权进程只运行 Microsoft 签名工具”；
- Windows.old 在官方入口验证前没有按钮；
- 不与 72h 隔离承诺混用。

### 5.4 不建议做

- 系统日志清理入口；
- 旧版本 app-* 目录自动删除；
- 任何“黄区一键清理”；
- 任何 takeown/icacls 强改权限；
- 任何在提权进程里清理普通文件缓存。

---

## 6. API / CLI 草案

### 6.1 CLI

    python main.py p32-scan --json [--out reports/p3_2_yellow.json] [--include-paths]
    python main.py p32-list --in reports/p3_2_yellow.json [--route app_cache] [--json]

- p32-scan 只读；默认不写任何用户文件；--out 只写报告，默认脱敏，--include-paths 才保留完整路径。
- p32-list 只读已导出的报告；不带 --in 时返回 empty/NO_INVENTORY，不伪造 0。
- 结果 schema 为 cleantool.p3.yellow_inventory.v1。
- 退出码：0 表示扫描完成（即使 coverage=partial/timeout/cancelled）；1 表示参数/读取/内部错误。GUI 服务层的 busy 通过 status=busy 返回。

### 6.2 服务层

ScanService 上的 P3.2 方法（不自建第二套服务）：

- p32_scan(...) -> dict
- p32_last() -> dict | None
- p32_list(route, limit) -> dict
- p32_status() -> dict
- 不依赖 tkinter；不 import UI；不持有删除/移动原语。
- 与 ScanCoordinator/P3Service 共用同一个单槽：扫描前检查 busy/cleanup_busy，成功后 begin_cleanup("p32_inventory") 占槽，finally 释放；不抢占 P2 扫描槽。

### 6.3 JSON 顶层字段

    {
      "schema": "cleantool.p3.yellow_inventory.v1",
      "scan_id": "20261129-...",
      "status": "complete",
      "coverage": "complete",
      "started_at": "2026-11-29T...Z",
      "finished_at": "2026-11-29T...Z",
      "duration_ms": 0,
      "tool_version": "1.1.0-p3.2",
      "rules_version": "p1.1-catalog-1",
      "rules_hash": "sha256:...",
      "max_seconds": 120.0,
      "max_files": 200000,
      "yellow_rules": 20,
      "items": [],
      "totals": {"bytes": 0, "files": 0, "dirs": 0, "denied": 0, "reparse_skipped": 0, "errors": 0, "overlap_deduped": true},
      "routes": {"app_cache": 4, "official_system": 4, "package_manager": 5, "observe": 7, "unclassified": 0},
      "errors": [],
      "deleted_anything": false
    }

每条 item 必须带 deletable=false、auto_select=false。顶层 yellow_rules 是本次规则包的黄色规则计数，不写死 20。

---

## 7. 测试矩阵（P3.2.0）

1. 20 条黄色规则全部出现，route 分类正确；不出现红/绿/未知规则。
2. 任一 item 的 deletable/auto_select 恒为 false；顶层 deleted_anything 恒为 false。
3. 只读扫描不调用 subprocess；AST 守卫扫描模块无删除/移动原语。
4. 不遍历 reparse point；reparse 计入 reparse_skipped，不进入目标。
5. 拒绝目录计入 denied_count，coverage=partial，不显示 0 字节。
6. 缺失路径 exists=false，不是错误，不伪造大小。
7. 同一路径不被多条规则重复计数；glob 规则只统计匹配目录，不把父目录整体算进去。
7.1 独立的朴素遍历（同一批黄色根、同一套 classify、按规范化路径去重）与 scan_yellow 的 totals.bytes/files/dirs 相等。occupancy 报告只暴露 Top 1000 的分层小计，不暴露全量黄色合计，因此对账以独立遍历为准，不伪造 occupancy 对账。
8. P2 扫描或 P3.1 DISM 运行时返回 BUSY；不并发。
9. 结果不写 P2 缓存、不改四数字、不改隔离区、不改 allowlist。
10. GUI 只读页没有清理/隔离/释放按钮；按钮文本中不出现“释放”“清理”。
11. schema 校验通过；旧版本/未知 schema 不被当作有效结果。
12. 运行前后 1.0.0 的 82 条 allowlist 与 rules_hash 不变。

---

## 8. 验收标准

- P3.2.0 合并后：全量测试通过；selfcheck 基线不变；1.0.0 发布包不被修改。
- 20/20 黄色规则有明确 route 和文案；没有任何执行入口。
- 真实本机只读扫描能完成，denied/reparse 如实标 partial。
- 文档明确写“只读地图，不执行清理”。
- 不新增删除原语，不新增提权入口，不新增计划任务，不联网。

---

## 9. 已拍板问题（2026-11-29）

1. **P3.2.0 是否只做只读地图？** 是；执行拆到 P3.2.1 以后。
2. **应用缓存首批范围？** Chrome 端侧 AI 三条 + VS Code CachedData。VS Code logs/Crashpad 归 observe。
3. **包管理器命令是否做？** 延后，先做只读地图。
4. **Windows.old/WU/DO 是否做？** 只在 Microsoft 官方入口验证后做；当前只读；不接受“停服务再直接删目录”。
5. **黄色隔离 manifest 是否升级 v1.2？** 单独评审，新增 policy_id 和 tier=yellow，不复用绿色断言。
6. **系统日志/旧版本残留是否永久只观察？** 是，并把 VS Code logs/Crashpad 并进去，除非出现可验证的应用所有权/官方入口。

---

## 10. 停止条件

出现以下任一情况，停止实现并回到评审：

- 需要修改 P0 四区判定或 P2 的 82 条 allowlist；
- 需要放宽 purge.py 的入口或删除前校验；
- 需要在提权进程里清理普通文件；
- 需要新增第二套移动/删除原语；
- 无法证明某个黄色目录不被应用/系统使用；
- 官方入口无法从 Microsoft 文档/系统 API 验证。

---

## 11. 当前结论

P3.2 不应从“删黄区”开始，而应从“只读地图”开始。  
P3.2.0 的交付是：**黄色规则的只读清单、路线解释、coverage 和 blockers，零执行、零删除、零提权。** 源码版本 1.1.0-p3.2 已实现并通过全量测试；1.0.0 发布包保持冻结，不因 P3.2.0 重建。  
执行增量必须逐类立项，先应用缓存，再包管理器，最后 Windows 官方维护；系统日志、VS Code 日志/崩溃转储和旧版本残留默认长期只观察。
