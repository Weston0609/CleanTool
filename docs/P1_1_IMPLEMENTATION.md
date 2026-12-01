# P1.1 规则 JSON 包：实现说明

状态：**已实现，只读**（2026-11-23）。P1.1 只把规则源从 Python 常量扩展为可校验的 JSON 包，并接入 last-known-good 与扫描元数据；没有删除、移动、隔离或执行任何官方命令。

设计约束见 [docs/P1_ARCHITECTURE.md](P1_ARCHITECTURE.md)；P1.0 索引实现见 [docs/P1_IMPLEMENTATION.md](P1_IMPLEMENTATION.md)。

## 1. 边界

P1.1 新增：

- `rules/` 下的 manifest、红/黄/绿规则文件和 operations 文件；
- 三个 JSON Schema：manifest、rules、operations；
- `cleantool/rules_store.py`：加载、类型/语义校验、锚点保护、hash 校验；
- `RuleService` 默认优先加载 JSON 包；无效包 fail-closed，失败保留 last-known-good；
- 扫描报告写入当前规则 `rules_version` / `rules_hash`；
- `tools/export_rules.py` 从内置 catalog 生成可验证的规则包。

P1.1 仍然不做：

- 不删除、不移动、不重命名用户文件；
- 不创建隔离区，不写 `MoveFileEx` / purge；
- 不执行 DISM、Windows Update、npm/pip/scoop 等官方命令；
- 不提供规则编辑 UI、不提供 HTTP API、不做全盘索引；
- 不把 `candidate` 当成“现在可以删”。

## 2. 包布局与格式

~~~text
rules/
  manifest.json      包元数据、文件映射、counts、rules_hash
  red.json           { "schema_version": 1, "tier": "red", "rules": [...] }
  yellow.json        { "schema_version": 1, "tier": "yellow", "rules": [...] }
  green.json         { "schema_version": 1, "tier": "green", "rules": [...] }
  operations.json    { "schema_version": 1, "operations": [...] }
schemas/
  rules-manifest.v1.schema.json
  rules.v1.schema.json
  operations.v1.schema.json
~~~

当前包：

~~~text
version=p1.1-catalog-1
counts: red=66 yellow=20 green=89 operations=6
rules=175
rules_hash=sha256:2f00c93a1acabb8771d56599a87cdaa2f4dacec8ba430f22160631de46dab3d1
~~~

`rules_hash` 覆盖红 + 黄 + 绿规则的内容（按规则字段规范序列化后 SHA-256），**不覆盖 operations**。operations 仍必须通过 schema、字段类型、ID 唯一和 `p0_actionable=false` 校验；P1.1 不执行其中任何命令。

## 3. 加载校验：fail-closed

`RuleLoader.load()` 按以下顺序检查，任一失败抛 `RuleLoadError`，调用方保留旧快照或拒绝启动：

1. manifest 必须是普通文件，读取前后 size/mtime_ns 不变；
2. manifest 字段必须精确匹配，不能缺字段或多字段；
3. `schema_version=1`、`package=cleantool-rules`、version 格式、`generated_at` 带时区的 ISO 时间；
4. `files` 四个键只能指向 rules 目录直属的 `.json` 文件，禁止绝对路径、子目录和 `..`；
5. 每个规则/操作文件精确字段、类型、枚举；不允许未知字段；
6. 规则 ID 唯一且符合格式；tier 只能是 red/yellow/green；match 只能是 exact/subtree/glob/glob_subtree；
7. `validate_catalog` 的 P0 语义检查，加上 green 数量 50..100；
8. 红/黄/绿锚点完整性检查（见第 4 节）；
9. 重新计算 `rules_hash`，必须与 manifest 完全一致；
10. 四个文件的 counts 必须与 manifest 一致。

如果 `jsonschema` 可用，还会对三个 schema 做校验；**手工校验是权威**，schema 缺失或非法同样拒绝加载。运行时不要求安装 `jsonschema`。

`load_default_package()` 的缺失语义：

- manifest 不存在（`FileNotFoundError`）：允许回退到内置 catalog，兼容 P0；
- manifest 存在但不可读、不是普通文件、或加载失败：抛错，**绝不静默回退**。

## 4. 锚点保护

P1.1 把内置规则定义视为 canonical 锚点：

| 区 | 锚点数 | 不可变内容 | 允许的更新 |
|---|---:|---|---|
| 红 | 66 | id + pattern + match | 可补充新红规则；新红不得 deletable/auto_select/p0_actionable |
| 黄 | 20 | id + pattern + match | 可补充新黄规则；新黄不得 deletable/auto_select/p0_actionable |
| 绿 | 89 | id + pattern + match | 可在内置绿色 subtree 根之下补充新绿规则 |

任何锚点被删除、改名、改 pattern 或改 match，包都会被拒绝。绿色规则还额外满足：

- 新绿规则的固定前缀必须落在某个内置绿色 subtree 根之下；
- 新绿规则仍要通过 `validate_catalog`，不得整体落在红区；
- green 总数必须保持 50..100。

