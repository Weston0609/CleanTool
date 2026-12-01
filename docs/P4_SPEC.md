# P4 规格：容量水位与卸载安全

- 状态：**规格已定（2026-11-30），源码实现中**
- 日期：2026-11-30
- 范围：只做“读数与记录”——容量水位只读报告、清理前后快照、卸载前后快照对比；**不删除、不移动、不提权、不建还原点**
- 前置：P0–P3.3 已冻结进 1.5.5 内部候选；P3.2.3 已明确 Windows Update 下载缓存与 Windows.old 不进本工具（无经本项目验证的官方 CLI/API）

---

## 1. 为什么 P4 只做“读数”

P0–P3.3 已经把“删什么、怎么删、能不能回档”框死了。剩下的真实风险是**判断错**：

- 用户以为空间不够，其实是隔离区里 3 天内的副本在占地方；
- 用户清完一轮，可用空间反而变小（系统在后台重建缓存、Windows 更新在同时下载）；
- 用户卸载一个软件前后，没有基线，无法判断“到底释放了多少”“有没有残留”。

这些都不需要新的删除原语，只需要**可复核的读数**。因此 P4 的硬边界是：

1. 没有 `os.remove` / `os.unlink` / `shutil.rmtree` / `DeleteFileW` / `RemoveDirectoryW` / `MoveFileExW`；
2. 不启动任何外部进程，不请求管理员权限；
3. `deleted_anything` 恒为 `false`；
4. 结果不进入四个隔离数字，也不改变隔离区、索引与规则。

---

## 2. 容量水位

### 2.1 盘符来源

与 P3.1/P3.2.3 一致：用 `GetWindowsDirectoryW` 推导系统盘根，不信任 `%SystemDrive%`。非 Windows 平台直接返回 `NOT_WINDOWS`。

### 2.2 阈值

| 状态 | 条件 | 文案 |
|---|---|---|
| `critical` 危急 | `free < max(2 GiB, 5% × total)` | 可用空间已低于危急线，先做只读扫描与官方维护，再考虑卸载 |
| `low` 偏低 | `free < max(5 GiB, 10% × total)` | 可用空间偏低，建议先只读扫描，确认哪些是缓存、哪些是回档副本 |
| `healthy` 健康 | 其余 | 可用空间充足 |

- 阈值为常量，不读注册表、不接受用户输入；后续如需可配置，走独立规格。
- `used_ratio = 1 - free / total`；`total` 与 `free` 都来自一次 `shutil.disk_usage`，同一时刻。
- 读数失败（`OSError`）返回 `status=unknown`、`free_bytes=null`，并写明原因，**不伪造 0**。

### 2.3 报告字段（`p4-watermark --json`）

```json
{
  "schema": "cleantool.p4.watermark.v1",
  "taken_at": "2026-11-30T15:00:00Z",
  "tool_version": "1.6.0-p4",
  "drive": "C:\\",
  "status": "healthy",
  "total_bytes": 511000000000,
  "free_bytes": 43000000000,
  "used_bytes": 468000000000,
  "used_ratio": 0.9159,
  "free_ratio": 0.0841,
  "thresholds": {"low_bytes": 51100000000, "critical_bytes": 25550000000,
                 "low_rule": "max(5 GiB, 10% total)", "critical_rule": "max(2 GiB, 5% total)"},
  "advice": "可用空间充足。",
  "deleted_anything": false
}
```

### 2.4 快照

- 路径：`%LOCALAPPDATA%\CleanTool\p4\p4-snapshots.jsonl`（可 `--state-dir` 覆盖，测试用）。
- 每条：`schema`、`snapshot_id`、`taken_at`、`kind`（`manual` / `uninstall-begin` / `uninstall-end`）、`label`、`drive`、`status`、`total_bytes`、`free_bytes`、`used_ratio`、`tool_version`。
- 追加写 + `fsync`；写失败返回 `STATE_UNWRITABLE`，不静默丢证据。
- `p4-snapshots` 读取最近 N 条（默认 20），损坏行跳过并计数，不中断。

---

## 3. 卸载安全

卸载安全**不是**替用户卸载，也不是自动创建还原点（那需要管理员与系统保护配置，违反 P4 边界）。它只做两件事：

### 3.1 `p4-uninstall-begin --app <名称>`

1. 取一次水位读数；
2. 记录一条 `kind=uninstall-begin` 的快照，`label="uninstall:<名称>"`；
3. 返回 `snapshot_id` 与基线读数；
4. 如果已有未闭合的 `uninstall-begin`，拒绝（`UNINSTALL_ALREADY_OPEN`），避免基线被覆盖。

