# P2 实现说明：放心区清理产品化、3 天回档与小范围公测

状态：P2.1–P2.3 已实现并完成本机验证；P2.4 便携包、日志/诊断、支持文档已具备。**P2.5 外部公测已取消；0.9.7-p2.4 测试包 gate 1/3，已归档，仅作历史。** 当前发布版本为 1.0.0（P0–P3.1 冻结）；P2 发行 allowlist 仍为 82 条。
原则不变：未知 ≠ 可删，未知 = 保护；红灯硬保护；P0 四区分类不被 P2 改写。

## 1. 阶段结论

P2 在 P1.4/P1.5 的隔离与显式释放管线上增加了一个“产品层”，而不是新的删除实现：

- 发行可清理集固定为 82/89 条绿规则，A 类 10 条、B 类 72 条；缺文件、规则/allowlist 漂移、环境不满足时清理整体禁用。
- P2 只扫描这 82 条规则的根，发布 mode=p2_cleanup 的索引；计划和执行只接受这种索引与 record_id。
- 计划只存在内存中，TTL 600 秒，单次最多 2000 项，100 项一批；执行时按 record_id 重新解析并逐条复检。
- 隔离仍由 QuarantineService 的同盘 MoveFileExW(flags=0) 完成；永久释放仍只由 PurgeService 的 os.remove 完成。
- 3 天 = 72 小时回档保障窗口。没有计划任务、Timer 或后台 purge；到期不会自动删除，仍需用户显式释放。
- GUI 新增“清理”和“隔离与回档”操作页，但没有路径输入、强制删除、高级模式或管理员提权。

## 2. 交付清单

| 文件 | 作用 |
|---|---|
| cleantool/p2.py | allowlist 加载/校验、环境门禁、P2 计划、分批应用、撤销、恢复、到期释放 |
| release/p2_allowlist.json | 82 条发行可清理集，A10/B72，带规则指纹 |
| cleantool/index.py | 新增 record(record_id)，按主键取单条 FileRecord |
| cleantool/indexer.py | scan_candidates 新增 mode 参数，允许 candidate 与 p2_cleanup |
| cleantool/service.py | P2CleanupService 接入、P2 扫描、cleanup 单槽、busy 拒绝、P2 事件 |
| cleantool/cli.py | p2-scan / p2-candidates / p2-plan / p2-clean / p2-restore / p2-due / p2-release |
| cleantool/gui.py | 清理页、隔离与回档页、后台操作队列、无路径输入 |
| schemas/p2.allowlist.v1.schema.json | 发行可清理集 schema |
| schemas/p2.plan.v1.schema.json | 计划 schema |
| schemas/p2.run.v1.schema.json | 隔离/撤销/恢复/释放 run schema |
| schemas/p2.due.v1.schema.json | 到期可释放清单 schema |
| tests/test_p2_policy.py | allowlist/环境 fail-closed 测试 |
| tests/test_p2_service.py | 计划、应用、撤销、恢复、释放、分批、取消测试 |
| tests/test_p2_safety.py | 真实 allowlist、AST 守卫、删除原语、并发槽测试 |

没有新增删除原语，没有新增 MoveFileEx 调用点，没有 HTTP/Web 服务。

## 3. 发行可清理集

文件：release/p2_allowlist.json

- schema：cleantool.p2.allowlist.v1
- version：p2-release-1
- rules_version：p1.1-catalog-1
- rules_hash：sha256:2f00c93a1acabb8771d56599a87cdaa2f4dacec8ba430f22160631de46dab3d1
- entries：82 条
- A 类 10 条：GREEN-USER-TEMP、GREEN-THUMBCACHE、GREEN-ICONCACHE、GREEN-NVIDIA-DXCACHE、GREEN-NVIDIA-GLCACHE、GREEN-NVIDIA-COMPUTE、GREEN-D3DSCACHE、GREEN-AMD-DXCACHE、GREEN-AMD-GLCACHE、GREEN-INTEL-SHADER
- B 类 72 条：其余浏览器、Electron、用户级崩溃转储缓存
- allowlist_hash：sha256:69b7b1f57ec8b46bd57983f44c1e3581dfc3d26982f06e679424d634ae0ebab7
- 每条 entry：rule_id、action_class（A/B）、rule_fingerprint、note

排除的 7 条系统级绿规则：

1. GREEN-WINDOWS-TEMP
2. GREEN-WINDOWS-SYSTEMTEMP
3. GREEN-MINIDUMP
4. GREEN-MEMORY-DMP
5. GREEN-WER-PROGRAMDATA-ARCHIVE
6. GREEN-WER-PROGRAMDATA-QUEUE
7. GREEN-LIVEKERNEL

