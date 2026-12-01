# P1.5 实现与验证：显式批量与只读隔离仪表盘

状态：**P1.5 已实现**。批量层只接收用户给出的显式清单，逐条委托现有单条服务；没有新增删除原语，没有放宽任何单条校验。  
范围：批量隔离、批量恢复、批量永久释放、`batch.result.v1`、`ScanService` 包装、三个 CLI 子命令、只读隔离仪表盘、测试与真实 smoke。  
不在范围：`--all`、按状态筛选、目录遍历/通配、GUI 隔离/恢复/释放按钮、压缩、计划任务/调度器、“到期自动释放”、空批次目录递归删除。

## 1. 目标与边界

P1.4a/P1.4b 已能处理单个显式文件与单条 `entry_id`，但用户仍需手工重复命令。P1.5 只解决“把一组显式输入安全地跑完并逐条报告”：

- 批量隔离只接受显式路径列表；批量恢复/释放只接受显式 `entry_id` 列表。
- 每条仍然走原单条服务，所有绿色/可删/同盘/状态/普通文件/非 reparse/size/mtime/sha256/保留期校验原样生效。
- 不提供“扫描结果全选”“按状态全部释放”“某个目录下全部文件”这类隐式集合。
- 单条失败或异常只影响该条；批次可能以 `partial` 结束，且**没有事务回滚**。
- 扫描进行中（`ScanCoordinator.busy`）整批拒绝，不执行半批、不排队。
- `cleantool/batch.py` 不含删除、移动、复制原语；永久删除仍只在 `cleantool/purge.py`。

## 2. BatchService

文件：`cleantool/batch.py`。

~~~python
BATCH_SCHEMA = "cleantool.batch.result.v1"
MAX_BATCH_ITEMS = 100
BATCH_KINDS = ("quarantine", "restore", "purge")

class BatchService:
    def __init__(self, quarantine, purge) -> None: ...
    def quarantine_paths(self, paths: Iterable[str], *, apply: bool = False) -> dict: ...
    def restore_entries(self, entry_ids: Iterable[str], *, apply: bool = False) -> dict: ...
    def purge_entries(self, entry_ids: Iterable[str], *, apply: bool = False) -> dict: ...
~~~

- `quarantine_paths` 逐条调用 `QuarantineService.quarantine_file(path, apply=apply)`。
- `restore_entries` 逐条调用 `QuarantineService.restore(entry_id, apply=apply)`。
- `purge_entries` 逐条调用 `PurgeService.purge_entry(entry_id, apply=apply)`；仍不接受路径。
- 默认 `apply=False`，即 dry-run。
- 传入单个字符串而不是列表会抛 `TypeError`，避免把字符串拆成字符。

### 2.1 输入上限与显式性

- 空清单：任何单条调用之前返回 `status=rejected`、`code=EMPTY_BATCH`。
- 超过 100 项：任何单条调用之前返回 `status=rejected`、`code=BATCH_TOO_LARGE`，提示拆分。
- 去重保序：隔离路径用 `try_normalize` + `normcase` 做键；恢复/释放用去空白后的 `entry_id`。
- 结果保留 `requested / unique / duplicates_removed`；重复输入不会被静默吞掉。

### 2.2 逐条执行

- 顺序执行，不并发；每条的异常被捕获为该条 `status=error`、`code=BATCH_ITEM_INTERNAL`，批次继续。
- 每条结果是底层 result 的扩展：保留 `cleantool.quarantine.result.v1` 或 `cleantool.purge.result.v1`，并附加：
  - `item_index`：1 基序号；
  - `input`：该条原始输入（隔离为路径，恢复/释放为 entry_id）。
- 底层校验失败不会被批量层改写为成功；批量层不做二次分类，也不补算 hash。

## 3. 批次结果

顶层字段：

~~~text
schema / kind / status / code / message / apply / dry_run / root /
requested / unique / duplicates_removed / items / summary /
deleted_anything / bytes_released
~~~

- `kind`：`quarantine` / `restore` / `purge`。
- `status`：`planned` / `completed` / `partial` / `rejected` / `failed` / `busy` / `error`。
- `root`：本次使用的隔离区根。
- `deleted_anything`：只有 `kind=purge` 且任一条目底层 `deleted_anything=true` 才为真；隔离/恢复固定 `false`。
- `bytes_released`：仅汇总底层 `bytes_released`，不按输入大小估算。

