# P3.2.1 规格：谨慎区应用缓存隔离

- 状态：**源码已实现并验收（2026-11-29）**；P3.2.0 只读地图已完成，P3.2.1 源码能力、真实 CLI 合成 E2E 与包内 E2E 均已通过；1.2.0-p3.2.1 候选包已构建并归档，P3.2.1 继续包含在 1.3.0-p3.2.2 候选包（未对外分发）。
- 当前源码版本：`1.2.0-p3.2.1`；1.0.0 发布包保持 P0–P3.1 冻结，不包含本阶段，已归档到 `release/archive/1.0.0/` 供回滚。
- 依赖：P0 四区、P1.4a/P1.4b 隔离与释放、P1.5 批量、P3.2.0 只读地图。
- 本文只覆盖“谨慎区应用缓存”这一小步；包管理器、Windows 更新缓存、Windows.old、旧版本残留、系统日志不在本步执行范围内。

## 1. 结论先行

P3.2.1 只做四件事：

1. 只允许 **4 条黄色应用缓存规则**进入一个独立的黄色清理 allowlist：
   - `YELLOW-CHROME-AI-1`
   - `YELLOW-CHROME-AI-2`
   - `YELLOW-CHROME-AI-3`
   - `YELLOW-VSCODE-CACHEDDATA`
2. 选中后仍是**同盘移入隔离区**，不是删除；隔离区与绿色隔离区分开。
3. Chrome / VS Code 是否关闭必须检测；**运行中或无法确认时一律拒绝**，不提供“仍然继续”。
4. 黄色条目可以恢复；满 72 小时后可以走与绿色相同的**显式永久释放**流程，仍然逐条校验、输入“释放”、不自动删除。

P3.2.1 不改变：

- P0 四区判定与红区硬保护；
- P2 的 82 条绿色 allowlist 和绿色四数字；
- P3.1 固定 DISM；
- `cleantool/purge.py` 是唯一永久删除原语的约束。

## 2. 范围

### 2.1 纳入

| 规则 | 应用 | 路线 | 已知副作用 |
|---|---|---|---|
| `YELLOW-CHROME-AI-1` | Google Chrome 端侧 AI | 应用缓存 | Chrome 可能重新下载模型 |
| `YELLOW-CHROME-AI-2` | Google Chrome 端侧 AI | 应用缓存 | 同上 |
| `YELLOW-CHROME-AI-3` | Google Chrome 端侧 AI | 应用缓存 | 同上 |
| `YELLOW-VSCODE-CACHEDDATA` | Visual Studio Code | 应用缓存 | VS Code 首次启动可能重建缓存 |

### 2.2 不纳入

- `YELLOW-VSCODE-LOGS`、`YELLOW-VSCODE-CRASHPAD`：排障价值高，继续只观察。
- `YELLOW-NPM-CACHE`、`YELLOW-PIP-CACHE`、`YELLOW-SCOOP-CACHE`、`YELLOW-YARN-CACHE`、`YELLOW-PNPM-STORE`：必须走包管理器官方命令，P3.2.2 单独评审。
- `YELLOW-WU-DOWNLOAD`、`YELLOW-DELIVERY-OPT`、`YELLOW-DELIVERY-OPT-NET`、`YELLOW-WINDOWS-OLD`：必须验证 Microsoft 官方入口，P3.2.3 单独评审。
- `YELLOW-CBS-LOG`、`YELLOW-DISM-LOG`、`YELLOW-WU-LOG`、`YELLOW-OLD-APP-LOCAL`、`YELLOW-OLD-APP-ROAMING`：继续只观察。

### 2.3 非目标

- 不做黄色区的“一键全选”或自动推荐；默认不勾选。
- 不做路径输入、通配、目录递归、强制删除或“高级模式”。
- 不结束 Chrome / VS Code 进程，不调用 `taskkill`，不写注册表。
- 不把黄色条目混进 P2 绿色 allowlist，不改变 P2 的 82 条与绿色四数字。
- 不做调度器、计划任务、后台自动释放。