排除原因：系统级临时/转储/队列需要管理员、可能被系统占用，或属于全机诊断数据；P2 公测只处理当前用户可安全回档的缓存。

规则指纹：sha256(canonical JSON{id,tier,pattern,match,excludes 排序,deletable,p0_actionable})，前缀 sha256:。指纹变化即禁用清理，不自动更新 allowlist。

fail-closed 条件（任一命中即整体 disabled，只读扫描/列表保留）：

- 文件缺失、超过 4 MiB、JSON 损坏、schema 不识别、version 为空
- rules_version 或 rules_hash 与当前规则包不一致
- entries 为空或不是数组
- 规则不存在、不是 green、不可操作、命中 7 条排除、指纹不一致
- action_class 与固定 A 类清单不一致
- 环境检查不满足

错误码：ALLOWLIST_MISSING、ALLOWLIST_TOO_LARGE、ALLOWLIST_INVALID_JSON、ALLOWLIST_SCHEMA_UNKNOWN、ALLOWLIST_VERSION_MISSING、RULES_CHANGED、ALLOWLIST_ENTRIES_INVALID、ALLOWLIST_RULE_MISMATCH、ALLOWLIST_EMPTY、ENVIRONMENT_UNSUPPORTED。

## 4. 环境门禁

inspect_environment() 在真实运行中检查：

- Windows 10 22H2 build ≥19045，或 Windows 11 22H2 build ≥22621；本机 build 26200
- x64
- 非提升令牌（IsUserAnAdmin；异常按提升处理，fail-closed）
- C: 是固定 NTFS 卷（GetVolumeInformationW）
- LOCALAPPDATA 位于本机 C:
- 非域/Azure AD 用户（USERDOMAIN 不是本机计算机名/WORKGROUP，且不含 AZUREAD）
- 单活动会话（WTSEnumerateSessionsW，State=0 计 active）
- 虚拟机：检测到 BIOS 制造商/产品名中的 vmware/virtualbox/hyper-v/qemu/xen/parallels 标记即 issue，整体禁用清理（P2_SPEC 2.2 将虚拟机/沙盒列为不支持）；只识别明确标记，未标注的虚拟化环境无法可靠识别

返回 {ok, issues, warnings, details}。测试通过 overrides 注入固定环境，不依赖测试机状态。

## 5. P2 扫描

- CLI：python main.py p2-scan
- service：ScanService.p2_scan(options)
- 扫描根：只来自 policy.green_rules（allowlist 内 82 条）
- 索引/报告 mode：p2_cleanup
- P1 的 candidate 与 occupancy 索引不会被 P2 计划接受；attach 时校验 meta.mode、status、scan_id、rules_hash，错误码 NOT_P2_SCOPE / SCAN_NOT_COMPLETE / RULES_CHANGED / NO_P2_SCAN。
- 扫描仍只读；不修改、不移动用户文件；deleted_anything=false。
- 索引仍只写工具自己的 SQLite；P2 扫描不写 candidate 启动缓存。

真实验证（2026-11-24）：

- scan_id：20261124-024952-e73a8c42
- status=complete，mode=p2_cleanup
- files=8695，bytes=1,049,782,866
- denied=0，deleted_anything=false

## 6. 计划

API：P2CleanupService.plan(scan_id, record_ids, apps_closed=False)

守卫顺序：

1. policy 已启用且 rules_hash 未变化
2. 当前 P2 扫描存在，scan_id 匹配
3. 索引 meta.mode=p2_cleanup、scan_id 一致
4. record_ids 去重；空选择拒绝 EMPTY_SELECTION；超过 2000 拒绝 TOO_MANY_ITEMS
5. 逐条按 record_id 从索引取记录并 _check_record；通过后按 normcase(path) 查重，两个 record_id 指向同一路径即 DUPLICATE_PATH
6. 任一条失败（含重复路径）：整份 INVALID_SELECTION，返回 item_errors（最多 200 条），不移动任何文件；重复路径用例只用于防御异常索引，正常索引的 path_key 唯一

_check_record 校验：

- record.scan_id 一致、status=candidate、tier=green、非目录、非 reparse
- 规则存在且在 allowlist、规则可操作、指纹一致
- B 类必须 apps_closed=True，否则 APPS_CLOSED_REQUIRED
- 路径合法、位于 rule 的扫描根下、classify 仍为同一 green 规则
- 不在隔离区、不在索引目录
- lstat 是普通文件、非 symlink、非 reparse
- 当前 size/mtime_ns 与索引一致，否则 STALE

