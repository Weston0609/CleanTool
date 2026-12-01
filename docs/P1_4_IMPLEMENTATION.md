# P1.4a/P1.4b 实现与验证：同盘隔离、manifest v1.1 与单条显式永久释放

状态：**P1.4a 与 P1.4b 均已实现**。P1.4a 只移动、不永久删除；P1.4b 增加 manifest v1.1、`aborted` 确认和**单条、显式、默认 dry-run** 的 purge。  
范围：显式单文件隔离、同盘 `MoveFileExW`、intent-first manifest、启动/手动对账、恢复、单条永久释放、CLI、`ScanService` 接口、JSON Schema、测试。  
不在范围：压缩、GUI 隔离/删除入口、计划任务、“到期自动释放”、空批次目录删除。批量隔离/批量 purge 已由 P1.5 以“显式清单、逐条委托”的方式增加；本文仍只描述单条实现。

## 1. 目标与边界

P1.3 只能观察和解释，不能把候选文件从原路径移走。P1.4a 增加一个可逆的中间状态：

- 用户显式指定**一个**绿色文件，默认只输出计划；只有 `--apply` 才移动。
- 移动必须是同卷重命名，不复制后删除，不跨卷。
- 移动前先写“意图”清单（`pending`），移动后校验并改成 `quarantined`。
- 崩溃、清单/磁盘不一致、孤儿文件一律暴露为 `needs_review` 或 `aborted`，**不自动删除、不自动修复**。
- 恢复不覆盖同名文件；原路径被占用时使用带时间戳的新名字。

P1.4b 增加唯一不可逆操作，但把它限制到最小：

- 只接受隔离清单里的 `entry_id`，不接受路径；孤儿、`.tmp-*`、任意用户路径无法到达删除入口。
- 默认 dry-run；`--apply` 才真正删除，且一次只处理一个 entry。
- 保留期未到拒绝；到期也不自动删除，仍需显式执行。
- 删除前重新证明目标位于隔离区批次内、状态为 `quarantined`、普通文件且非 reparse，并校验 size/mtime/sha256。
- 删除原语只允许出现在 `cleantool/purge.py`。

隔离本身不是删除：文件仍在磁盘上，隔离区本身不释放空间。只有成功 purge 后，“已真正释放”才增加。

## 2. 数据模型与 manifest v1.1

`cleantool/models.py`：

- `QUARANTINE_SCHEMA = "cleantool.quarantine.v1"`（legacy）
- `QUARANTINE_SCHEMA_V11 = "cleantool.quarantine.v1.1"`
- `QUARANTINE_SCHEMAS = (v1, v1.1)`
- `QUARANTINE_STATUSES = ("pending", "quarantined", "aborted", "purged", "restored", "failed", "needs_review")`
- `QUARANTINE_TERMINAL_STATUSES = ("purged", "restored")`
- `QuarantineEntry`：19 个字段
  `entry_id / batch_id / original_path / quarantine_path / size / mtime_ns / sha256 / tier / rule_id / category_id / status / created_at / updated_at / moved_at / restored_at / restored_path / purged_at / confirmed_at / error`

清单结构：

~~~text
<quarantine_root>/
  <batch_id>/
    manifest.json
    <entry_id>_<safe_name>
~~~

- 默认根：`%LOCALAPPDATA%\CleanTool\quarantine`。
- `batch_id = %Y%m%d-%H%M%S-<8 hex>`；`entry_id` 为 32 位 uuid hex。
- 目标名使用 `entry_id` 前缀，避免同名覆盖；`_safe_name` 只保留安全字符。
- manifest 顶层：`schema / batch_id / created_at / updated_at / quarantine_root / rules_version / rules_hash / tool_version / entries / deleted_anything`。
- `rules_version / rules_hash / tool_version` 来自隔离分类时同一个 `RuleSnapshot`；不先分类再补读。
- 每个 entry 固定 `tier="green"`；`deletable=false` / `auto_select=false` 由 list/service 结果层附加，不写入 manifest entry。
- purge/restore 的 result 顶层与 entry 都带 `rules_version / rules_hash / rules_known`（旧批次为空且 `rules_known=false`）；顶层字段同源于该批次 manifest，不按当前规则回填。CLI 的 JSON 与文本输出都可见。
- 新批次 writer 写 `cleantool.quarantine.v1.1`；reader 接受 v1 与 v1.1。
- v1 仍要求 `deleted_anything=false`；v1.1 要求 boolean，且 `true` 时至少一个 `purged` entry。
- `schemas/quarantine.v1.1.schema.json`：`additionalProperties=false`、status 7 个、entry required 19 字段、`deleted_anything boolean`、`rules_hash ^(sha256:)?[0-9a-f]{64}$`。