这样 JSON 热更新不能把 `C:\`、用户主目录或整个 Program Files 变成绿色，也不能通过删除黄区规则让某路径降级为绿色。P1.1 实现时把黄区也纳入锚点，是对“黄区不得被静默降级”的额外加固，不改变四区优先级。

## 5. 运行时接入

`RuleService`：

- `RuleService()`：优先加载 `rules/manifest.json`；成功则快照 `source=json:<manifest_path>`、`strict=True`；
- manifest 不存在：回退内置 catalog，`source=catalog`；
- manifest 存在但无效：构造失败，不猜测、不回退；
- 显式传入 rules 的调用（测试/P0 嵌入）：保留轻量校验，`strict=False`；
- `reload_from_manifest(path)`：加载并原子替换完整快照；失败时旧快照不变；
- `snapshot()` 返回不可变 `RuleSnapshot`，含 `rules/green_rules/version/hash/operations/source`。

`ScanCoordinator`：

- 启动扫描时冻结快照，并把 `rules_version/rules_hash` 传给 `scan_candidates`；
- 扫描中调用 `reload_rules_from_manifest()` 返回 `status=rejected, code=SCAN_IN_PROGRESS`，不改变当前扫描的规则；
- 加载失败返回 `code=INVALID_RULES`，保留 last-known-good；
- 单槽、不排队、不并发；P1.1 仍为零删除。

`scan --v2` 报告和 SQLite 索引元数据都写入当前 `rules_version/rules_hash`，不再硬编码 P1.0 的版本。

## 6. 导出与更新流程

从内置 catalog 重新生成包：

~~~bat
python tools/export_rules.py
python tools/export_rules.py --out rules --version p1.1-catalog-1
python tools/export_rules.py --generated-at 2026-11-23T23:00:00+08:00
~~~

导出脚本先写临时目录，用 `RuleLoader` 验证，再替换数据文件，最后替换 manifest；中途失败会留下 hash 不匹配的包，加载器会拒绝，不会带着半份规则运行。

当前 canonical 源仍是 `cleantool/catalog.py`；`rules/` 是它的可校验导出。要新增/修改规则，先改 catalog，再导出并跑测试，避免 JSON 与内置兜底规则悄悄分叉。

## 7. 验证记录

测试：

~~~bat
python -m unittest discover -s tests -v
~~~

P1.1 完成时 **59 个测试通过**；P1.2 后全量为 **72 个测试通过**（见 [docs/P1_2_IMPLEMENTATION.md](P1_2_IMPLEMENTATION.md)）。P1.1 口径如下：

- P0：33；
- P1.0：14；
- P1.1：12（默认包与 catalog 一致、缺红锚点、改红锚点、改绿锚点、缺绿锚点、缺黄锚点、绿区越界、hash 不匹配、坏包保留 LKG、扫描元数据、成功热更新、扫描中拒绝）。

`python main.py selfcheck`：

~~~text
selfcheck: OK
red=66 yellow=20 green=89 total=175
operations=6
rules_source=json:D:\清理工具\rules\manifest.json
rules_version=p1.1-catalog-1 rules_hash=sha256:2f00c93a1acabb8771d56599a87cdaa2f4dacec8ba430f22160631de46dab3d1
~~~

真实只读候选扫描（2026-11-23，`--max-seconds 20`，索引 `_p1index/p11_2.sqlite`）：

~~~text
status=complete
coverage=partial
duration_s=11.62
files=8672
dirs=328
bytes=1,169,783,079
candidate_files=8672
candidate_bytes=1,169,783,079
denied_files=0
denied_dirs=23
errors=0
reparse_skipped=1
index.file_rows=8672
index.dir_rows=328
index.complete=false
deleted_anything=false
rules_version=p1.1-catalog-1
rules_hash=sha256:2f00c93a1acabb8771d56599a87cdaa2f4dacec8ba430f22160631de46dab3d1
tool_version=0.3.0-p1.1
~~~

`coverage=partial` 来自权限拒绝目录（用户 Temp、Windows SystemTemp、WER、LiveKernelReports 等），不是扫描中断；索引已发布但 `complete=false`，不能当完整总量。

该报告已用 `jsonschema 4.26.0` 对 `schemas/scan.v2.schema.json` 校验通过。

## 8. 已知限制

- P1.1 当时没有规则编辑 UI、没有规则面板；P1.2 已增加只读规则面板，仍不提供编辑。
- 没有 HTTP 服务；`RuleService` 是 headless 入口。
- 没有启动缓存；P1.1 不改变 P1.0 的每次扫描行为。
- `rules_hash` 不覆盖 operations；operations 只做 schema/语义校验，P1.1 不执行。
- 锚点保护保证“不能删/改内置规则”，但不保证新增规则一定符合未来业务预期；新增规则仍需人工审查和测试。
- 目录行 `size=0`、全盘占用 Top、目录树仍属于 P1.3。

## 9. 下一阶段

P1.2 已实现 headless `ScanService` 与 UI 适配层，让界面只消费 service/索引，不直接读文件系统；仍不提供删除入口。之后才是 P1.3 Top/目录树与 P1.4 隔离区。