## 3. 黄色 allowlist（独立文件）

新增 `release/p3_yellow_allowlist.json`，不复用、不改写 `release/p2_allowlist.json`。

```json
{
  "schema": "cleantool.p3.yellow_allowlist.v1",
  "version": "p3-yellow-1",
  "rules_version": "p1.1-catalog-1",
  "rules_hash": "sha256:...",
  "allowlist_hash": "sha256:...",
  "policy_id": "p3-yellow-cache",
  "entries": [
    {
      "rule_id": "YELLOW-CHROME-AI-1",
      "action_class": "yellow_app_cache",
      "rule_fingerprint": "sha256:...",
      "requires_closed": ["chrome.exe"],
      "note": "Chrome 可能重新下载模型"
    }
  ]
}
```

规则与加载：

- 只接受 `schema=cleantool.p3.yellow_allowlist.v1`。
- `version`、`policy_id` 非空；`rules_version`、`rules_hash` 必须与当前规则包完全一致。
- 每条 `rule_id` 必须存在于当前规则包且 `tier=yellow`；`rule_fingerprint` 必须与当前规则一致。
- `requires_closed` 必须固定为：Chrome 三条 `["chrome.exe"]`，VS Code 一条 `["Code.exe"]`。
- 文件缺失、JSON 损坏、schema 不认识、版本/哈希漂移、条目缺失或指纹变化：**整体禁用黄色清理**，保留只读地图；不得回退到“20 条黄色规则都能清理”。
- 加载失败必须在 UI/CLI 明确显示 `YELLOW_POLICY_DISABLED` 及原因，不能静默降级。
- allowlist 文件与 P3.2.0 只读地图分离：地图可以显示 20 条；执行只认这 4 条。

## 4. 应用关闭检测（关键安全门）

### 4.1 目标进程

- Chrome：`chrome.exe`，不区分窗口；只要有一个进程就视为运行。
- VS Code：`Code.exe`；不把扩展宿主或 `Code - Insiders.exe` 当作已关闭。
- 只做精确的可执行文件名比较（大小写不敏感），不做路径猜谜。

### 4.2 检测方法

- 使用 Windows Toolhelp API：`CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)` + `Process32FirstW` / `Process32NextW`，读取 `PROCESSENTRY32W.szExeFile`。
- 只读进程名；不调用 `OpenProcess`、不读取内存、不结束进程、不提升权限。
- 快照句柄必须 `CloseHandle`；调用失败、句柄无效、枚举中途失败都归为 `unknown`。
- 不使用 `tasklist`、PowerShell、WMI、`subprocess`。

### 4.3 三态与拒绝

`app_closed_check` 只有三态：

| 状态 | 含义 | 行为 |
|---|---|---|
| `closed` | 已枚举成功，且目标进程一个都不在 | 允许继续 |
| `running` | 枚举成功，发现至少一个目标进程 | 拒绝，列出进程名 |
| `unknown` | 快照失败、权限不足、枚举异常、结果不可信 | 拒绝，说明无法确认 |

- **running 和 unknown 都拒绝，不存在“用户勾选后强制继续”。**
- 计划阶段就拒绝：返回 `APP_RUNNING` 或 `APP_STATE_UNKNOWN`，不产生可执行计划。
- 执行阶段在移动任何文件前再次检测；不是 `closed` 就整批拒绝，0 移动。
- 执行过程中每个 entry 移动前再检查一次；若中途变为 `running/unknown`，停止后续条目。已经移入隔离区的条目保持 `quarantined`，结果标记 `partial`，不回滚、不自动删除。这个“部分完成”必须逐条展示。
- 检测通过不等于永真：应用可能在检查后启动。此时移动可能失败，条目进入 `failed`/`needs_review`，不重试；这是可接受的安全失败，不是保证。
- UI 文案固定：“检测到应用正在运行 / 无法确认应用是否关闭，已拒绝。请关闭应用后重新扫描，不提供强制继续。”