manifest 写入方式：同目录临时文件 `manifest.json.tmp-<uuid>`，`flush + os.fsync`，再 `os.replace`。失败可能留下 `.tmp-*` 诊断文件；P1.4b 不删除它。

### 2.1 旧 v1 兼容

- 读取：v1 可正常列出/恢复；`_collect` 给每条附加 `rules_version / rules_hash / rules_known / tool_version`，旧批次 `rules_known=false`。
- 写回：`_write_manifest` 遇到旧 v1 会升为 v1.1，并 `setdefault` 空规则字段/工具版本；**不伪造历史规则**。
- purge 旧 v1 成功：同样升 v1.1，三个审计字段保持空串，结果仍标 `rules_known=false`。
- 影响：旧 v1 批次首次被 reconcile/restore/abort/purge 写回就变 v1.1；这是格式升级，不是审计回填。

## 3. 隔离前的硬校验

`cleantool/quarantine.py` 的 `QuarantineService._validate_source()` 依次检查，任何一项失败都拒绝：

| 检查 | 失败 code | 说明 |
|---|---|---|
| 路径可规范化 | `BAD_PATH` | 复用 `paths.try_normalize`；拒绝异常路径 |
| 不在隔离区内部 | `IN_QUARANTINE` | 隔离区不能被再次隔离 |
| 不是重解析点 | `REPARSE` | 源本身是 junction/symlink 时拒绝 |
| 是普通文件 | `NOT_FILE` | 目录、设备、其他对象拒绝 |
| 分类为绿色 | `NOT_GREEN` | 用完整规则 `classify(..., verify_reparse=True)`；红 > 黄 > 绿 > 未知 |
| 判定可移动 | `NOT_DELETABLE` | `verdict.deletable` 必须为真 |
| 命中规则存在 | `NO_RULE` | 防止规则快照漂移后无主 |
| 规则可操作 | `NOT_ACTIONABLE` | `rule.deletable and rule.p0_actionable` |
| 在授权扫描根下 | `OUTSIDE_SCAN_ROOT` | `is_under(path, scan_root_for(rule))` |

`_validate_source` 现在返回 `(normalized, st, verdict, rule, snapshot)`；classify 与规则查找共用同一个 `snapshot`，避免双快照竞态。

隔离区根另做 `_validate_root()`：

- 源与根必须是同一盘符；
- 根不能是源的子路径（`ROOT_CONTAINS_SOURCE`）；
- 根存在时必须是目录、自身不是 reparse、祖先链不穿越 reparse；
- 根分类必须是 `unknown`（`ROOT_NOT_UNKNOWN`）；落在红/黄/绿规则下会被拒绝；
- `apply` 创建根后再用 `st_dev` 确认同卷（`CROSS_VOLUME`）；
- `plan` 不创建根；只有 `--apply` 才 `os.makedirs`，创建后再校验一次。

跨卷、目录、reparse、红/黄/未知、规则不可操作、路径越界全部在写入前拒绝，不会留下批次目录或文件。

## 4. 状态机

~~~text
pending ──move+verify──> quarantined ──restore──> restored
   │                         │
   │                         └──purge──> purged
   ├── 源在 + 隔离文件不在 ──> aborted ──confirm──> aborted(confirmed_at)
   ├── 双存在/坏 hash/双缺失 ─> needs_review
   └── move 失败 ────────────> failed
~~~

- `purged` 与 `restored` 是终态，对账不迁移。
- `aborted` 不是终态，但只有显式 `confirm_aborted` 会写 `confirmed_at`；确认只写时间，不移动/不删除。
- `needs_review` 不会被自动修复；恢复仍允许，purge 不允许。
- `pending` 允许恢复（用于“移动前崩溃”的保守处理）；purge 只允许 `quarantined`。

## 5. 隔离 apply 流程

`quarantine_file(path, apply=True)` 的顺序：