`summary` 固定 13 个非负整数：

~~~text
total / planned / succeeded / rejected / failed / needs_review / errors /
requested_bytes / bytes_planned / bytes_moved / bytes_restored /
bytes_released / rules_unknown
~~~

状态归类：

| 条件 | 批次 status |
|---|---|
| dry-run，全部为计划态 | `planned` |
| apply，全部成功 | `completed` |
| 全部拒绝 | `rejected` |
| 全部失败/异常且无成功 | `failed` |
| 成功与拒绝/失败/待复核混合 | `partial` |
| 扫描进行中，整批未执行 | `busy` |
| 批次级内部异常，整批未完成 | `error` |

说明：`needs_review` 不是“成功”；若一批全部是 `needs_review`，当前归类为 `partial`，不宣称完成。批量没有事务，`partial` 时已执行的条目不回滚。

## 4. JSON Schema

文件：`schemas/batch.result.v1.schema.json`。

- draft 2020-12，`additionalProperties=false`。
- 顶层 required 15 字段；`kind` 三个枚举；`status` 七个枚举。
- `items` 中每条要求 `item_index`（integer ≥ 1）与 `input`（string），允许保留底层 result 的额外字段。
- `summary` 的 13 个字段均为 integer ≥ 0。
- 组合约束：
  - `status=planned` 必须 `dry_run=true`；
  - `status=completed` 必须 `dry_run=false`；
  - `deleted_anything=true` 必须 `kind=purge`；
  - `kind=quarantine/restore` 时 `deleted_anything=false` 且 `bytes_released=0`。

## 5. ScanService 包装与 busy

文件：`cleantool/service.py`。

~~~python
ScanService.quarantine_batch(paths, *, apply=False) -> dict
ScanService.restore_quarantine_batch(entry_ids, *, apply=False) -> dict
ScanService.purge_quarantine_batch(entry_ids, *, apply=False) -> dict
~~~

- 每个入口先检查 `self._coordinator.status().get("busy")`；busy 时直接返回整批 `busy`，`code=SCAN_IN_PROGRESS`，不调用 BatchService。
- 批次级异常返回 `status=error`、`code=BATCH_INTERNAL`，不向 UI 抛栈。
- 每次调用写事件日志；purge 批次只要 `deleted_anything=true` 就以 warning 级别记录。
- 三个入口都不新增删除路径，仍复用 `PurgeService`。

## 6. CLI

文件：`cleantool/cli.py`。新增：

~~~bat
python main.py quarantine-batch --path <file> [--path <file> ...] [--from-file <list>] [--root <dir>] [--retention-days 3] [--apply] [--json]
python main.py quarantine-restore-batch --entry <id> [--entry <id> ...] [--from-file <list>] [--root <dir>] [--retention-days 3] [--apply] [--json]
python main.py quarantine-purge-batch --entry <id> [--entry <id> ...] [--from-file <list>] [--root <dir>] [--retention-days 3] [--apply] [--json]
~~~

- `--path` / `--entry` 可重复；同一批可与 `--from-file` 混用。
- `--from-file` 使用 `utf-8-sig`，一行一个，`strip` 后跳过空行；文件上限 1 MiB，超过直接报错，不进入批量服务。
- 默认 dry-run；`--apply` 才移动/恢复/删除。
- 文本输出包含批次状态、请求/去重/重复数、逐条 `item_index/status/code` 与来源/目标、summary 与字节、`deleted_anything`。
- 退出码：`planned` 与 `completed` 为 0；`partial/rejected/failed/busy/error` 为 1。
- 没有 `--all`、`--status` 筛选、目录参数或通配展开。

### 6.1 CLI 工厂修复

真实 CLI smoke 暴露出一个被 mock 掩盖的 bug：`_quarantine_service` 曾把 `RuleService().snapshot().rules` 传给 `QuarantineService`，但后者需要带 `snapshot()` 的 `RuleService` 本身，导致：

~~~text
AttributeError: 'tuple' object has no attribute 'snapshot'
~~~

该错误会被批量层捕获为 `BATCH_ITEM_INTERNAL`，看起来像单条失败，实际整条 CLI 路径都不可用。现已改为：

~~~python
rules = RuleService()  # QuarantineService calls snapshot() once itself
return QuarantineService(rules, root=..., retention_days=...)
~~~

