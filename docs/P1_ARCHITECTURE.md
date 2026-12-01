# P1 架构铺路

状态：P1.0 只读文件索引、P1.1 规则 JSON 包、P1.2 UI 适配层、P1.3 全盘只读占用 Top/目录树/旧索引保留、P1.4a 同盘隔离与恢复、P1.4b manifest v1.1/aborted/单条显式 purge、P1.5 显式批量与只读隔离仪表盘已实现；P2 产品层（82 条 allowlist、P2 专用扫描、计划/分批、GUI 清理/回档、显式释放）也已实现，见 [`docs/P2_IMPLEMENTATION.md`](P2_IMPLEMENTATION.md)；计划任务/自动释放仍未实现。  
目标：在 P0 只读内核之上，先把 **数据契约、规则源、UI 适配层** 解耦，避免 P1 边写界面边改内核。P1.0 的实现细节见 [`docs/P1_IMPLEMENTATION.md`](P1_IMPLEMENTATION.md)，P1.1 见 [`docs/P1_1_IMPLEMENTATION.md`](P1_1_IMPLEMENTATION.md)，P1.2 见 [`docs/P1_2_IMPLEMENTATION.md`](P1_2_IMPLEMENTATION.md)，P1.3 见 [`docs/P1_3_IMPLEMENTATION.md`](P1_3_IMPLEMENTATION.md)，P1.4a/P1.4b 见 [`docs/P1_4_IMPLEMENTATION.md`](P1_4_IMPLEMENTATION.md)，P1.5 见 [`docs/P1_5_IMPLEMENTATION.md`](P1_5_IMPLEMENTATION.md)。

## 0. 先纠正一个关键事实

截图里看到的是 DSH 的 Web 任务面板，不是清理工具的前端。

当前 P0 前端是 Python Tkinter 桌面窗口：

- 文件：[`cleantool/gui.py`](../cleantool/gui.py)
- 标题：`C 盘清理助手 · P0 只读扫描`
- 尺寸：1180 × 760
- 技术：Tkinter / ttk，没有 HTML/CSS/JS，没有本地 HTTP Server

P0 已经有一个“数据出口”，但还不是完整文件索引：

- `python main.py scan --json` 输出 `cleantool.p0.scan.v1` JSON。
- `python main.py scan --json --out reports/scan.json` 写文件。
- `CategoryResult` 只有类别级聚合 + 每类最多 200 个 `samples`；`top_files` 只是扫描范围内的 Top N。
- `FileEntry` 当前字段只有 `path / size / mtime / tier / rule_id`，没有逐文件状态和跳过原因。

所以 P1 不能直接“点击标签就显示完整文件列表”，必须先补文件索引。

## 1. P1 的三条主轴

~~~text
Python 内核
  ├─ ScanService / RuleService        ← 唯一业务入口
  ├─ JSON 契约（scan v2 / rules v1）  ← 可审计、可回放
  ├─ CLI 适配器（stdout / --out）     ← 已有，继续保留
  ├─ HTTP 适配器（127.0.0.1）         ← 可选，给 Web 前端
  └─ Tkinter 适配器                    ← P0 界面可继续用
~~~

原则：

1. **内核不依赖 UI**：扫描、分类、规则解释都不 import Tkinter 或 HTTP。
2. **UI 不直接读文件系统**：只消费 JSON / 本地 API。
3. **CLI 和 Web 共用同一 service**，避免两套判定逻辑。
4. **没有删除入口的阶段**，API 也不提供删除路由。

## 2. 数据契约：scan v2 + 文件索引

### 2.1 为什么 v1 不够

P0 的 `ScanReport` 适合审计汇总，不适合列表：

- 每类只保留 200 个样本，无法支撑“绿色/黄色标签下完整文件列表”。
- 样本没有 `status`，无法区分“可清理 / 拒绝访问 / 占用中 / reparse / 超限”。
- `top_files` 只覆盖已扫描的绿色规则，不能冒充“全盘 Top 50”。

### 2.2 新增 `FileRecord`

P1.0 已实现字段：

~~~python
@dataclass
class FileRecord:
    record_id: int          # 索引内稳定 ID
    scan_id: str
    root_id: str            # 规则扫描根
    rule_id: str            # 命中规则；未知为空
    category_id: str
    path: str
    size: int
    mtime_ns: int
    tier: str               # red / yellow / green / unknown
    status: str             # 见下表
    reason_code: str        # 机器可读原因
    reason_text: str        # 给人看的中文原因
    depth: int
    is_reparse: bool = False
    is_dir: bool = False    # 目录树行；文件行为 False
~~~

状态枚举，不要再用一个 `skipped` 混在一起：

| status | 含义 | 可删除 |
|---|---|---|
| `candidate` | 绿色规则命中，P1 有资格进入软删除流程 | P1 阶段由独立确认决定 |
| `protected_red` | 禁碰区 | false |
| `protected_yellow` | 谨慎区，需逐项确认 | false |
| `unknown` | 未命中规则 | false，默认保护 |
| `skipped_denied` | 权限拒绝 | false |
| `skipped_reparse` | 路径本身或祖先穿越 reparse point | false |
| `skipped_truncated` | 达到文件数/时间/深度上限 | false |
| `error` | stat/读取错误 | false |