1. `_validate_source` + `_ensure_root`（含同卷 `st_dev` 校验）。
2. 生成 `batch_id / entry_id / target`；目标已存在则 `TARGET_EXISTS` 拒绝覆盖。
3. 计算源文件 `sha256`；计算前后再次 `lstat`，size/mtime 变化则 `SOURCE_CHANGED`。
4. `os.mkdir(batch_dir)`；写 `pending` manifest（intent-first，v1.1，带 rules/tool 字段）。
5. `MoveFileExW(src, dst, flags=0)`；**不使用** `MOVEFILE_COPY_ALLOWED`，同卷失败不会退化成复制+删除。
6. 校验：源路径消失、目标是普通文件、目标 size/mtime 与 entry 一致、目标 sha256 与 entry 一致。
7. 写 `quarantined` + `moved_at`；任何一步失败都落到 `failed` 或 `needs_review`，并尽量把错误写回清单。
8. 返回结果固定 `deleted_anything=false`；`quarantined_anything` 表示是否真的移动过。

文件已被移动但最终清单写失败时，返回 `needs_review` 且 `quarantined_anything=true`；不会尝试用删除来“回滚”。

## 6. 对账与 `aborted`

`reconcile()` 只读检查并更新状态，不移动、不删除：

| 旧状态 | 磁盘情况 | 新状态 |
|---|---|---|
| pending | 源 + 隔离文件双存在 | `needs_review` |
| pending | 只有隔离文件，size/mtime/sha256 全匹配 | `quarantined`（moved_at 保持空） |
| pending | 只有隔离文件，校验失败 | `needs_review`（带 code/message） |
| pending | 只有源文件 | `aborted`（移动未发生） |
| pending | 双缺失 | `needs_review` |
| aborted | 隔离文件重新出现 / 源消失 | `needs_review` |
| quarantined | 隔离文件缺失 / 原路径重现 | `needs_review` |
| failed | 双存在 / 只有隔离文件 / 双缺失 | `needs_review` |
| failed | 只有源文件 | 保持 `failed` |
| purged / restored | 任意 | 不迁移（终态） |

- `pending → quarantined` 是基于正面证据的状态修正：size/mtime/sha256 三者全匹配，证据强于 pending 记录。
- `moved_at` 保持空，不用对账时间伪造；因此该条 `purge_after_utc=""`、`purge_due=false`，不能 purge，需人工或后续版本处理。
- 批次目录中不属于 manifest 的文件只列入 `orphans`，不删除；坏 manifest 只记 `errors`。
- 孤儿、`.tmp-*`、空批次目录不会被自动删除。

`confirm_aborted(entry_id, apply=False)`：

- 只接受 `status=aborted`；否则 `NOT_ABORTED`。
- 隔离路径必须在批次/隔离区内，否则 `BAD_QUARANTINE_PATH`。
- 隔离文件存在则 `QUARANTINE_FILE_PRESENT`；源文件不存在则 `SOURCE_MISSING`。
- dry-run 返回 `abort_planned`，`--apply` 才写 `confirmed_at` 与 `updated_at`，返回 `aborted_confirmed`。
- 不移动、不删除、不改原文件。

## 7. 恢复

`restore(entry_id, apply=True)`：

- 只允许 `pending / quarantined / failed / needs_review`；`restored / purged / aborted` 不允许恢复。
- 隔离路径必须在该批次目录内、在隔离区根内，且当前是普通文件；否则拒绝。
- **恢复前先 `verify_entry_file`**（普通文件、非 reparse、size/mtime、sha256）；失败直接拒绝，隔离文件保持原位。
- 原路径先规范化；若位于隔离区内则拒绝。
- 原路径不存在：恢复到原名。
- 原路径存在：使用 `<原名>.restored-YYYYMMDD-HHMMSS`；仍冲突则追加 `-2` 到 `-999`。
- 重建父目录；移动前再次检查目标未被占用；`MoveFileExW` 同卷恢复。
- 移动后检查源消失、目标是普通文件，并再次计算目标 sha256；不一致返回 `needs_review` + `RESTORE_VERIFY_FAILED`。
- 成功后写 `restored / restored_at / restored_path`；失败保持原状态并写 `error`。
- **恢复不按当前规则重新分类**，避免规则更新把用户文件困在隔离区。

## 8. 单条 purge

`cleantool/purge.py` 是唯一允许删除原语的模块。公开入口：

~~~python
PurgeService(quarantine: QuarantineService)
purge_entry(entry_id: str, *, apply: bool = False) -> dict
~~~