计划字段：schema、status、code、message、plan_id、created_at、expires_at（+600 秒）、scan_id、scan_mode、index_path、rules_version、rules_hash、allowlist_version、allowlist_hash、apps、items、summary、deleted_anything=false。

summary：count、bytes、a_count、b_count、batches、batch_size=100。item 只带 record_id、path、size、mtime_ns、rule_id、action_class、app、status。

CLI 的 p2-plan 是只读预览；独立进程不保留计划，执行要用 p2-clean（同进程 plan+apply）或 GUI。

## 7. 执行

API：P2CleanupService.apply(plan_id, apply=False, cancel_event=None)

- 默认 dry-run，返回 status=planned，逐条 batch_index，不移动。
- apply=True 才占用 ScanCoordinator 的 cleanup 槽；扫描中或另一清理中返回 SCAN_IN_PROGRESS / CLEANUP_IN_PROGRESS。
- 计划必须存在、未过期（PLAN_EXPIRED）、scan_id/index_path/mode 未变、rules_hash 与 allowlist_hash 未变。
- 按 record_id 重新打开索引取记录，不信任 plan.path；重新 _check_record(apps_closed=True)。
- 无效条目逐条 rejected；有效条目每 100 条调用 BatchService.quarantine_paths(paths, apply=True)。
- 批次结果映射回 record_id；needs_review、batch error/busy 或 policy 失效时停止后续批次，剩余标 skipped STOPPED。
- cancel_event 只在批次边界生效；已执行的批次不回滚。
- 无成功条目返回 rejected NO_ITEM_QUARANTINED；部分成功 partial；全部成功 completed。
- deleted_anything=false，bytes_released=0。

状态码：SCAN_CHANGED、NOT_CANDIDATE、NOT_GREEN_FILE、REPARSE、RULE_MISSING、NOT_IN_ALLOWLIST、RULE_NOT_ACTIONABLE、FINGERPRINT_CHANGED、APPS_CLOSED_REQUIRED、PATH_INVALID、OUTSIDE_RULE_ROOT、RECLASSIFIED、QUARANTINE_INTERNAL、INDEX_INTERNAL、STAT_FAILED、NOT_REGULAR_FILE、STALE。

## 8. 撤销、恢复与永久释放

撤销本次隔离：P2CleanupService.undo_run(run_id)

- 只取本次 run 中 status=quarantined 的 entry_id，去重。
- 不含 purged、restored、failed、needs_review；不是“最近批次”，也不是整个隔离区。
- 默认 dry-run；apply 调 BatchService.restore_entries，每批最多 100。
- 当前 CLI 没有 p2-undo；撤销按钮只在 GUI 本次进程内可用。

恢复：p2-restore（CLI）或“恢复所选（回档）”（GUI）

- 只接受显式 entry_id。
- 底层仍校验普通文件、非 reparse、size/mtime/sha256；恢复不覆盖同名文件。
- deleted_anything=false。

到期释放：

- p2-due 只读列出 can_purge 且已满 72 小时的条目，不删除。
- p2-release 必须 --confirm 释放，且每条 can_purge；任一条不满足整单 NOT_DUE。
- 逐条走 PurgeService：批次内、status=quarantined、普通文件、非 reparse、原路径未重现、size/mtime/sha256。
- 只有 purge 成功才 deleted_anything=true，bytes_released 只统计真正删除的条目。
- 3 天不是删除依据；没有自动释放。
- moved_at 空/非法：保持 quarantined，显示“保障期未知”，可恢复、不可释放，不迁 needs_review。

## 9. GUI 与 CLI

GUI 页签（9 个）：风险摘要、清理、文件列表、Top 50、全盘占用、隔离与回档、规则库、路径检查、边界说明。

清理页：

- 显示 policy 状态/版本/条目数；P2 只读扫描按钮
- 候选 Treeview 多选（record_id）；A 类可一键选本页；清空选择；上下页
- B 类“相关应用已关闭”复选框
- 生成计划 → 展示 summary 与 item_errors → 勾选确认 → 执行隔离
- 撤销本次隔离

隔离与回档页：

- 四个数字：可清理候选 / 已隔离未释放 / 隔离区实际占用 / 已真正释放
- 恢复所选（回档）、撤销本次隔离、永久释放（输入“释放”）
- 没有删除任意路径的入口

CLI：