## 5. 隔离区与 manifest v1.2

### 5.1 独立黄色隔离根

- 默认根：`%LOCALAPPDATA%\CleanTool\quarantine-yellow`。
- 与绿色 `%LOCALAPPDATA%\CleanTool\quarantine` 分开；绿色批次继续写 v1.1，黄色批次只写 v1.2。
- 独立根的原因：1.0.0 默认只扫描绿色根，不会看到黄色批次；即使有人把 1.0.0 的 `--root` 指向黄色根，旧版也会因未知 schema 拒绝整批。
- 黄色根仍必须满足：同卷、非重解析点、普通目录、当前 `classify` 为 unknown；不满足则禁用黄色清理。
- 黄色根不得位于绿色隔离根内部，也不得让绿色根位于黄色根内部。

### 5.2 manifest v1.2

新增 schema id：`cleantool.quarantine.v1.2`。只用于黄色批次。

顶层新增：

- `policy_id`：固定 `p3-yellow-cache`
- `policy_version`：黄色 allowlist 版本
- `allowlist_version`、`allowlist_hash`
- `rules_version`、`rules_hash`、`tool_version`
- `tier`：固定 `yellow`

entry 在 v1.1 字段上增加：

- `tier`：固定 `yellow`
- `policy_id`：固定 `p3-yellow-cache`
- `action_class`：`yellow_app_cache`
- `app_closed_check`：`{ "state": "closed", "checked_at": "...", "process_names": ["chrome.exe"], "method": "toolhelp32" }`

约束：

- 一个批次只能包含同一 `policy_id`、同一 `tier`；不得混入绿色条目。
- `deleted_anything=false`，直到显式释放成功。
- 继续使用 intent-first：先写 `pending` manifest，再 `MoveFileExW(..., 0)`，校验源消失/目标普通文件/size+mtime，最后写 `quarantined`。
- 不覆盖、不跟随 reparse、不跨卷；失败方向是保留原文件并标记 `failed` / `needs_review`。
- 绿色 `QuarantineService` 遇到 v1.2 必须拒绝整个批次；黄色服务遇到 v1.1 必须拒绝，除非明确是只读展示。
- 不把 v1.2 自动改写回 v1.1。

## 6. 1.0.0 与 v1.2 的兼容（必答题）

结论：**1.0.0 不能处理 v1.2 批次，也不会误处理。**

默认路径：

- 1.0.0 只扫描绿色根 `quarantine`；黄色批次在 `quarantine-yellow`，默认完全不可见。
- 因此 1.0.0 的绿色四数字不包含黄色隔离区；这是有意的隔离，不是漏算。P3.2.1 自己的界面单独显示黄色数字。

如果用户把 1.0.0 的 `--root` 指向黄色根：

- 1.0.0 的 `_validate_manifest` 只认识 `v1` / `v1.1`；遇到 `v1.2` 会报 manifest 错误，整批条目不会进入列表。
- 结果是：不能恢复、不能释放、不能改写；只能看到“批次无法读取”。这比“只读一半”安全。
- 必须在 1.0.0 的发布说明/支持页写清楚：使用过 P3.2.1 后不要降级到 1.0.0；降级后黄色隔离区不可见，需回到 1.2.0+ 才能恢复/释放。

实现验收必须用**真实的 1.0.0 包**做一次降级测试：

1. 在测试根创建 v1.2 黄色批次（合成文件，不是真实缓存）。
2. 用 1.0.0 包内 `python.exe` 执行 `quarantine-list --root <测试根>` 与 `quarantine-reconcile --root <测试根>`。
3. 断言：没有 entry 被列出、没有 purge/restore、没有文件被移动/删除、manifest 字节不变。
4. 记录 1.0.0 的实际错误文案；如果文案不够清楚，只在 1.2.0+ 的 UI 增加提示，不修改已发布 1.0.0。