签名里没有 path 参数。目标只能从校验通过的 manifest entry 读取。

### 8.1 硬断言（删除前两次）

`_assert_purge_target(batch_dir, entry, verify_content)` 必须在任何删除调用之前执行，并在 `os.remove` 紧前再次执行：

1. 批次目录在隔离区内，且是隔离区根的直接子目录；否则 `BAD_BATCH_PATH`。
2. `entry.status == "quarantined"`；否则 `NOT_QUARANTINED`。
3. 隔离路径可规范化，在批次内，且父目录就是批次目录；否则 `BAD_QUARANTINE_PATH`。
4. 隔离文件存在；否则 `QUARANTINE_FILE_MISSING`。
5. 不是 reparse；否则 `REPARSE`。
6. 是普通文件；否则 `NOT_FILE`。
7. 原路径没有重新出现同名对象；否则 `ORIGINAL_REAPPEARED`。
8. `verify_content=True` 时再校验 size/mtime/sha256；失败 `STAT_FAILED / SIZE_MTIME_MISMATCH / HASH_FAILED / HASH_MISMATCH`。

### 8.2 流程

1. `_find_entry(entry_id)`；找不到 `ENTRY_NOT_FOUND`，重复 `DUPLICATE_ENTRY`。
2. 第一次硬断言（不验 hash）。
3. `is_purge_due(entry)`：未到或 `moved_at` 未知 → `RETENTION_NOT_DUE`。保留期不是删除依据，到期仍需显式 `--apply`。
4. 第二次硬断言（验 hash）。
5. 默认 dry-run：返回 `purge_planned`、`bytes_to_release=size`、`deleted_anything=false`，不删除。
6. `--apply`：**第三次**硬断言（紧贴删除），再 `os.remove(target)`。
7. 删除后确认路径消失；仍存在返回 `needs_review` + `PURGE_VERIFY_FAILED`。
8. 写 manifest：`status=purged`、`purged_at`、`deleted_anything=true`；成功返回 `purged`、`bytes_released=size`、`deleted_anything=true`。
9. `os.remove` 失败：保留 `quarantined`，写 `PURGE_DELETE_FAILED`，返回 `failed`。
10. 文件已删除但 manifest 写失败：返回 `needs_review` + `MANIFEST_FINALIZE_FAILED`，仍报 `deleted_anything=true`、`bytes_released=size`；下次对账会标 needs_review，不重复删除。

结果 schema 为 `cleantool.purge.result.v1`，字段：`schema / status / code / message / root / dry_run / batch_id / entry / target_path / bytes_to_release / bytes_released / deleted_anything / rules_version / rules_hash / rules_known`。`status` 枚举：`purge_planned / purged / rejected / failed / needs_review / error`。

### 8.3 保留期

- `retention_days` 默认 3，可注入；`moved_at + retention_days` 派生 `purge_after_utc`。
- 不新增 manifest 字段，不改写 `moved_at`。
- 没有定时器；进程不运行就不会发生任何释放。
- `can_purge = 隔离文件存在 and status=quarantined and purge_due`。

## 9. summary 的四个数字

`summary()` 返回 `cleantool.quarantine.summary.v1`：

- 可清理候选：来自扫描/索引，不在隔离 summary 内；
- 已隔离未释放：`bytes_quarantined`（manifest size 之和，状态是 quarantined）；
- 隔离区实际占用：`bytes_on_disk`（实际存在的隔离文件 `lstat().st_size` 之和，不用 manifest 声称值）；
- 已真正释放：`bytes_released = bytes_by_state["purged"]`。

另有 `bytes_needs_review / bytes_restored / counts / can_restore / can_purge / purge_due / rules_unknown / aborted_unconfirmed / orphan_count / errors`。`deleted_anything=false`。

`bytes_restored` 是历史恢复量，**不是**当前可用空间；只有 `bytes_released` 是已释放。

## 10. 服务、CLI 与 GUI

`ScanService` 新增/扩展：

- 构造参数 `quarantine_root`、`quarantine_retention_days=3`；
- `quarantine_file(path, apply=False)`
- `quarantine_entries(status=None)`
- `quarantine_summary()`
- `restore_quarantine(entry_id, apply=False)`
- `confirm_quarantine_aborted(entry_id, apply=False)`
- `purge_quarantine(entry_id, apply=False)`
- `reconcile_quarantine()`