硬规则：

- `unknown` / `protected_red` / `protected_yellow` 的 `deletable` 永远为 false。
- `candidate` 只可能来自 `tier=green` 且规则 `p0_actionable=true` 且 `deletable=true`。
- `status` 与 `tier` 不能互相推导；必须由分类器一次性写入，避免 UI 猜测。

### 2.3 `ScanReport` v2

P1.0 顶层结构（节选）：

~~~json
{
  "schema": "cleantool.scan.v2",
  "scan_id": "20261123-214500-abc123",
  "rules_version": "p1.0-catalog-1",
  "mode": "candidate",
  "status": "complete",
  "coverage": "partial",
  "deleted_anything": false,
  "started_at": "...",
  "finished_at": "...",
  "drive": {},
  "totals": {},
  "facets": {
    "tier": {"red": 0, "yellow": 0, "green": 0, "unknown": 0},
    "status": {"candidate": 0, "skipped_denied": 0, "...": 0}
  },
  "categories": [],
  "index": {
    "kind": "sqlite",
    "path": "%LOCALAPPDATA%\\CleanTool\\index\\<scan_id>.sqlite",
    "file_rows": 0,
    "complete": false
  },
  "top": {
    "candidates": [],
    "occupancy": []
  }
}
~~~

不把全部文件行塞进单个 JSON：

- 大扫描可能几十万到几百万行，JSON 会爆内存、难分页。
- 报告 JSON 只放汇总、facets、索引位置。
- 文件列表通过 API 分页读取，或 CLI `files --scan-id ...` 读取。
- 索引文件放本机临时/缓存目录，P1 提供“删除索引”入口；索引本身不是用户数据。

## 3. 本地接口：给 Web 前端也留路

如果 P1 做 Web 前端，不要让浏览器直接读 `file://`；用本地 HTTP：

~~~text
GET  /api/v1/meta
GET  /api/v1/rules?tier=green
GET  /api/v1/rules/{rule_id}
POST /api/v1/scans                  {include_yellow, max_seconds}
GET  /api/v1/scans/{scan_id}
GET  /api/v1/scans/{scan_id}/summary
GET  /api/v1/scans/{scan_id}/files?tier=green&status=candidate&offset=0&limit=200
GET  /api/v1/scans/{scan_id}/files?tier=yellow&rule_id=...&offset=0&limit=200
GET  /api/v1/scans/{scan_id}/top?limit=50&scope=candidates|volume
GET  /api/v1/scans/{scan_id}/tree?parent=...&depth=1
GET  /api/v1/classify?path=...
POST /api/v1/rules/reload
~~~

约束：

- 只绑定 `127.0.0.1`，随机端口。
- 每次启动生成短期 token，前端通过 header 或同源页面注入，不接受跨站请求。
- 不使用 `Access-Control-Allow-Origin: *`。
- 只读接口不提供 delete/move/clean；`POST /scans` 只是启动只读扫描。
- `path` 查询也要走 P0 的规范化与 fail-closed 判定，不能信任前端传来的字符串。
- 服务端必须限制分页 `limit`、请求体大小和并发扫描数。

如果 P1 不做 Web，只保留 CLI JSON 也成立；但 Tkinter 也应改为消费 `ScanService` 的同一份数据，不再自己拼界面逻辑。

## 4. 标签过滤：实时列表怎么做

用户点击“绿色/黄色/红色/未知”时，前端不应该自己从 200 个样本里猜完整列表。

推荐：

1. 点击标签 → 请求 `/files?tier=...&status=...&offset=0&limit=200`。
2. 返回：

~~~json
{
  "total": 8510,
  "offset": 0,
  "limit": 200,
  "facets": {"status": {"candidate": 8300, "skipped_denied": 13}},
  "items": [
    {
      "path": "C:\\Windows\\Temp\\x.tmp",
      "size": 123,
      "tier": "green",
      "status": "candidate",
      "rule_id": "green.temp.windows",
      "reason_text": "Windows 临时目录"
    }
  ]
}
~~~

3. 切换标签只换查询条件，不重新扫描；扫描结果缓存在 `scan_id` 下。
4. 排序、搜索、按规则过滤都在服务端做；前端只渲染当前页。
5. 小规模（几千行）可以前端一次拉完；大规模必须服务端分页。

这既满足“实时过滤”，又不会把“样本 200”冒充成完整列表。

## 5. 规则库 JSON 与热更新

### 5.1 目标

把 P0 的 Python 规则对象迁移为**版本化 JSON**，让规则可以审阅、对比、回滚，而不是改代码才能改规则。

建议目录：

~~~text
rules/
  manifest.json          # schema/version/hash/更新时间
  red.json
  yellow.json
  green.json
  operations.json
~~~