### 3.2 `p4-uninstall-end`

1. 找到最近一条未闭合的 `uninstall-begin`；
2. 取一次新读数；
3. 写 `kind=uninstall-end` 快照，并在报告里给出：
   - `free_before` / `free_after` / `free_delta`（**观测差，不是本工具删除量**）；
   - `waterline_before` / `waterline_after`；
   - `elapsed_seconds`；
   - `note`：如果 `free_delta <= 0`，提示“空间没有增加；先看回收站、系统还原点、Windows 更新临时文件与卸载残留，不要用数字游戏判断”；
4. 不修改任何文件；不扫描、不计划、不清隔离区。

### 3.3 与黄规则的关系

卸载后可能有“旧版本残留”（`YELLOW-OLD-APP-LOCAL` / `YELLOW-OLD-APP-ROAMING`）。P4 不提供清理入口，只在报告里提示“回到谨慎区（只读）页签查看路线”。是否开放这两条规则的入口，由 P3.4 规格单独决定。

---

## 4. CLI

| 命令 | 行为 |
|---|---|
| `p4-watermark [--json] [--state-dir PATH]` | 只读水位报告，不写快照 |
| `p4-snapshot --label TEXT [--json]` | 追加一条手动快照 |
| `p4-snapshots [--limit N] [--json]` | 列出最近快照 |
| `p4-uninstall-begin --app NAME [--json]` | 写卸载前基线 |
| `p4-uninstall-end [--json]` | 写卸载后快照并给出观测差 |

所有命令默认人类可读输出；`--json` 输出机器可读；写操作在状态目录不可写时返回 `STATE_UNWRITABLE` 而不是崩溃。

---

## 5. GUI

- 状态栏右侧显示：`可用 40.1 GB · 水位 健康`（每 30 秒或手动刷新；不轮询磁盘、不开线程定时器）。
- 顶部横幅：`low` 时黄色提示，`critical` 时红色提示；文案明确“只读提示，不自动清理”。
- 第 17 页签“容量水位（P4）”：当前读数、阈值、建议、快照列表、`记一条快照`、`卸载前基线`、`卸载后对比` 三个按钮；没有路径输入、没有删除按钮。
- 页签数量从 16 变 17，`test_gui_layout` / 发布文档同步更新。

---

## 6. 测试

1. 阈值边界：`free = low_bytes - 1` → `low`；`free = critical_bytes - 1` → `critical`；`free = low_bytes` → `healthy`。
2. 读数失败：注入 `OSError` → `status=unknown`、`free_bytes=None`、`deleted_anything=False`。
3. 快照往返：写入后 `p4-snapshots` 能读回；损坏行被跳过并计数。
4. 状态目录不可写 → `STATE_UNWRITABLE`，不抛异常。
5. 卸载基线：无 open 时 `begin` 成功；重复 `begin` 拒绝；`end` 无 open 时拒绝；`end` 后 `free_delta` 等于注入两次读数的差。
6. 源码级断言：`p4.py` 不含删除/移动/子进程调用；CLI 帮助里没有路径参数进命令。
7. GUI：第 17 页签存在、水位标签初始为“读取中”、三个按钮存在且禁用规则正确。


## 实现状态（2026-11-30）

- 已实现：`cleantool/p4.py`、`ScanService` 注入与方法、CLI 五个命令、GUI 第 17 页签与状态栏水位、`tests/test_p4.py` 19 条、`build/gui_smoke_160.py`。
- 与规格的差异：GUI 的“记录快照”标签固定为 `GUI`，不提供自由文本输入（避免新增输入面）；阈值缺失时页签显示“未知（读数不完整）”，不使用 `None` 格式化。
- 未做：发布包、版本号切换（当前仍 `1.5.5-p3.3`）；P4 不进入四个隔离数字的校验已由 `deleted_anything=false` 与源码测试覆盖。


## 实现状态补充（2026-11-30，卸载三选一）

- `p4-mode --set baseline|compare|report` 与 GUI P4 页签单选框：模式存 `settings.json` 的 `uninstall_mode`，默认 `compare`。
- `baseline`：`uninstall_begin` 只记基线，`uninstall_end` 仍可用但不是该模式的主路径（用户可自行结束）。
- `report`：`uninstall_end` 结果带 `report_suggested=true`，CLI 在 `--report-out` 缺失时自动写 `<数据目录>/reports/uninstall-<snapshot_id>.md`，GUI 自动写同名文件并显示路径。