扫描 busy 时隔离/恢复/purge/确认统一返回 `status=rejected, code=SCAN_IN_PROGRESS`，不并发写。启动时执行一次 `reconcile_quarantine()`，异常只 warning，不阻塞扫描。`classify()` 对隔离区内部路径强制红色（`rule_id=QUARANTINE-INTERNAL`，`deletable=false`）。

`describe()["capabilities"]`：

~~~json
{
  "read_only": false,
  "scan_read_only": true,
  "delete": false,
  "quarantine": true,
  "purge": true,
  "restore": true,
  "occupancy_scan": true
}
~~~

`delete=false` 表示没有“任意路径删除”接口；唯一的永久释放是受 manifest 约束的 purge。

CLI：

~~~bat
python main.py quarantine --path "C:\Users\me\AppData\Local\Temp\a.tmp"
python main.py quarantine --path "..." --apply
python main.py quarantine-list
python main.py quarantine-list --status quarantined --json
python main.py quarantine-restore --entry <entry_id>
python main.py quarantine-restore --entry <entry_id> --apply
python main.py quarantine-reconcile
python main.py quarantine-abort --entry <entry_id>
python main.py quarantine-abort --entry <entry_id> --apply
python main.py quarantine-purge --entry <entry_id>
python main.py quarantine-purge --entry <entry_id> --apply
~~~

- 默认 dry-run；所有写操作都要 `--apply`。
- 成功状态（`planned / quarantined / restore_planned / restored / abort_planned / aborted_confirmed / purge_planned / purged`）退出 0；拒绝、失败、`needs_review` 退出 1。
- `--retention-days` 默认 3，作用于 quarantine/list/restore/reconcile/abort/purge。
- `--json` 输出完整结果；文本模式明确打印 `deleted_anything`。
- 没有批量 purge，没有路径参数的 purge。

GUI 仍不提供隔离/删除按钮；隔离/恢复/abort/purge 只在 CLI。GUI 文案改为“P1.4b · 扫描只读 · 隔离/释放仅 CLI”，边界页说明单条显式 purge、无计划任务、无批量释放。

## 11. 测试与真实 smoke

`tests/test_quarantine.py` 14 个、`tests/test_purge.py` 16 个，另有 scanner 的删除原语白名单/反向测试。

覆盖：

- `_validate_source` 只取一次规则快照；
- dry-run 不创建根、不移动；
- apply 后源消失/目标存在/manifest=v1.1 quarantined、jsonschema；
- 恢复原字节、恢复前 hash 校验、同名不覆盖；
- 红/黄/未知/目录/reparse/跨卷拒绝；隔离区内再隔离拒绝；
- pending 正证据升级、坏 hash 保留 needs_review；
- pending+源在+隔离文件不在 → aborted；confirm_aborted dry-run/apply；
- 孤儿只报告；summary/list；
- purge 未知 entry、非 quarantined、文件缺失、保留期未到、hash/size 不一致、原路径重现、批次外路径全部拒绝，且 mock 证明 `os.remove` 未调用；
- purge dry-run 不删；apply 成功 `purged`/manifest `deleted_anything=true`/summary `bytes_released`；
- `os.remove` 抛错保留 quarantined；manifest 写失败返回 needs_review 且不重复删；
- 旧 v1 读取 `rules_known=false`，purge 后升级 v1.1 且不伪造规则字段；
- CLI dry-run/apply；ScanService busy 拒绝；
- `test_no_deletion_primitives_in_package` 白名单仅 `purge.py: os.remove(`；
- `test_purge_module_is_the_only_deletion_owner` 断言 purge.py 恰好一次删除调用、全包其他模块没有 `os.remove(`；
- `test_purge_api_never_accepts_a_path` 用 inspect 断言参数只有 `self / entry_id / apply`。

P1.4b 收口时的全量结果（2026-11-24，P1.5 之前）：

~~~text
PYTHONIOENCODING=utf-8 python -m unittest discover -s tests
Ran 117 tests in 2.703s
OK (skipped=1)
~~~

P1.5 增加 13 个批量测试后，当前全量为 130 个测试通过（1 个 skip）。

`python main.py selfcheck`：

~~~text
selfcheck: OK
red=66 yellow=20 green=89 total=175
operations=6
rules_source=json:D:\清理工具\rules\manifest.json
rules_version=p1.1-catalog-1 rules_hash=sha256:2f00c93a1acabb8771d56599a87cdaa2f4dacec8ba430f22160631de46dab3d1
~~~