`RuleDefinition` 在 P0 `Rule` 字段基础上增加：

- `impact`：删除后的实际后果，例如“游戏首次启动会重新编译着色器”。
- `official_route`：官方清理接口；没有则为空。
- `version` / `updated_at`：规则自身版本。
- `notes`：审计备注，不参与匹配。
- `source` / `confidence` 保留。

> P1.1 实现校正：没有扩展 `Rule` 字段，仍使用 P0 的 `Rule` 契约（含 `official_route`、`source`、`confidence`、`excludes`）；没有逐条 `impact/version/updated_at/notes`。版本放在 manifest 级，避免 JSON 与 P0 模型分叉。解释仍由 `explain` / `why` 提供。

### 5.2 热更新必须 fail-closed

规则热更新不能变成“绕过红灯”的入口。加载器必须：

1. 校验 JSON Schema、字段类型、ID 唯一、pattern 绝对路径或允许的 glob。
2. 强制 P0 不变量：
   - 红区不可删除、不可 auto_select；
   - 黄色不可 P0 actionable；
   - 绿色必须 p0_actionable=true、deletable=true、auto_select=true；
   - 绿色整体落在红区下 → 拒绝；
   - 红区锚点被删除或降级 → 拒绝整个包。
3. 先写临时文件 → fsync → 原子替换；加载失败保留 last-known-good。
4. 每次加载计算 sha256；API 返回 `rules_version` 和 `rules_hash`。
5. 默认显式 reload；如果做文件监听，也要 debounce，并且**不允许在扫描进行中静默切换规则**。
6. 前端显示当前规则版本；加载失败显示“仍在使用上一版”，不能假装成功。

P1.1 实现补充：

- 内置红 66、黄 20、绿 89 的 `id + pattern + match` 都是不可变锚点；删除、改名、改 pattern、改 match 都拒绝整个包；
- 新增绿色必须落在内置绿色 subtree 根之下，且不得整体落在红区；
- 黄区也纳入锚点，防止“删掉黄规则 → 同一路径降级为绿”的静默降级；
- 扫描进行中 reload 返回 `SCAN_IN_PROGRESS`，失败返回 `INVALID_RULES`，旧快照保持不变。

P1 如果仍不删除，热更新只影响展示与分类；P2 接删除后，这条 fail-closed 规则必须先于删除执行。

## 6. 规则面板：验证“解释引擎”

已有 Tkinter 规则库页签可继续用，但 P1 要补“解释”字段并让 Web/桌面共用：

每条规则展示：

- 规则 ID、tier、category、匹配模式、当前是否 P0 actionable；
- `explain`：这条规则为什么存在；
- `why`：为什么这个路径可以/不可以清理；
- `impact`：删除后会发生什么；
- `official_route`：是否只能走 DISM/Windows Update/包管理器；
- 命中的类别数、文件数、字节数；
- 来源、置信度、规则版本。

这正好验证“解释引擎”不是只给一个红色标签，而是能说清“微信文件是红色，因为它包含聊天记录，不属于缓存”。

## 7. 大文件 Top 视图：不要偷换概念

### 7.1 当前 P0 的 Top 是什么

P0 报告里的“最大的 12 个文件”只是**已扫描绿色规则范围内**的 Top，不是全盘 Top。不能把它改个标题就叫“全盘占用 Top 50”。

### 7.2 P1 建议拆成两个视图

| 视图 | 范围 | 用途 | 可删除 |
|---|---|---|---|
| 可清理候选 Top | 绿色规则扫描根 | 找最值得清理的缓存 | 仅 P1 确认后软删除 |
| 全盘占用 Top | 可选的全卷只读索引 | 让用户知道“微信 20G、系统 30G” | 永远 false |

“全盘占用 Top”需要独立扫描器：

- 只读 `os.scandir`，不读文件内容，不跟随 reparse；
- 记录文件大小、目录聚合大小、denied、truncated；
- 用 SQLite 存索引，支持按大小排序、目录树展开；
- 大目录树分页/懒加载，不一次返回全部节点；
- 跳过/标记系统对象，但**仍然展示其占用**，绝不提供删除入口；
- 可选、可取消、有进度；默认不跑，避免每次启动扫全盘。

目录树返回形如：

~~~json
{
  "path": "C:\\Users\\13639\\Documents\\Tencent Files",
  "size": 21474836480,
  "tier": "red",
  "deletable": false,
  "reason": "聊天数据，禁碰区",
  "children": [
    {"path": "...", "size": 123, "tier": "unknown", "deletable": false}
  ]
}
~~~

关键语义：**Top 视图是“观察”，不是“清理候选”**。红色微信目录可以出现在 Top 里，但必须带“禁碰区/不可删除”标签，不能因为“用户看到了”就变成可勾选。

## 8. P1 实施顺序（建议）

### P1.0 契约与索引（已实现，只读）

- 已新增 `FileRecord` / `ScanIndex` / `ScanReport v2`；
- 扫描器逐文件写入索引，保留 status/reason；
- CLI 增加 `files` 分页命令，保留 `--json` 汇总；
- 测试：过滤、分页、status、denied、reparse、truncated、零删除。