并新增回归测试 `BatchCliTests.test_real_cli_factory_passes_rule_service_not_raw_list`：不 mock 工厂，直接调用 `main([...])`，断言得到一个正常的业务拒绝，而不是 `BATCH_ITEM_INTERNAL`。

## 7. GUI：只读隔离仪表盘

文件：`cleantool/gui.py`。

- 页签顺序：风险摘要 / 文件列表 / Top 50 / 全盘占用 / **隔离仪表盘** / 规则库 / 路径检查 / 边界说明，共 8 个。
- 四张只读数字卡：
  - 可清理候选：来自当前扫描 `candidate_bytes/candidate_files`；没有扫描数据时显示 `—`，不显示假 0；
  - 已隔离未释放：`summary.bytes_quarantined`；
  - 隔离区实际占用：`summary.bytes_on_disk`；
  - 已真正释放：`summary.bytes_released`。
- summary 行显示条目数、各状态计数、可恢复、到期可释放、规则未知、孤儿、错误数；`needs_review` 用红色提示。
- 只读 entry 表最多渲染前 500 条，列为状态/大小/创建时间/原路径/`entry_id`，并在 footer 标出总数。
- 只有“刷新隔离摘要”按钮；**没有**隔离、恢复或释放按钮。
- 页签切换才加载全量清单；`_refresh_all` 仅在当前页就是仪表盘时刷新，避免 200ms 轮询反复读全部 entry。
- 文案明确：批量操作在 CLI，默认 dry-run，`--apply` 才执行；本页记录全部 `deletable=false`。

## 8. 测试

新增 `tests/test_batch.py`，共 13 个用例；全量 **130 个测试通过，1 个 symlink 用例在 Windows 无权限环境跳过**。

覆盖：

- 批量隔离 dry-run 不创建隔离根、`bytes_planned` 正确；
- apply 后 `completed`、`deleted_anything=false`、`bytes_moved`；
- 路径大小写重复去重；
- 空批、101 项整批拒绝，且没有单条调用；
- 单条坏路径不阻断其他条目，批次 `partial`；
- 批量恢复；
- 批量 purge dry-run 通过 mock 证明未调用 `os.remove`；
- 批量 purge apply 中一条缺失时只释放合法条目，批次 `partial`；
- 重复 `entry_id` 只释放一次；
- `ScanService` busy 时整批拒绝且不调用 `BatchService`；
- CLI `--from-file`、`--apply`、JSON 与 schema；
- 空输入退出码 1 且不创建隔离根；
- 真实 CLI 工厂回归（不 mock）。

## 9. 真实 smoke

夹具：`tests/_p1tmp/batch-real-*` 下的 TEST-GREEN 子树，两个普通文件，`retention_days=0`。

| 步骤 | 结果 |
|---|---|
| 批量隔离 dry-run | `status=planned`，`unique=2`，`bytes_planned=30`，`root_created=false` |
| 批量隔离 apply | `status=completed`，`succeeded=2`，`bytes_moved=30`，`deleted_anything=false` |
| 批量释放 dry-run | `status=planned`，`planned=2`，`deleted_anything=false` |
| 批量释放 apply | `status=completed`，`succeeded=2`，`bytes_released=30`，`deleted_anything=true` |

四个结果均通过 `schemas/batch.result.v1.schema.json` 校验；夹具已清理。

GUI 构造 smoke：8 个页签顺序正确；隔离仪表盘在无扫描数据时候选显示 `—`，其余三个数字为 `0 B`；关闭时扫描被取消，未发布索引。

## 10. 已知限制

- 批量不是事务：逐条执行，可能 `partial`；已成功条目不回滚。
- 全部 `needs_review` 的 apply 批次当前标为 `partial`，不是 `completed`，也不代表文件已释放。
- busy 时整批拒绝，不排队、不执行半批；调用方需在扫描结束后重试。
- 没有计划任务/调度器，“到期可释放”只是门槛，不会自动 purge。
- `--from-file` 上限 1 MiB，超限不截断、不部分执行。
- 批次目录、`.tmp-*`、孤儿文件不会因批量结束自动删除；批次目录不递归删除。
- 校验与移动/删除之间仍存在外部程序改写/占用的 TOCTOU 窗口；失败会暴露为底层 code 或 `needs_review`。
- GUI 仍然只读；没有隔离/恢复/释放按钮，也没有批量选择。
- 删除原语白名单仍只允许 `cleantool/purge.py` 的 `os.remove(`；`batch.py` 不含任何删除/移动原语。