## 7. 从扫描到隔离

### 7.1 扫描

- 新模式：`p321_cleanup`，只扫描 4 条黄色 allowlist 根。
- 索引和报告必须写 `mode=p321_cleanup`；P2 的 `candidate`/`p2_cleanup` 索引不得直接传给 P3.2.1。
- 候选只能是 `tier=yellow`、`rule_id` 在 P3.2.1 独立 allowlist、且规则指纹与 allowlist 一致的普通文件；P0 的 `rule.deletable`/`p0_actionable` 必须保持 `false`，授权只来自独立 allowlist，不得修改 P0 规则标志。
- 默认不勾选；不自动全选；不把目录当作可移动项。
- 记录 `record_id`、`rule_id`、`path`、`size`、`mtime_ns`；计划只收 `record_id`。

### 7.2 计划

- 计划 TTL 600 秒；单次最多 2000 项；每批 100 项。
- 计划时逐条重新读取索引记录，重新 `lstat`、`classify`、检查 allowlist 指纹；不信任计划里的旧路径。
- 计划阶段执行应用关闭检测；不是 `closed` 就整单拒绝。
- 默认 dry-run；只有显式 `--apply` 才移动。
- 任一条失效（文件变化、规则变化、allowlist 变化、路径越界）整单拒绝，0 移动；item_errors 最多 200 条。

### 7.3 执行

- 执行前再次检查应用状态；不是 `closed` 整批拒绝。
- 逐条移动到黄色隔离区；每条写入独立 entry；失败条目保留原文件。
- 成功条目 `quarantined`；部分成功时结果 `partial`，逐条列出；不自动重试、不回滚已成功条目。
- 执行结果 `deleted_anything=false`；隔离不释放空间。

### 7.4 撤销本次隔离

- 只恢复“本次 run 中成功隔离且仍为 `quarantined`”的 entry_id。
- 不包含 `purged`、`restored`、`failed`、`needs_review`。
- 不是“最近批次”，不是“全部黄色隔离区”；单次最多 2000 项，100/批。
- 恢复不覆盖原路径。绿色条目原路径存在时使用 `.restored-YYYYMMDD-HHMMSS` 后缀；黄色条目原路径存在时**拒绝恢复**（`RESTORE_TARGET_EXISTS`），避免在应用缓存目录留下 `.restored-*` 垃圾文件。

## 8. 恢复与永久释放

### 8.1 恢复

- 复用现有恢复语义：先校验条目、普通文件、非 reparse、size/mtime/sha256；再移动；移动后校验目标 sha256。
- 恢复不按当前规则重新分类；恢复是回到原路径，不是重新授权清理。
- 黄色条目原路径被应用重新生成时拒绝恢复，不覆盖、不留下 `.restored-*`；绿色条目仍改名恢复，不覆盖。

### 8.2 黄色条目能否走现有释放流程

**能，但必须是策略感知的同一套释放流程。**

- 继续由 `cleantool/purge.py` 执行唯一永久删除原语；不新增第二个 `os.remove` 调用点。
- `PurgeService` 接受 `policy_id=p3-yellow-cache` / `tier=yellow`，只从黄色根读取 v1.2 manifest；绿色条目仍走原路径。
- 72 小时规则不变：`purge_after_utc = moved_at + retention_days`；未满 72 小时拒绝；`moved_at` 为空/非法时“保障期未知，可恢复，不可释放”，不迁移 `needs_review`。
- 释放前必须逐条校验：entry 状态 `quarantined`、目标在黄色根内、普通文件、非 reparse、size/mtime/sha256 一致。绿色条目仍要求原路径未重现；黄色条目允许原路径被应用重新生成，因为释放只删除隔离副本，不会触碰新缓存。
- 必须显式 `--apply` 且输入固定确认词“释放”；默认 dry-run 输出“将永久删除 N 个文件 X 字节，不可恢复”。
- 释放成功后 `deleted_anything=true`、`bytes_released` 只计成功条目；不会自动发生。
- 如果未来决定“不释放黄色条目”，则 UI 必须固定写“只能恢复，不能永久释放”，且不提供按钮；本规格当前选择“可释放”，因为黄色条目仍是可再生成的缓存。