### P1.1 规则 JSON（已实现，只读）

- 已生成 `rules/manifest.json` + `red/yellow/green/operations.json`；
- 已加 manifest/rules/operations 三个 schema、`rules_hash`、counts；
- loader 做 schema、类型、语义、红/黄/绿锚点、绿色安全根、hash 校验；
- 默认加载失败不回退，reload 失败保留 last-known-good；
- 测试：非法包拒绝、缺/改红黄绿锚点、绿色越界、hash 不匹配、LKG、扫描元数据。
- 详情见 [docs/P1_1_IMPLEMENTATION.md](P1_1_IMPLEMENTATION.md)。

### P1.2 UI 适配层（已实现，只读）

- 已完成 headless `ScanService`：纯数据、不 import tkinter；P1.2 时无删除/隔离方法，P1.4a 只增加显式单文件隔离/恢复，P1.4b 增加受 manifest 约束的单条 purge；
- Tkinter 已改为只消费 service/索引，标签过滤只查索引，不重新扫描；
- 已接启动 last-good 缓存、200ms 轮询、错误可见、扫描中热更新拒绝提示；
- Web 决策推迟到 P2 公测评审；触发条件见 README/架构文档；当前不建 HTTP 适配器。
- 详情见 [docs/P1_2_IMPLEMENTATION.md](P1_2_IMPLEMENTATION.md)。

### P1.3 Top / 目录树（已实现，只读）

- 候选 Top 50 继续由候选索引提供；
- 全盘占用 Top 使用单独的有界 Top（默认 1000，UI 取 50），只写 `DirRecord + TopFile`，不写逐文件表；
- 目录树按 `tree?parent=...&depth=1` 单层懒加载，展开时才查下一层；
- 红色目录可出现在树与 Top 中，但固定 `deletable=false`，UI 标“禁碰区/不可删除”；
- 全程仅观察，不提供从 Top/目录树删除的入口。
- 详情见 [docs/P1_3_IMPLEMENTATION.md](P1_3_IMPLEMENTATION.md)。

### P1.4a 隔离区与恢复（已实现，只移动不删除；P1.4b 在其上增加 purge）

- 同盘 `MoveFileExW(flags=0)`，绝不用 `COPY_ALLOWED`，跨卷直接拒绝；
- intent-first：先写 `pending` manifest（tmp + fsync + `os.replace`），再移动，再校验，最后写 `quarantined`；
- 只接受用户显式指定的单个绿色文件：普通文件、非 reparse、`deletable`、规则 `p0_actionable`、位于授权扫描根、同卷；
- 隔离根必须是 `unknown`、非 reparse、与源同卷；`ScanService.classify()` 对隔离区内路径强制红色；
- 启动/手动只读对账；pending、双存在、孤儿只标 `needs_review`，不删除、不自动修复；
- 恢复不覆盖，同名冲突改为 `.restored-YYYYMMDD-HHMMSS`；
- GUI 不提供隔离/删除按钮，隔离/恢复只在 CLI，默认 dry-run；
- P1.4a **不做** purge、保留期、压缩、计划任务或“到期释放”，隔离本身不释放空间；
- 详情见 [docs/P1_4_IMPLEMENTATION.md](P1_4_IMPLEMENTATION.md)。

### P1.4b 单条显式永久释放（已实现；无调度器；批量见 P1.5）

P1.4b 第一次引入“永久删除”，但范围被限制为**单条、显式、默认 dry-run**。实现与验证见 [docs/P1_4_IMPLEMENTATION.md](P1_4_IMPLEMENTATION.md)。

#### 1. Manifest v1.1：记录隔离时的规则版本（已实现）

- `quarantine_file()` 从分类时的**同一个** `RuleSnapshot` 取 `rules_version` / `rules_hash`，与 `tool_version` 一起写入 manifest 顶层；不会先分类再补读规则。
- writer 写 `cleantool.quarantine.v1.1`；reader 同时接受 v1 与 v1.1，旧批次继续可读。
- v1.1 schema 把三个审计字段设为可选；旧 v1 缺失时结果标 `rules_known=false` / `rules_unknown`，不伪造、不按当前规则回填。
- 对旧 v1 批次执行 purge 成功后，writer 升为 v1.1，但 `rules_version/rules_hash/tool_version` 只补空串，不编造历史规则。
- 已知限制：旧 v1 批次在被 reconcile/restore/abort 写回时也会升级为 v1.1，仍保留空规则字段；这是格式升级，不是审计回填。

#### 2. `aborted` 状态：把“可证明未受影响”与“疑难”分开（已实现）