真实端到端 smoke 仍使用 `tests/_p1tmp` 内的 `TEST-GREEN` subtree 规则与真实文件：

- isolate dry-run：`planned`，根未创建；
- isolate apply：`quarantined`，源消失，隔离文件存在，manifest v1.1；
- restore dry-run/apply：恢复原字节，隔离文件消失；
- purge dry-run：`purge_planned`，文件仍在；
- purge apply：`purged`，`bytes_released>0`，manifest `deleted_anything=true`；
- 全流程中扫描、隔离、恢复结果 `deleted_anything=false`，只有 purge 成功为 true。

说明：这是测试夹具路径，不是用户真实缓存文件；真实运行只应在用户明确指定、规则判定为绿色且同卷的文件上执行。

## 12. 安全不变量

- 红 > 黄 > 绿 > 未知；未知永远保护；隔离只接受绿色。
- 只移动/删除普通文件；目录、reparse、跨卷一律拒绝。
- 先写 pending，再移动；没有“先删再记”。
- `MoveFileExW flags=0`，绝不使用 `COPY_ALLOWED`；不复制后删除。
- 删除原语只允许在 `cleantool/purge.py`；其他包模块由测试禁止。
- purge API 只收 entry_id；目标只能来自校验通过的 manifest。
- purge 入口和删除前各一次硬断言；最后校验 size/mtime/sha256。
- 不覆盖隔离目标、不覆盖恢复目标；冲突改名或 `needs_review`。
- 崩溃/孤儿/坏清单只报告，不自动清理；批次目录不递归删除。
- `purged`/`restored` 终态；`deleted_anything=true` 只属于成功 purge。
- 没有计划任务、没有批量 purge、没有“到期自动释放”。
- 所有扫描/隔离/恢复/list/summary/reconcile 结果 `deleted_anything=false`。

## 13. 已知限制与后续

- 没有批量选择、GUI 隔离/删除入口、压缩、调度器；这些属于 P1.5/P2，不得在 P1.4b 文案中承诺。
- 保留期是策略门槛，不是定时器；“到期”只影响 `can_purge` 显示，不触发删除。
- pending 升级为 quarantined 时 `moved_at` 为空，因此永远不满足保留期，不能 purge；这是有意的 fail-closed。
- purge 成功后 manifest 写失败：结果 `needs_review` + `deleted_anything=true` + `bytes_released=size`，但磁盘 manifest 仍 quarantined；下次对账标 needs_review，不会重复删除。summary 可能暂时不计该字节。
- 进程间没有文件锁；校验与移动/删除之间仍存在外部程序改写/占用的 TOCTOU 窗口。当前用 `SOURCE_CHANGED`、`MOVE_FAILED`、`PURGE_DELETE_FAILED`、`needs_review` 暴露，不静默重试。
- 空批次目录、`.tmp-*` 和孤儿文件不会被自动删除；需要人工诊断。
- 旧 v1 批次在写回时升 v1.1，但规则字段保持空串；不能回答当时按哪套规则判绿，只标 `rules_unknown`。
- 隔离区默认在 `%LOCALAPPDATA%`（通常是 C:）；隔离 D: 文件必须显式传同卷 `--root`。

## 14. 文件

- `cleantool/quarantine.py`：隔离/恢复/对账/aborted 确认、manifest v1.1、hash 校验。
- `cleantool/purge.py`：唯一删除原语位置，单条显式 purge。
- `cleantool/models.py`：`QuarantineEntry`、状态常量、schema 常量。
- `cleantool/service.py`：`ScanService` 隔离/恢复/abort/purge 接口与 capabilities。
- `cleantool/cli.py`：`quarantine / -list / -restore / -reconcile / -abort / -purge` 六个子命令。
- `cleantool/gui.py`：P1.4b 文案与边界说明，无隔离/删除按钮。
- `schemas/quarantine.v1.schema.json`：旧 v1 manifest 严格 schema。
- `schemas/quarantine.v1.1.schema.json`：v1.1 manifest 严格 schema。
- `schemas/purge.result.v1.schema.json`：purge 结果 schema。
- `tests/test_quarantine.py`：14 个隔离/恢复/对账/aborted 测试。
- `tests/test_purge.py`：16 个 purge/CLI/summary 测试。
- `tests/test_scanner.py`：删除原语白名单与 purge API 反向测试。
