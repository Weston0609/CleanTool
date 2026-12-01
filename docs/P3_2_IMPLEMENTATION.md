# P3.2.0 谨慎区只读地图：实现与验证

状态：源码已实现（1.1.0-p3.2）；P3.2.0 已包含在 1.2.0-p3.2.1 候选包（未对外分发）。1.0.0 发布包保持冻结，不包含本阶段，已归档到 `release/archive/1.0.0/` 供回滚。

## 1. 边界

P3.2.0 只回答“谨慎区里有什么、为什么现在不能清理”，不提供清理、隔离、释放或官方维护入口。

- 不进入 P2 的 82 条 allowlist，不影响 P2 计划、隔离、回档或永久释放。
- 不进入风险摘要的四个数字；黄色地图是独立结果。
- 不删除、不移动、不重命名、不结束进程、不调用 subprocess、不请求管理员权限。
- 不修改 P0 四区、P2 allowlist、P3.1 DISM、`purge.py` 删除原语。
- 黄色规则新增或热更新后，未在路线表登记的规则默认 `observe` + `classified=false`，标注“只观察（未分类）”。

## 2. 规则路线

按规则 ID 显式登记，不按 category 猜测：

| 路线 | 规则 | 含义 |
|---|---|---|
| `app_cache` | `YELLOW-CHROME-AI-1/2/3`、`YELLOW-VSCODE-CACHEDDATA` | P3.2.1 的应用缓存候选；当前仍只读 |
| `official_system` | `YELLOW-WU-DOWNLOAD`、`YELLOW-DELIVERY-OPT`、`YELLOW-DELIVERY-OPT-NET`、`YELLOW-WINDOWS-OLD` | 需要 Microsoft 官方入口；当前不执行 |
| `package_manager` | npm/pip/scoop/yarn/pnpm 五条 | 需要包管理器官方命令；当前不执行 |
| `observe` | VS Code logs/Crashpad、CBS/DISM/WU 日志、旧版本 `app-*` 两条 | 排障价值高或无法证明不再使用，长期只观察 |
| `observe`（未分类） | 任何未登记的新黄色规则 | 默认保护，不升级为可执行路线 |

VS Code logs 与 Crashpad 归 `observe`，不归 `app_cache`。应用缓存首批只保留 Chrome 端侧 AI 三条与 VS Code CachedData。

## 3. 扫描算法

`cleantool/yellowmap.py` 的 `scan_yellow()`：

1. 只取规则快照中 `tier=YELLOW` 的规则，逐条展开根；
2. `subtree` / `exact` 直接使用规则路径；`glob` / `glob_subtree` 自行逐级展开，不跟随 reparse point；
3. 每个被访问路径用完整规则集 `classify(verify_reparse=False)` 取权威 tier；只有 `tier=YELLOW` 且 `verdict.rule_id == 当前规则` 才计入该规则行；
4. 合计按规范化路径 `normcase` 跨规则去重，`totals.overlap_deduped=true`；单行大小可能重叠，不能相加当总量；
5. 缺失根 `exists=false`、`coverage=missing`，不伪造 0；
6. 根被红/黄/绿更高优先级规则保护时 `coverage=blocked`，不扫描；
7. 权限拒绝、reparse 跳过、错误、超时、取消、达到文件上限都保留已测得下限，`coverage=partial`；
8. 顶层 `deleted_anything=false`，每个 item 的 `deletable=false`、`auto_select=false`。

### 3.1 2026-11-29 修复

- `glob_subtree` 的最后一个组件是字面目录（例如 `*\cache`）时，原实现把它放进待展开队列而不是结果集，导致根被误报 `missing`；已修正，并新增 `test_glob_expansion_skip_is_counted_once_not_once_per_root`。
- glob 展开阶段的拒绝/重解析统计属于规则，不属于它产生的每个根。原实现把同一统计复制到每个 item，导致三条 `YELLOW-OLD-APP-ROAMING` 各显示 1 次、合计却只有 1 次；现在只计入该规则第一行，并在 blockers 写明“glob 展开阶段统计……计入本行”。
- `max_files` 原实现先计数后检查，设为 1 时一个文件都不处理；已改为先检查再计数。

## 4. 输出

顶层字段：`schema=cleantool.p3.yellow_inventory.v1`、`scan_id`、`status`、`coverage`、`started_at`、`finished_at`、`duration_ms`、`tool_version`、`rules_version`、`rules_hash`、`max_seconds`、`max_files`、`yellow_rules`、`items`、`totals`、`routes`、`errors`、`deleted_anything=false`。

`yellow_rules` 是本次快照中黄色规则的计数，不写死 20。`routes` 固定包含 `app_cache/official_system/package_manager/observe/unclassified` 五个键。

每个 item 含 `rule_id/category/category_label/title/path/exists/is_dir/size_bytes/file_count/dir_count/denied_count/reparse_skipped/error_count/coverage/route/route_label/classified/requires_closed/blockers/observed_at/deletable/auto_select`。

Schema：`schemas/p3.yellow_inventory.v1.schema.json`，`additionalProperties=false`，`deletable`/`auto_select` 为 `const false`，`totals.overlap_deduped` 为 `const true`。

## 5. CLI

```bat
python main.py p32-scan --out build/yellow.json --json
python main.py p32-scan --max-seconds 60 --max-files 50000 --limit 100
python main.py p32-scan --out build/yellow-full.json --include-paths
python main.py p32-list --in build/yellow.json --route app_cache --limit 50 --json
```