### 8.3 数字归属

- P2 的四个数字继续只统计绿色隔离区；黄色不混入。
- P3.2.1 单独显示：
  - 谨慎区可清理候选
  - 谨慎区已隔离未释放
  - 谨慎区实际占用
  - 谨慎区已真正释放
- 允许在“隔离区总览”另加一个明确标注的“绿色+黄色实际占用”，但不得替换或重定义四个绿色数字。

## 9. CLI 与 GUI

### 9.1 CLI

建议命令（默认 dry-run，全部只收显式 ID/记录）：

- `p321-scan`：只读扫描 4 条黄色 allowlist，输出 `cleantool.p3.yellow_cleanup_scan.v1`。
- `p321-candidates --scan-id ...`：列出候选，默认不勾选。
- `p321-plan --scan-id ... --record-id ...`：生成内存计划，TTL 600 秒。
- `p321-clean --plan-id ... --apply`：执行隔离；无 `--path`。
- `p321-restore --entry ... --apply`：恢复。
- `p321-release --entry ... --confirm 释放 --apply`：满 72 小时后释放。
- `p321-status`：只读显示策略、应用检测、隔离区数字；不触发操作。

### 9.2 GUI

- 保留 P3.2.0“谨慎区（只读）”页不动；新增独立“谨慎区清理（P3.2.1）”页。
- 顶部固定：
  - “只处理 4 条黄色应用缓存规则；默认不勾选。”
  - “应用运行中或无法确认时会拒绝，不能强制继续。”
  - “隔离不等于释放空间；72 小时后可手动释放，不会自动删除。”
- 页面元素：扫描、候选表、逐项勾选、生成计划、确认执行、撤销本次隔离；没有路径输入、全选、强制继续。
- 计划预览必须显示每条规则、应用、大小、关闭检测状态和副作用说明。
- 恢复/释放在独立“谨慎区隔离”区块；释放必须输入“释放”；未满 72 小时按钮禁用并显示原因。
- 任何按钮执行前都必须重新检查策略、allowlist、应用状态和条目状态。

## 10. 代码落点

- `cleantool/yellowmap.py`：只读地图，不加入执行。
- 新增 `cleantool/yellow_cleanup.py`：黄色 allowlist、应用检测、计划、执行、恢复、释放的策略层。
- `cleantool/quarantine.py`：抽出策略参数，支持 v1.2 黄色批次；不得复制 `MoveFileExW`。
- `cleantool/purge.py`：保持唯一删除原语，增加 policy/tier 硬断言；删除调用点仍只有一处。
- `cleantool/service.py`：新增 `p321_*` 方法，复用单槽 busy；P2/P3.1 忙时拒绝。
- `cleantool/cli.py`、`cleantool/gui.py`：按第 9 节接线。
- 不修改 `release/p2_allowlist.json`、P0 规则、P3.1 固定 DISM。

## 11. 测试矩阵