- `pending + 源文件存在 + 隔离文件不存在` → `aborted`：移动尚未发生，原文件可证明仍在。
- `confirm_aborted(entry_id, apply=False)` 只接受 `aborted`；再次确认隔离文件不存在且源文件存在，`--apply` 才写 `confirmed_at`。它不 purge、不删除清单、不移动文件。
- `pending + 隔离文件存在 + 源不存在` 且 size/mtime/sha256 全部匹配 → 自动升级 `quarantined`（正面证据强于 pending 记录）；校验失败仍为 `needs_review`。
- `needs_review` 保留真正疑难：双存在、双缺失、哈希/size/mtime 不一致、manifest 损坏；`purged/restored` 是终态，对账不迁移。

#### 3. 删除原语的唯一解禁位置（已实现）

- 全包只有 `cleantool/purge.py` 允许 `os.remove(`；其他 `cleantool/*.py` 继续禁止 `os.remove / os.unlink / shutil.rmtree / send2trash / SHFileOperation / DeleteFileW / RemoveDirectoryW`。
- `test_no_deletion_primitives_in_package` 使用“仅 purge.py 白名单”；新增反向测试断言 purge.py 恰好一次删除调用，且全包其他模块没有 `os.remove(`。
- purge API 固定为 `purge_entry(entry_id, *, apply=False)`，**签名没有 path 参数**；目标只能从校验通过的 manifest entry 读取，孤儿/`.tmp-*` 无法到达删除入口。
- 删除前调用 `_assert_purge_target` 两次：入口一次、紧贴 `os.remove` 再一次。每次重新证明批次在隔离区内、批次是隔离区直接子目录、entry 状态为 `quarantined`、目标在批次内且直接父项、普通文件、非 reparse、原路径未重新出现；第二次还校验 size/mtime/sha256。
- 不实现“空批次 `RemoveDirectoryW`”：manifest 永远是批次文件，批次目录不递归删除；该条不在 P1.4b/P1.5 范围，留待未来单独设计。

#### 4. 逐条执行、先校验后删除（已实现）

- P1.4b 单条命令只处理一个 entry；P1.5 增加显式批量循环，但每次循环仍调用 P1.4b 的单条服务，单条失败不影响其他条目。
- 保留期未到或 `moved_at` 未知 → `RETENTION_NOT_DUE`，不进入删除路径；保留期不是删除依据，到期仍需显式 `--apply`。
- 删除前最后校验：文件存在、size/mtime 与 manifest 一致、`sha256` 与 manifest 一致；不一致 → `rejected` 或 `needs_review`，绝不删除。
- 恢复前也先跑 `verify_entry_file`（size/mtime/sha256），失败拒绝恢复且隔离文件保持原位；移动后再次比对目标 sha256。
- `deleted_anything=true` 只出现在 purge 成功或“已删除但清单写失败”的 needs_review 结果中；隔离、恢复、list、summary、reconcile 继续固定 false。
- 审计结果带出 entry、batch_id、rules_version/rules_hash（旧批次为空并标 `rules_known=false`）、校验结果与时间；日志不含文件内容。

#### 5. 保留期与“自动释放”文案（已实现为派生值）

- `purge_after_utc = moved_at + retention_days`（默认 3 天）是派生显示，不写入 manifest，也不是定时器。
- `list_entries` 返回 `purge_after_utc / purge_due / can_purge`；summary 返回 `purge_due / can_purge / bytes_released / bytes_on_disk / rules_unknown / aborted_unconfirmed`。
- 没有计划任务；进程不运行时不会发生任何释放。只有真实调度器落地并通过失败可见性测试后，文案才允许出现“到期自动释放”。
- 四个数字闭环：可清理候选（扫描）、已隔离未释放（`bytes_quarantined`）、隔离区实际占用（`bytes_on_disk`）、已真正释放（`bytes_released`）。

### P1.5 显式批量与只读隔离仪表盘（已实现）

P1.5 增加“批量层”，但不新增删除路径。实现与验证见 [docs/P1_5_IMPLEMENTATION.md](P1_5_IMPLEMENTATION.md)。

#### 1. 只接收显式清单

- 批量隔离只接受路径列表；批量恢复/释放只接受 `entry_id` 列表。
- 不提供 `--all`、按状态筛选、目录遍历、通配展开或“扫描结果全选”。
- 空清单与超过 `MAX_BATCH_ITEMS=100` 的清单在任何单条调用前整批拒绝。
- 去重保序；隔离路径用规范化 + `normcase`，恢复/释放用去空白 `entry_id`；结果保留 `requested/unique/duplicates_removed`。

#### 2. 逐条委托，不复制校验逻辑

- `BatchService.quarantine_paths()` 逐条调用 `QuarantineService.quarantine_file()`。
- `BatchService.restore_entries()` 逐条调用 `QuarantineService.restore()`。
- `BatchService.purge_entries()` 逐条调用 `PurgeService.purge_entry()`，仍只收 `entry_id`。
- 单条异常被捕获为该条 `status=error`、`code=BATCH_ITEM_INTERNAL`，批次继续；没有事务回滚，可能以 `partial` 结束。
- `cleantool/batch.py` 不包含删除/移动/复制原语；删除原语仍只在 `cleantool/purge.py`。

#### 3. 批次结果与状态