- `p32-scan` 默认只在 stdout 输出，不落盘；`--out` 才写报告。
- `--out` 默认调用 `redact_for_export`，把 home 替换为 `%USERPROFILE%`、其他用户路径替换为 `<path>`；`--include-paths` 才保留完整路径。
- `p32-list` 只读 `--in` 报告，不自动读“上次结果”；没有报告就报错，不伪造 0。
- 退出码：0 表示完成（包括 partial/timeout/cancelled）；1 表示参数、读取或内部错误。

CLI 是单次进程，直接调用 `scan_yellow`；GUI 走 `ScanService.p32_scan` 的单槽，忙时返回 `status=busy`，不带 0 数字。

## 6. GUI

第 12 个页签“谨慎区（只读）”，位于“全盘占用”之后、“隔离与回档”之前。

- 只有一个“生成谨慎区只读地图”按钮；没有清理、隔离、释放、删除按钮。
- 顶部固定说明：不移动、不删除、不执行命令、不请求管理员权限；“应用可能正在运行”是静态提示，P3.2.0 不检测进程。
- 表格列：路线、规则、大小、文件、目录、coverage、路径；缺根/被保护条目灰显，拒绝/错误打 tag。
- 摘要显示 `status` 与状态说明（partial 达到上限、timeout、cancelled、error），并显示“生成于 <本地时间>”；不再写死“20 条黄色规则”。
- 页脚先 `pack(side="bottom")`，不会被可伸展列表挤掉。
- 底部说明：合计按规范化路径跨规则去重；单行大小可能重叠，不能相加当总量；partial 是已测得下限。
- 页面不写 P2 缓存、不更新四数字、不触发任何清理动作。

## 7. 验证

- 全量：`Ran 284 tests in 10.311s, OK (skipped=1)`。
- `python main.py selfcheck`：OK，red=66 yellow=20 green=89 total=175 operations=6。
- `python main.py --version`：`cleantool 1.1.0-p3.2`。
- 新增 `tests/test_yellowmap.py` 18 项：路线/未分类、20 条规则、VS Code logs/Crashpad 归 observe、重叠去重与权威归属、缺失根、权限拒绝根按 denied/partial 且不填 0、红色子目录/根、文件上限、timeout、item 不可删、源码无删除/移动/subprocess、schema、独立朴素遍历对账、未知规则扫描、glob 字面末尾、glob 展开统计只计一次、CLI 解析、导出脱敏。
- 新增 `tests/test_yellow_service.py` 4 项：扫描留内存与 route 过滤、无结果 `NO_INVENTORY`、busy 不带 totals/items、异常释放单槽；`p32-list` 无结果提示改为读取 `--in` 报告。
- `tests/test_gui_layout.py`：谨慎区页签唯一按钮且不含清理/删除/隔离/释放/回档；不写死“20 条”；状态说明可见；页脚先于列表 pack 到底部。
- 专项复核：`python -m unittest tests.test_yellowmap tests.test_yellow_service tests.test_gui_layout -v` -> 25 tests OK。
- 真实只读扫描（machine-1，2026-11-29 18:55）：`status=complete`、`coverage=partial`、20 条规则、5.156s、878,603,292 B、1,506 文件、2,091 目录、denied=0、reparse_skipped=1、errors=0、`deleted_anything=false`；`routes={app_cache:4, official_system:4, package_manager:5, observe:7, unclassified:0}`。
- 报告通过 `schemas/p3.yellow_inventory.v1.schema.json` 校验；导出中账户名出现 0 次。

## 8. 已知限制

- 地图只覆盖黄色规则的根，不等于全盘黄色占用；不会替代全盘占用索引。
- 单行大小可能重叠，不能把 items 相加；只有 `totals` 跨规则去重。
- `coverage=partial` 是诚实下限，不是错误；权限拒绝和 reparse 不会被猜成 0。
- 不检测应用是否正在运行；static 文案不构成关闭证明。
- CLI 是单进程扫描，不与其他进程共享锁；GUI 的单槽只在本进程内生效。
- 没有执行、隔离或释放入口；P3.2.1 的黄色隔离需要独立 allowlist、manifest v1.2 与单独评审。

## 9. 未做

- P3.2.1 应用缓存隔离：未实现；规格草案见 [P3_2_1_SPEC.md](P3_2_1_SPEC.md)。
- P3.2.2 包管理器官方命令：未实现。
- P3.2.3 Windows 更新缓存/Windows.old 官方维护：未实现。
- 1.0.0 发布包未重建，仍为 `release/CleanTool-1.0.0-embed-win64.zip`，SHA256 `e9fe52d31239a8d1d40f449e7737cba807dfee6ad9652e7db3b26818e71cb6ff`。

## 10. 复核修正与 P3.2.1 规格

- 页面去掉写死的“20 条黄色规则”，规则计数只由摘要行显示，规则包热更新后不会显示旧数字。
- `p32_status_note(status)` 解释 partial/timeout/cancelled/error；摘要显示状态与“生成于”本地时间，避免把旧结果当新结果。
- `_probe_root` 把权限拒绝计入 `denied` 并返回 partial，不再把读不了的根报成“不存在”，也不填 0 字节；blockers 明确“无法读取”。
- `p32-list` 无内存结果时提示读取 `p32-list --in <报告>`，不暗示 CLI 会填充服务层状态。
- 禁止原语测试增加 `os.rename(`、`os.replace(`、`os.rmdir(`、`ctypes`、`open(`、`RemoveDirectoryW`；仍不改变 yellowmap 只读属性。
- P3.2.1 规格草案：[P3_2_1_SPEC.md](P3_2_1_SPEC.md)。首批只做 4 条应用缓存；独立黄色 allowlist 与 `quarantine-yellow`；Toolhelp32 关闭检测，running/unknown 一律拒绝；v1.2 隔离；72h 后同一 `purge.py` 显式释放；黄色数字与绿色四数字分开；1.0.0 遇 v1.2 拒绝整批、不改写。