1. allowlist 4 条全部加载；第 5 条黄色规则拒绝进入执行。
2. allowlist 缺失/坏 JSON/schema 不认识/版本漂移/指纹变化 -> 整体禁用，只读地图仍可用。
3. Chrome 三条的 `requires_closed` 必须是 `chrome.exe`；VS Code 必须是 `Code.exe`。
4. 进程快照发现 `chrome.exe` -> 计划拒绝 `APP_RUNNING`，0 移动。
5. 进程快照发现 `Code.exe` -> 拒绝。
6. 快照 API 失败/权限不足 -> `APP_STATE_UNKNOWN`，0 移动。
7. 计划阶段 closed、执行前 running -> 整批拒绝，0 移动。
8. 执行中途 running -> 停止后续，已成功条目保持 quarantined，结果 partial，不删除。
9. v1.2 manifest 写入/读取往返；字段、entry 状态、hash 正确。
10. 绿色服务读取 v1.2 -> 拒绝整批，不列出 entry、不改写。
11. 黄色服务读取 v1.1 -> 拒绝（只读展示除外），不误改绿色批次。
12. 真实 1.0.0 包读取 v1.2 测试根 -> 无 entry、无恢复/释放、manifest 字节不变。
13. 黄色根与绿色根互不嵌套；根为 reparse/非 unknown/跨卷 -> 禁用。
14. 黄色批次不能混入绿色 entry；不同 policy 不能同批。
15. 计划只收 record_id；路径/通配/目录输入被拒绝。
16. 索引文件在计划后变化 -> 整单拒绝，0 移动。
17. 移动失败 -> 原文件仍在、entry failed、无删除。
18. 恢复不覆盖；hash 不一致 -> 拒绝恢复。
19. 未满 72 小时 -> `RETENTION_NOT_DUE`；moved_at 空 -> 未知，不可释放。
20. 满 72 小时 + 确认“释放” -> 只有成功条目 `purged`，`deleted_anything=true`。
21. 释放失败 -> 条目保留 `quarantined`，不删目录。
22. 绿色四数字不被黄色改变；黄色四个数字单独统计。
23. `purge.py` 仍是全包唯一删除原语；AST/文本守卫与反向测试通过。
24. P0/P2/P3.1 回归测试全通过；未知仍保护、红区仍不可碰。

## 12. 验收与发布

P3.2.1 不单独发版，先作为下一版源码能力。**2026-11-29 源码验收通过**：293 tests OK (skipped=1)，合成闭环通过，真实 CLI 合成 E2E（扫描→候选→隔离→列出→恢复）通过，GUI 13 页签与 CLI 可用。进入发布包前仍必须满足：

- 全量测试通过，新增 P3.2.1 测试全部通过；
- 合成环境（fake LOCALAPPDATA + 合成 Chrome/VS Code 缓存目录）完成扫描→计划→隔离→恢复→72h→释放闭环；
- 真实机器只做“预览/计划拒绝/应用运行中拒绝”验证，不在首轮移动真实 Chrome/VS Code 缓存；
- 1.0.0 降级测试通过；
- 发布说明写清楚：黄色缓存可能重新生成、72 小时保障、不会自动删除、黄色数字与绿色四数字分开、换机/重装不能回档；
- 未完成前 UI 不得出现可执行按钮。

## 13. 已拍板问题（对应审阅）

1. **应用关闭检测不确定怎么办？** 一律拒绝，显示 `APP_RUNNING` 或 `APP_STATE_UNKNOWN`，不提供强制继续；执行前和中途都重新检测。
2. **1.0.0 遇到 v1.2 怎么办？** 默认看不到独立黄色根；即使指向黄色根，旧版因未知 schema 拒绝整批，不列出、不恢复、不释放、不改写。降级后黄色隔离区不可见，必须回到 1.2.0+；发布说明明确警告。
3. **黄色条目能否走现有释放流程？** 能；同一 `purge.py`、同一 72 小时、同一“释放”确认，但使用黄色根与 v1.2 策略；不进绿色四数字，单独统计。

## 14. 待确认

- 是否接受独立黄色隔离根（推荐，降级最安全）。
- 是否接受“4 条首批”而不是把 VS Code logs/Crashpad 也纳入。
- 是否接受“执行中途应用启动导致 partial、不回滚”的语义。
- 是否接受黄色条目可永久释放（本规格选择“可”，但必须 72h + 显式确认）。