- 结果 schema：`cleantool.batch.result.v1`；顶层 15 字段，`items` 每条保留底层 result 并附加 `item_index` 与 `input`。
- 批次状态：dry-run 全计划 `planned`；apply 全成功 `completed`；全拒绝 `rejected`；全失败/异常 `failed`；混合或全 `needs_review` `partial`；扫描中整批 `busy`；批次级内部异常 `error`。
- `deleted_anything=true` 只可能出现在 `kind=purge`；隔离/恢复固定 false，`bytes_released=0`。
- `summary` 13 个非负整数：`total/planned/succeeded/rejected/failed/needs_review/errors/requested_bytes/bytes_planned/bytes_moved/bytes_restored/bytes_released/rules_unknown`。

#### 4. 单槽与 CLI

- `ScanService` 的三个批量入口先检查 `ScanCoordinator.busy`；忙碌时整批拒绝 `SCAN_IN_PROGRESS`，不执行半批、不排队。
- CLI：`quarantine-batch` / `quarantine-restore-batch` / `quarantine-purge-batch`；`--path` 或 `--entry` 可重复，也可 `--from-file`（UTF-8，一行一个，上限 1 MiB）。
- 默认 dry-run，`--apply` 才移动/恢复/删除；退出码 0 仅 `planned/completed`。
- 真实 smoke 暴露并修复了 CLI 工厂 bug：曾把规则列表当 `RuleService` 传给 `QuarantineService`，导致 `AttributeError`；现有不 mock 工厂的回归测试。

#### 5. P1.5 阶段的 GUI 只读仪表盘

- 新增“隔离仪表盘”页签，共 8 个页签；四张数字卡分开显示可清理候选、已隔离未释放、隔离区实际占用、已真正释放。
- 只读 entry 表最多渲染 500 条；P1.5 阶段只有“刷新隔离摘要”按钮，没有隔离、恢复或释放按钮。P2 起 GUI 通过 ScanService/P2CleanupService 增加清理、回档和显式释放，仍无任意路径输入。
- 页签切换才加载全量清单，避免 200ms 轮询反复读取全部 entry。
- 仍无计划任务/调度器；“到期可释放”只是门槛，不会自动 purge。

## 9. 验收标准

> P1.0/P1.1/P1.2/P1.3/P1.4a/P1.4b/P1.5 已完成：JSON Schema、逐文件 status/reason、红/黄/未知 `deletable=false`、规则包 fail-closed、锚点保护、UI 只消费 ScanService、启动缓存、全盘只读占用 Top 与单层目录树、同盘隔离/恢复与只读对账、manifest v1.1、`aborted` 确认、单条显式 purge、显式批量与只读隔离仪表盘。扫描/隔离/恢复仍无删除；purge 是唯一不可逆入口，且只接受 entry_id。未勾选的本地 HTTP 属于 P2。

- [x] `scan v2` 有 JSON Schema；旧 `v1` 明确标注兼容策略。
- [x] 绿色/黄色标签返回的 `total` 与索引行数一致，不是样本数。
- [x] 每个跳过文件有 `status + reason_code + reason_text`。
- [x] 红色/黄色/未知行 `deletable=false`，API 不提供删除路由。
- [x] 规则 JSON 加载失败不会替换当前规则；红/黄/绿锚点不能被热更新移除。
- [x] 规则面板能显示 explain/why/official_route；`impact` 字段尚未进入 Rule 模型，留 P2 文案阶段。
- [x] Top 视图明确区分 candidates 与 occupancy；观察型 Top 不可删除。
- [ ] 本地 HTTP 只绑定 loopback，有 token，无通配 CORS。
- [x] 全卷扫描可取消、有进度、denied/truncated 可见。
- [x] 所有新增路径仍遵守 P0 的 fail-closed 与未知保护。
- [x] 隔离只接受显式单文件、绿色、可操作、授权根、同卷；红/黄/未知/目录/reparse/跨卷全部拒绝。
- [x] 隔离 intent-first：pending -> move -> verify -> quarantined；失败/崩溃/孤儿标 `needs_review`，不删除。
- [x] 恢复不覆盖同名文件；冲突名带时间戳；恢复不按当前规则重新分类。
- [x] 隔离/恢复结果 `deleted_anything=false`；GUI 无隔离/删除入口。
- [x] `ScanService.classify()` 将隔离区内部路径强制判红，隔离区不会被当作绿色候选。
- [x] P1.4b manifest v1.1 记录 `rules_version/rules_hash/tool_version`；旧 v1 可读并标 `rules_unknown`，不伪造。
- [x] P1.4b `aborted`：pending+源在+隔离文件不在可确认未受影响；双存在/双缺失/校验失败仍为 `needs_review`。
- [x] P1.4b purge API 只收 `entry_id`，无 path 参数；删除原语只在 `purge.py`，入口与删除前各一次硬断言。
- [x] P1.4b purge 默认 dry-run；保留期未到/状态不符/size/mtime/sha256 不一致/原路径重现全部拒绝，mock 证明未调用删除。
- [x] P1.4b `purged`/`restored` 终态；`bytes_released` 只由成功 purge 增加，`deleted_anything=true` 只属于 purge 成功。
- [x] P1.4b 单条命令无批量；P1.5 的批量只接收显式清单，逐条委托单条服务，单条失败不影响其他条目。
- [x] P1.5 批量空清单/超 100 项在任何单条调用前整批拒绝；去重保序；每条保留底层 result + `item_index/input`。
- [x] P1.5 `batch.result.v1`：批次状态枚举、summary 13 字段、`deleted_anything=true` 仅 `kind=purge`、隔离/恢复固定 false。
- [x] P1.5 批量 purge 不绕过保留期、`quarantined` 状态、批次内路径、普通文件/非 reparse、size/mtime/sha256；删除原语仍只在 `purge.py`。
- [x] P1.5 扫描 busy 时整批拒绝，不执行半批、不排队。
- [x] P1.5 GUI 当时只有只读隔离仪表盘，没有隔离/恢复/释放按钮；P2 起改为经 service 操作，仍无任意路径/强制删除。
- [x] P1.5 无计划任务/自动释放；保留期只是派生显示门槛。

