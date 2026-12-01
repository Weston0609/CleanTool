# P1.0 只读文件索引：实现说明

状态：**已实现，只读**（2026-11-23）。P1.0 只做“逐文件索引 + 单槽扫描 + 分页读取”，不删除、不移动、不隔离文件。

P1.1 规则 JSON 包、P1.2 UI 适配层、P1.3 全盘占用 Top、P1.4a 同盘隔离/恢复与 P1.4b 单条显式 purge 均已实现，分别见 [docs/P1_1_IMPLEMENTATION.md](P1_1_IMPLEMENTATION.md)、[docs/P1_2_IMPLEMENTATION.md](P1_2_IMPLEMENTATION.md)、[docs/P1_3_IMPLEMENTATION.md](P1_3_IMPLEMENTATION.md) 与 [docs/P1_4_IMPLEMENTATION.md](P1_4_IMPLEMENTATION.md)。设计约束见 [docs/P1_ARCHITECTURE.md](P1_ARCHITECTURE.md)。

## 1. 边界

P1.0 允许做的事：

- 只读遍历显式白名单里的绿色缓存目录；
- 对遍历到的每个路径调用统一分类器，写入四区 / 状态 / 原因；
- 写工具自己的 SQLite 索引；
- 从索引分页读取文件列表；
- 输出 `cleantool.scan.v2` JSON。

P1.0 明确不做的事：