- p2-scan：只读 P2 范围扫描
- p2-candidates：分页候选
- p2-plan：计划预览（不执行）
- p2-clean：同进程计划+应用；默认 dry-run
- p2-restore：恢复显式 entry_id
- p2-due：到期清单
- p2-release：显式释放，必须 --confirm 释放
- 版本：cleantool 0.9.0-p2

## 10. Schema

- p2.allowlist.v1：82 条 entry，fingerprint ^sha256:[0-9a-f]{64}$
- p2.plan.v1：status planned/rejected，scan_mode const p2_cleanup，items ≤2000，deleted_anything const false
- p2.run.v1：kind quarantine/undo/restore/purge；status planned/completed/partial/rejected/failed/needs_review/busy/error；非 purge 的 deleted_anything 必须 false
- p2.due.v1：deleted_anything const false

真实输出已用 jsonschema 校验：allowlist、真实 P2 扫描上的 plan、apply dry-run、due。

## 11. 安全不变量

- P0 四区不改：RED > YELLOW > GREEN > UNKNOWN；未知永远 deletable=false、auto_select=false。
- P2 不新增风险层；红/黄/未知不会进入 P2 候选，也没有清理入口。
- 永久删除只经 cleantool/purge.py；p2.py 无 os.remove/os.unlink/shutil.rmtree/rmdir/send2trash。
- MoveFileExW 仅 cleantool/quarantine.py 调用；测试按 AST 调用点扫描，GUI 的说明字符串不计。
- 所有移动经 QuarantineService；所有批量经 BatchService；P2 只做策略、计划、分批和结果聚合。
- 扫描与清理互斥：同一 ScanCoordinator 的单槽；清理中扫描返回 busy，清理中热更新返回 CLEANUP_IN_PROGRESS，扫描中清理返回 SCAN_IN_PROGRESS。
- 隔离/恢复 run 固定 deleted_anything=false；只有 purge 可能 true。
- 计划 TTL 600 秒、单次 2000、100/批、默认不勾选、B 类必须确认应用关闭。

## 12. 验证

全量：PYTHONIOENCODING=utf-8 python -m unittest discover -s tests

结果：Ran 168 tests，OK（1 个 symlink 用例在 Windows 无权限环境跳过）。

- P2 policy 8 个
- P2 service 14 个
- P2 safety 7 个
- P2.4 日志/诊断 6 个、演练门槛 3 个
- 其余为 P0/P1.0–P1.5 回归

P2.4 的三机演练证据与当前 3/3 状态见 [P2_4_IMPLEMENTATION.md](P2_4_IMPLEMENTATION.md) 与 [P2_4_DRILL.md](P2_4_DRILL.md)。

selfcheck：OK，red=66 yellow=20 green=89 total=175 operations=6。

python main.py --version：cleantool 0.9.0-p2。

真实只读链路：p2-scan（8695 文件 / 1,049,782,866 B）→ p2-candidates → p2-plan（record 396，A 类，94,011,665 B）→ p2-clean dry-run（planned，未移动）。

GUI 无头 smoke：9 页签、policy enabled 82、执行/撤销按钮初始 disabled、footer 正确、可创建/销毁。

## 13. 已知限制与缺口

- P2 计划只在内存中；进程退出即失效，p2-plan 与 p2-clean 不能跨进程衔接。
- CLI 没有 p2-undo；撤销只在 GUI 本次进程内可用。
- 隔离本身不释放空间；3 天内和到期后都占用磁盘。
- 没有计划任务/调度器/自动释放；文案不得写“到期自动释放”。
- 环境门禁在受限账户、服务会话、多会话、非 C: 安装上会直接禁用清理。
- P2 扫描只使用 82 条 allowlist 规则根；其余 7 条系统级绿规则不会进入 P2 索引和候选。allowlist 之外的规则即使被误传 scan_id 也会被拒绝。
- 进程间无文件锁，校验与移动/删除之间仍有外部程序改写/占用的 TOCTOU 窗口。
- GUI 的“撤销本次隔离”依赖当前进程保存的 last run，重启后不可用。
- 空批次目录、.tmp-* 与孤儿文件不会自动清理；批次目录不递归删除。

## 14. 后续

- 公测数据与误报/误删演练优先于扩大 allowlist。
- 若要跨进程撤销，把 run 摘要落盘（仍只恢复 quarantined 条目），并补 schema。
- 本地 HTTP/Web 如要做，只允许只读或调用同一 service，不新增删除路由。
- 只有真实计划任务/调度器落地并通过失败可见性测试后，才允许“到期自动释放”文案。