## 10. P1 只读扫描执行规格（定稿补充）

> 状态：P1.0–P1.5 已按本节落地（隔离/恢复只移动；purge 只做显式永久释放，单条或显式批量）。10.2 单槽协调、10.3 取消/进度/staging 发布、10.1 启动缓存、10.5 热更新拒绝提示、10.7 缓存读写、10.4 `DirRecord` 祖先传播、10.6 全盘只读索引均已实现。以下约束优先于实现细节，不得为了“跑得快”绕过。

### 10.1 启动分层与 2 秒预算

启动顺序固定为：

~~~text
读 last_good 缓存
  ├─ 有完整缓存：立即显示“上次扫描于 X 分钟前” + 四区摘要
  └─ 无缓存：显示骨架/“首次扫描中”，不显示假的 0
        ↓
后台启动 candidate 扫描（只碰绿色白名单）
        ↓
2 秒内完成 → 原子发布 + 更新缓存
2 秒未完成 → 继续显示上次完整结果，标“正在更新”，可取消
        ↓
完成才替换；取消/超时/崩溃都不发布半份
~~~

- “2 秒”是 **UI 等待预算**，不是扫描正确性预算；到 2 秒只停止阻塞界面。
- 推荐让候选扫描在后台继续到完成；如果选择硬停，必须取消并丢弃本次结果，保留上次完整结果。
- 没有上次完整结果时，显示“首次扫描中（已用 X 秒）”，不显示 0 B / 0 文件。
- 自动扫描只允许 `candidate` 范围；全盘索引永远在用户按钮后面。
- 全盘按钮文案固定包含：“只读统计，不修改任何文件，不请求管理员权限”。
- 禁止默认后台静默全盘索引；将来若增加，必须由用户显式开启，配置缺失/损坏按关闭处理（fail-closed）。

缓存只存摘要，不存全量文件路径：

- `scan_id`、`scanned_at`、`duration_ms`；
- 四区 `bytes/files`、`denied_dirs`、`coverage`；
- `rules_version`、`rules_hash`、`schema_version`、`tool_version`；
- `scanned_roots`（规范化、排序后的扫描根列表）；
- `mode`（candidate / occupancy）；
- `complete=true` 才可展示。

### 10.2 扫描槽位单例与状态机

所有扫描入口（启动候选扫描、手动候选扫描、手动全盘索引）必须经过同一个 `ScanCoordinator`：

- 单扫描槽，不并发、不静默排队；
- 对外状态：`idle` / `running` / `cancelling`；
- 单次扫描状态：`complete` / `cancelled` / `timeout` / `partial` / `error`；
- 扫描进行中，全盘索引按钮显示“扫描进行中（候选扫描）…”并禁用；
- 用户取消后，等清理完成回到 `idle` 才允许下一次扫描；
- 忙碌时新请求返回 `BUSY`，不自动重试、不排队。

`RuleService` 与全盘索引必须复用同一个状态锁，不得另开一套并发控制。锁只保护状态迁移和规则快照，不在整个扫描期间持有：

1. 加锁，确认 `idle`；
2. 原子快照 `rules_version/rules_hash`，置 `running`；
3. 释放锁，启动 worker；
4. 热更新用非阻塞方式检查同一状态，`running` 时拒绝；
5. 扫描结束加锁，置回 `idle`。

> 实现校正：`cleantool/service.py` 的 `ScanCoordinator` 已按上述单槽设计实现；`RuleService.reload()` 在 `running` / `cancelling` 时返回 `ReloadResult(status="rejected", code="SCAN_IN_PROGRESS", active_version, scan_id)`，不排队、不改变当前扫描的规则快照。

### 10.3 取消、进度与 UI 节流