- 不删除、不移动、不重命名用户文件；
- 不创建隔离区，不写 `MoveFileEx` / purge；
- 不清空回收站；
- 不结束进程，不请求管理员权限；
- 不执行 DISM、Windows Update、npm/pip/scoop 官方命令；
- 不做全盘 `C:\` 占用索引；
- 不把 `candidate` 当作“现在可以删”。

所有 `FileRecord` 的 `deletable` 和 `auto_select` 固定为 `false`；报告固定 `deleted_anything=false`。

## 2. 代码位置

~~~text
cleantool/
  models.py     FileRecord / IndexCategory / ScanReportV2（追加，不改 P0 类）
  index.py      SQLite 文件索引、只读分页、原子发布
  indexer.py    只读逐文件候选扫描器
  rules_store.py P1.1 规则包加载、锚点/hash 校验
  service.py    RuleService / ScanCoordinator
  cli.py        scan --v2 / files
schemas/
  scan.v2.schema.json
  rules-manifest.v1.schema.json / rules.v1.schema.json / operations.v1.schema.json
rules/
  manifest.json / red.json / yellow.json / green.json / operations.json
tests/
  test_indexer.py   扫描、分类、denied、reparse、取消、上限
  test_service.py   单槽、热更新拒绝、last-known-good、零删除
  test_schema.py    scan v2 JSON Schema 校验
~~~

P0 的 `ScanReport` / `scanner.py` / `gui.py` 没有被改写成 P1；P0 仍输出 `cleantool.p0.scan.v1`，P1 输出 `cleantool.scan.v2`。

## 3. 数据契约

### 3.1 FileRecord

每条记录代表一个文件或一个目录行：

| 字段 | 含义 |
|---|---|
| `record_id` | 索引内自增 ID |
| `scan_id` | 本次扫描 ID |
| `root_id` | 发现它的绿色扫描根规则 ID |
| `rule_id` | 分类命中的规则 ID |
| `category_id` | 规则类别 |
| `path` | 规范化绝对路径 |
| `size` | 文件字节数；目录行为 0 |
| `mtime_ns` | 修改时间，纳秒 |
| `tier` | red / yellow / green / unknown |
| `status` | 见下表 |
| `reason_code` | 机器可读原因 |
| `reason_text` | 中文原因 |
| `depth` | 相对扫描根的层数 |
| `is_reparse` | 是否 reparse point |
| `is_dir` | 是否目录行 |
| `deletable` | P1.0 恒为 false |
| `auto_select` | P1.0 恒为 false |

### 3.2 状态

| status | 含义 | deletable |
|---|---|---|
| `candidate` | 命中绿色规则，未来有资格进入独立确认的软删除流程 | false（P1.0） |
| `protected_red` | 禁碰区 | false |
| `protected_yellow` | 谨慎区，需逐项确认 | false |
| `unknown` | 未命中规则，默认保护 | false |
| `skipped_denied` | 权限拒绝 | false |
| `skipped_reparse` | reparse point，未跟随 | false |
| `skipped_truncated` | 达到时间 / 文件数上限 | false |
| `error` | stat 或分类异常 | false |

硬规则：

- `unknown` 不等于可删；`unknown` 永远 `deletable=false`。
- `candidate` 只可能来自 `tier=green` 且规则 `deletable=true` 且 `p0_actionable=true`。
- 绿色但不可执行的规则（例如 P1 预留项）按 `unknown` 保护，不升级为 candidate。
- `tier` 与 `status` 都由分类器一次写入，UI 不得自行推导。

### 3.3 ScanReportV2

顶层包含：

- `schema`、`scan_id`、`mode`、`status`、`coverage`、`deleted_anything`；
- `rules_version`、`rules_hash`、`tool_version`；
- `started_at`、`finished_at`、`duration_s`；
- `drive`、`scan`、`totals`、`facets`、`by_tier`；
- `categories`、`index`、`top`、`errors`。

`schemas/scan.v2.schema.json` 是机器可读契约；其中 `deleted_anything` 为 `const false`，每个文件的 `deletable` / `auto_select` 也为 `const false`。

## 4. 完整性与发布语义

这是 P1.0 最容易被误读的地方，必须区分三个概念：

| 概念 | 含义 |
|---|---|
| `status` | 扫描生命周期：`complete` / `cancelled` / `timeout` / `partial` / `error` |
| `coverage` | 数据覆盖：有 denied / reparse / 截断 / error 时为 `partial` |
| `index.complete` | 这份索引是否可以作为“完整数据”使用 |

实现公式：

~~~python
data_complete = (
    status == "complete"
    and not ctx.truncated
    and ctx.denied == 0
    and ctx.errors == 0
    and totals["reparse_skipped"] == 0
)
coverage = "complete" if data_complete else "partial"
~~~

因此：

- 扫描跑完但有一个目录无权限：`status=complete`、`coverage=partial`、`index.complete=false`。
- `ScanReportV2.complete` 只有在 `status=complete` 且 `coverage=complete` 时才为 true。
- 只有 `status=complete` 才发布索引；`cancelled` / `timeout` / `partial` / `error` 丢弃 staging。
- `coverage=partial` 的索引仍会发布，因为行数据有用；但它带有 `index.complete=false`，后续缓存和 UI 不得把它当“完整总量”。

denied 目录会写一行 `is_dir=true` 的 `skipped_denied`，所以 `denied_dirs` 可见，不会静默归零。reparse point 会写 `skipped_reparse`，不跟随。

## 5. 扫描范围与分类

P1.0 的 `scan --v2` 是 **candidate 范围**，不是全盘：

- 只从 `GREEN_RULES` 推导扫描根；
- 支持 exact、subtree、glob、glob_subtree 四种根；
- 浏览器 profile 的 glob 只展开目录，不跟随 reparse；
- 多个根重叠时先去重，父根覆盖子根，避免重复计数；
- 每个路径仍然用完整 `RULES`（红 / 黄 / 绿 / 未知）分类，判定优先级仍是 **RED > YELLOW > GREEN > UNKNOWN**；
- 红 / 黄 / 未知目录只记录，不递归；
- 只有绿色且可执行的目录才继续入栈；
- 扫描器自己跳过 reparse，所以调用 `classify(..., verify_reparse=False)`，避免重复 realpath 检查；这不改变四区优先级。

因此：

- 真实候选扫描里 `facets.tier.green` 可能有值，`red/yellow/unknown` 通常为 0，因为根只来自绿区。
- 如果绿根下嵌套了红/黄/未知路径，它们会以 `protected_red` / `protected_yellow` / `unknown` 出现，但不会继续向下扫。
- 要判断任意单一路径的四区归属，用 `python main.py classify PATH...`，不要拿 candidate 扫描结果当全盘结论。

上限与取消：

- `max_seconds` 是本次扫描墙钟上限；`max_files` 是全局文件行上限（P0 是每类上限）。
- 到上限：`status=partial`、`truncated=true`，staging 不发布。
- 取消：`status=cancelled`，staging 不发布，`wait()` 仍可拿到本次报告用于清点。
- 进度只更新内存快照，约每 0.25 秒回调一次，不逐文件刷 UI。

## 6. 单槽协调与规则热更新

`cleantool/service.py`：

- `RuleService` 持有不可变 `RuleSnapshot(rules, green_rules, version, hash)`。
- `reload()` 先校验再原子替换；失败保留 last-known-good。
- 空规则、空绿色规则、空版本号都抛 `ValueError`。
- `ScanCoordinator` 单槽：`idle` / `running` / `cancelling`。
- 忙碌时 `start_candidate_scan()` 返回 `status="busy"`，不排队、不并发。
- 扫描中 `reload_rules()` 返回 `ReloadResult(status="rejected", code="SCAN_IN_PROGRESS", active_version, scan_id)`，不改变当前规则快照。
- `cancel()` 设置取消事件；`wait()` 等 worker 结束并返回报告。
- worker 异常写 `last_error`，清空上一次 `last_report`，回到 `idle`。

锁只保护状态迁移与规则快照，不在整个扫描期间持有。

## 7. 索引与分页

`cleantool/index.py` 使用 SQLite：

- `meta` 表存 schema、scan_id、规则版本、规则 hash、工具版本等；
- `files` 表存 FileRecord；
- `path_key` 唯一，按“反斜杠 + 小写”去重；
- 索引读取使用 `file:...?mode=ro` 加 `PRAGMA query_only=ON`，并校验 schema_version；
- 写入索引是工具缓存，不是用户数据。

分页接口：

~~~text
ScanIndex.page(tier=?, status=?, rule_id=?, root_id=?,
               offset=0, limit=100, order=size_desc|size_asc|path_asc,
               files_only=true)
~~~

`files_only=true` 默认排除目录行；需要看 denied 目录时用 `files --include-dirs`。

发布：

- 默认写 `<index_dir>/<scan_id>.sqlite.staging-xxxx`；
- 完成且 `status=complete` 才 `os.replace` 到 `<scan_id>.sqlite`；
- 非 complete 丢弃 staging；
- 显式 `--index-path` 是测试/调试模式，直接写该文件、不走发布。

## 8. CLI

先做一次只读候选扫描：

~~~bat
python main.py scan --v2 --max-seconds 30
~~~

输出 JSON：

~~~bat
python main.py scan --v2 --max-seconds 30 --json --out reports/scan-v2.json
~~~

指定工作区内索引目录（便于检查发布结果）：

~~~bat
python main.py scan --v2 --index-dir _p1index/publish --max-seconds 30 --quiet --json
~~~

分页读取：

~~~bat
python main.py files --index _p1index/publish/<scan_id>.sqlite --limit 50
python main.py files --index <index> --tier green --status candidate --order size_desc --reason
python main.py files --index <index> --include-dirs --status skipped_denied
~~~

`files` 参数：

| 参数 | 作用 |
|---|---|
| `--index` | 必填，`scan --v2` 生成的 SQLite |
| `--tier` | red / yellow / green / unknown |
| `--status` | candidate / protected_red / protected_yellow / unknown / skipped_denied / skipped_reparse / skipped_truncated / error |
| `--rule` | 按 rule_id |
| `--root` | 按 root_id |
| `--offset` | 默认 0 |
| `--limit` | 1..1000，默认 100 |
| `--order` | size_desc / size_asc / path_asc |
| `--include-dirs` | 包含目录行 |
| `--reason` | 显示 reason_code / reason_text |
| `--json` | 输出分页 JSON |

退出码：`scan --v2` 的 `status` 为 `complete` 或 `partial` 时返回 0；`cancelled` / `timeout` / `error` 返回 1。`files` 正常返回 0，索引不存在或 schema 不符返回 1。

## 9. 验证记录

测试：

~~~bat
python -m unittest discover -s tests -v
~~~

P1.0 完成时：**47 个测试通过**（P0 33 + P1.0 14）。P1.1 后全量为 **59 个测试通过**（P1.1 增加 12），见 [docs/P1_1_IMPLEMENTATION.md](P1_1_IMPLEMENTATION.md)；P1.2 后全量为 **72 个测试通过**（再增加 13），见 [docs/P1_2_IMPLEMENTATION.md](P1_2_IMPLEMENTATION.md)。P0 的 `test_no_deletion_primitives_in_package` 仍然通过，包内没有删除原语。

真实只读候选扫描（2026-11-23，工作区 `_p1index/publish`，`--max-seconds 30`）：

~~~text
status=complete
coverage=partial
duration_s=10.234
files=8604
dirs=289
bytes=1,152,094,081
candidate_files=8604
candidate_bytes=1,152,094,081
denied_files=0
denied_dirs=23
errors=0
reparse_skipped=1
index.file_rows=8604
index.dir_rows=289
index.complete=false
deleted_anything=false
~~~

`coverage=partial` 的原因是可读性限制：用户临时目录、Windows SystemTemp、WER 归档/队列、LiveKernelReports 等有 denied 目录；不是扫描中断。索引已发布且 `complete=false`，不能当作完整总量。

Top 3（按大小）：

~~~text
192 MB  C:\Windows\Temp\Whesvc\whesvc_input_delays_trace.etl
44.0 MB C:\Users\13639\AppData\Local\Microsoft\Edge\User Data\Default\Cache\Cache_Data\data_3
16.0 MB C:\Users\13639\AppData\Local\NVIDIA\DXCache\e1efa9db72a5044d.nvph
~~~

JSON Schema 已用 `jsonschema 4.26.0` 对真实 `scan v2` 输出校验通过；`categories=89`，`top.candidates=50`。

## 10. 已知限制

- P1.0 当时没有 UI；P1.2 已把 Tkinter 重写为只消费 `ScanService`/索引，但本文记录的 P1.0 CLI 路径不变。
- 没有全盘占用索引；`files` 只覆盖这次候选扫描写入的行（全盘 Top 留 P1.3）。
- P1.0 当时没有启动缓存；P1.2 已增加候选扫描 last-good 摘要缓存，见 P1.2 文档。
- P1.1 已提供 `rules/` JSON 包；但 P1.0 的 `scan` 命令仍可使用内置 catalog 回退，规则包默认由 `RuleService()` 加载。
- 没有软删除 / 隔离区；`candidate` 只是“未来可进入独立确认流程”，现在不可删。
- 目录行 `size=0`，P1.0 不做目录聚合大小；目录树属于 P1.3。
- 索引按文件行存储，大范围扫描会变大；受 `max_files` 和 `max_seconds` 限制。
- `path_key` 使用 Windows 大小写不敏感语义；同一路径不同大小写只保留一行。
- denied 只代表本次权限下不可读，不代表文件不存在或 0 字节。

## 11. 下一阶段

按 [docs/P1_ARCHITECTURE.md](P1_ARCHITECTURE.md) 的顺序：

1. **P1.1（已完成）**：规则 JSON + schema + hash + last-known-good；红/黄/绿锚点不可被热更新移除。
2. **P1.2（已完成）**：headless `ScanService`，Tkinter 改用 service；标签过滤只查索引，不重扫。
3. **P1.3**：候选 Top 50 → 可选全盘占用 Top 50 → 目录树懒加载；观察型数据永远不可删。
4. **P1.4**：同盘隔离区 + manifest + 恢复；必须在索引、规则版本、解释文案稳定之后。

P1.4 之前，工具仍然没有删除入口。