- 用 `threading.Event` 做协作式取消；
- 每个目录边界检查一次，文件循环每 N 个再检查一次，并加时间上限（例如 100ms）；
- 取消后关闭 `scandir` 迭代器，停止写入；
- 扫描写入 staging 表，完成后再原子切换 `current_scan`；
- 取消/异常时丢弃 staging，绝不发布半份；
- 取消后清点：“已扫描 N 个目录 / M 个文件，用时 X 秒；本次结果未采用”。

进度与取消检查必须分开：

- worker 只更新内存计数器/不可变 `ProgressSnapshot`，不直接调用 Tk；
- UI 固定间隔（如 200ms）通过 `after` 拉取一次目录数、文件数、当前路径、耗时、denied；
- 取消检查频率不得与 UI 刷新频率绑定；
- 不允许逐文件刷 UI 或逐文件写日志。

### 10.4 `DirRecord` 完整性沿祖先链传播

`DirRecord` 至少包含：

- `complete: bool`；
- `denied_self`、`denied_descendants`；
- `truncated_self`、`truncated_descendants`；
- `reparse_descendants`；
- `recursive_allocated`（已知部分）。

聚合规则：

- 目录自身拒绝访问，`complete=false`；
- 任一子目录 `complete=false`，所有祖先 `complete=false`；
- 任一子目录有 denied/truncated/reparse 跳过，祖先的 `denied_descendants` / `truncated_descendants` / `reparse_descendants` 逐级累加；
- `complete=false` 时，大小只能显示为“≥ X”，不能显示精确值；
- `C:\Users` 下有一个 denied 子目录，`C:\Users` 和 `C:\` 都必须标记不完整。

验收测试必须包含嵌套 denied、文件 denied、reparse 跳过三种情况，并断言祖先链全部降级。

### 10.5 规则热更新拒绝必须可见

扫描期间热更新被拒绝是正确行为，但不能静默：

- `RuleService.reload()` 返回 `ReloadResult`：`status=rejected`、`code=SCAN_IN_PROGRESS`、`active_version`、`scan_id`；
- 状态栏明确显示：“规则更新已拒绝：扫描进行中，仍在使用版本 X”；
- 写一条拒绝日志（时间、scan_id、规则版本、原因）；
- 扫描结束后提供“重新加载规则”，不自动重试；
- 拒绝期间不得改变当前扫描的规则快照。

### 10.6 全盘索引的边界

- 全盘索引只写 `DirRecord` 和全局 `TopFile` 有界堆（例如 Top 1000，UI 取前 50）；
- **不写 `FileRecord`**，不保留逐文件明细；
- 目录聚合批量写 SQLite，内存只保留当前目录栈和 Top 堆；
- 红色目录可以遍历元数据做聚合，但不读内容、`deletable=false`；
- 拒绝访问计入 `denied_dirs`，UI 显示“N 个目录无权限访问”，相关大小标“≥”；
- `coverage=partial` 时标题必须是“已索引占用 Top”，不能写“全盘完整占用”；
- 不承诺任意目录展开文件明细；目录树只展开子目录聚合，文件 Top 是全局的。后续要目录内文件明细，单独再扫该目录；
- MFT 直读（WizTree/Everything 路线）属于 P6 增强，需要管理员权限，P1 不碰。

### 10.7 缓存失效与原子写

缓存读取顺序：

1. JSON 解析失败 → 丢弃；
2. `schema_version` 不认识 → 丢弃；
3. `tool_version` 不一致 → P1 建议直接丢弃（扫描口径可能变化）；
4. `complete != true` → 丢弃；
5. `rules_version/rules_hash` 不一致 → 保留但标注“结果基于旧规则”；
6. `scanned_roots` 不一致 → 保留但标注“结果基于旧扫描范围”；
7. `mode` 不一致 → 不混用，按独立缓存处理。

写入使用“同目录临时文件 + `os.replace`”，任何时刻旧目标缓存保持完整，失败不会发布半份。写入失败可能留下 `.tmp-*` 诊断文件；P1.2 不引入删除原语去清理它，诊断后可手动删除。候选缓存与全盘缓存分开存放，不互相覆盖。

### 10.8 P1 验收补充

- [x] 冷启动有完整缓存时先出数字，不阻塞。
- [x] 无缓存时不显示假的 0。
- [x] 2 秒预算内未完成，不发布半份结果。
- [x] 取消后 partial 不可见，有扫描清点，上次完整结果保留。
- [x] 扫描进行中全盘索引按钮禁用，不排队、不并发（候选与全盘共用同一单槽）。
- [x] 扫描中热更新拒绝有状态栏提示和日志。
- [x] 任一 denied/truncated/reparse 子项使所有祖先 `complete=false`，UI 显示“≥”。
- [x] 全盘索引不产生逐文件表，内存有界（目录栈 + Top 堆）。
- [x] 无管理员权限时 denied 数量可见，不静默归零。
- [x] 缓存校验 `schema_version/tool_version/rules_hash/scanned_roots/mode`，旧规则/旧范围有标识。
- [x] 默认无后台全盘扫描；配置缺失按关闭处理。
- [x] P1.0 只读阶段零写、零删除，`deleted_anything=false`。
