# P3.3 启动数据目录预检（1.5.2）

状态：已实现并包含在 1.5.2-p3.3 候选包（2026-11-30）；实现见 [P3_3_IMPLEMENTATION.md](P3_3_IMPLEMENTATION.md)。范围只做“启动/扫描前的数据目录可写性检查”，不改 P0 四区、不改任何清理判定、不新增删除/移动原语。1.5.2 只额外修黄色释放/恢复语义，预检代码未改。

## 1. 背景

真实 GUI 曾在扫描时抛出：

```
OperationalError: unable to open database file
```

根因是进程对 `%LOCALAPPDATA%\CleanTool\index` 无写权限（受限令牌/ACL/安全软件），不是 SQLite 查询逻辑错误。当前实现要等到第一次扫描创建 staging 数据库时才失败，用户看到的是英文异常，且无法判断是路径、权限还是磁盘问题。

## 2. 目标与非目标

### 2.1 目标

1. 在 GUI 启动时、以及每次开始扫描前，检查工具自有数据目录是否可写。
2. 不可写时 fail-closed：不启动扫描，显示具体目录和系统错误，告诉用户“从资源管理器双击启动.bat / 用普通账户运行”。
3. 不静默切换数据目录，不回退到包内或 `%TEMP%`。
4. 不修改用户文件；预检自身只创建并关闭一个临时文件。
5. 结果可被 CLI/测试复用，结构稳定。

### 2.2 非目标

- 不检查磁盘剩余空间（不是权限问题）。
- 不自动修复 ACL，不调用 `icacls`，不请求管理员权限。
- 不检查所有清理目标目录（例如浏览器缓存根）；它们由扫描器逐项 `skipped_denied` 处理。
- 不改变隔离/释放入口的现有失败语义；本增量只 gate 四个写索引的扫描入口。

## 3. 检查对象

| 名称 | 默认路径 | 用途 |
| --- | --- | --- |
| `index` | `%LOCALAPPDATA%\CleanTool\index` | 候选/P2/占用/P3.2.1 扫描的 SQLite 索引 |
| `logs` | `%LOCALAPPDATA%\CleanTool\logs`（`CLEANTOOL_LOG_DIR` 可覆盖） | 本地滚动日志 |
| `quarantine` | `%LOCALAPPDATA%\CleanTool\quarantine` | 绿色隔离区 manifest 与文件 |

`quarantine` 目录在首次隔离前通常不存在。预检允许“目标不存在但最近存在的祖先目录可写”，并在结果中记录 `will_create=true`；这不是静默切换目录，实际路径不变。

## 4. 预检算法

```text
for each (name, path):
  if path exists and is not a directory -> fail NOT_A_DIRECTORY
  target = path; while not target.exists(): target = target.parent
  if no existing ancestor -> fail NO_EXISTING_ANCESTOR
  if target not directory -> fail NOT_A_DIRECTORY
  create temp file in target, write bytes, flush, fsync, close (auto-delete)
  on OSError -> fail UNWRITABLE with "<ExceptionType>: <message>"
  else ok, record probe_path, will_create
```

- 临时文件名前缀 `.cleantool-preflight-`，内容固定 `cleantool preflight\n`。
- 使用 `tempfile.NamedTemporaryFile(delete=True)`，源码不出现 `os.remove(`/`os.unlink(`，保持 `tests/test_scanner.py` 的唯一删除原语断言。
- 每个目录的探针在 daemon 线程中运行，最多等待 `PREFLIGHT_CHECK_TIMEOUT_SECONDS=3` 秒；超时返回 `TIMEOUT`，不阻塞 GUI 启动。阻塞的 `os.open` 无法可移植地取消，超时线程被有意放弃；service 层对超时结果做粘性缓存，避免每次扫描都新建一个阻塞线程。
- 任一检查失败，整体 `ok=false`；仍返回全部检查结果，便于一次看到三个目录的状态。
- 普通失败（`UNWRITABLE`/`NOT_A_DIRECTORY` 等）每次开始扫描前重新执行，给用户修复权限后重试的机会；`TIMEOUT` 例外：同一进程内保留首次结果，需重启工具（或显式 `force=True`）才重试。

## 5. 结果结构

`schema=cleantool.preflight.v1`

```json
{
  "schema": "cleantool.preflight.v1",
  "ok": false,
  "checked_at_utc": "2026-11-30T00:00:00+00:00",
  "checks": [
    {
      "name": "index",
      "path": "C:\\Users\\u\\AppData\\Local\\CleanTool\\index",
      "exists": true,
      "will_create": false,
      "probe_path": "C:\\Users\\u\\AppData\\Local\\CleanTool\\index",
      "ok": false,
      "code": "UNWRITABLE",
      "message": "PermissionError: [Errno 13] Permission denied"
    }
  ],
  "message": "数据目录不可写：index=...（PermissionError...）",
  "deleted_anything": false
}
```

代码：`OK`、`UNWRITABLE`、`NOT_A_DIRECTORY`、`NO_EXISTING_ANCESTOR`、`TIMEOUT`、`INTERNAL`。`TIMEOUT` 的 message 为“检测超过 3 秒未返回；路径可能被安全软件、网络位置或权限过滤驱动阻塞。”

## 6. 入口 gate

以下四个方法在真正启动线程/开始清理槽前调用预检：

| 方法 | 失败返回 |
| --- | --- |
| `ScanService.start_candidate_scan` | `StartResult(status="busy", code="DATA_DIR_UNWRITABLE", message=...)` |
| `ScanService.start_occupancy_scan` | 同上 |
| `ScanService.p2_scan` | `{status:"rejected", code:"DATA_DIR_UNWRITABLE", scan_id:"", message:...}` |
| `ScanService.p321_scan` | `_p321_busy_scan("DATA_DIR_UNWRITABLE", message)` |

- 失败不创建索引、不进入 running、不改变上一次完整结果、`deleted_anything=false`。
- `ScanService` 新增可选 `logs_dir` 与 `preflight_runner` 注入；生产默认 `default_log_dir()` 与 `run_data_dir_preflight`。
- `data_dir_preflight(refresh=False, force=False)`：默认返回最近一次结果；扫描入口用 `refresh=True`；GUI 启动用 `refresh=True`。若缓存结果含 `TIMEOUT`，`refresh=True` 仍返回缓存；只有 `force=True` 才重试。
- 预检自身的异常必须转为 `INTERNAL` 结果，不能让 GUI 启动崩溃。

## 7. GUI 行为

1. `CleanToolApp.__init__` 在构建 UI 后调用 `_apply_preflight()`。
2. 失败时：
   - 禁用 `btn_rescan`、`btn_occupancy`、`p2_scan_btn`、`p321_scan_btn`；
   - 跳过 `_startup_scan` 自动扫描；
   - 横幅显示红色“数据目录不可写：index=...；logs=...”，不被缓存摘要覆盖；
   - 状态栏显示同一消息。
3. `_start_scan/_start_occupancy_scan/_start_p2_scan/_p321_start_scan` 每次先 refresh；失败直接返回，不启动后台线程。
4. `_refresh_banner` 中“数据目录不可写”优先级最高。
5. 不新增“修复权限”按钮，不提权，不提供“忽略并继续”。
6. footer 同步为“官方维护仅固定 DISM/DO · npm/pip 仅官方命令”。
7. 预检从失败恢复为成功时，重新启用 `btn_rescan`/`btn_occupancy`，并重新计算 P2/P3.2.1 策略按钮状态；不需要重启。

## 8. 测试矩阵

1. 三个目录都可写 -> `ok=true`，无失败项。
2. `index` 指向普通文件 -> `NOT_A_DIRECTORY`。
3. 目标目录不存在、祖先是临时目录 -> `ok=true`、`will_create=true`。
4. 注入 runner 返回失败 -> 四个扫描入口都拒绝，`code=DATA_DIR_UNWRITABLE`，不启动线程。
5. 扫描入口失败后 `status().busy == false`，上一次摘要不变。
6. GUI fake service：`data_dir_preflight` 返回失败时四个按钮 disabled、横幅含路径、无自动扫描。
7. 包源码扫描仍无新增删除原语。
8. 探针被阻塞时 `check_directory(timeout_seconds=0.05)` 返回 `TIMEOUT`，且调用方在 1 秒内返回。
9. service 收到 `TIMEOUT` 后连续扫描只调用一次 runner；`force=True` 才重试。
10. GUI 从失败恢复后 `btn_rescan`/`btn_occupancy` 恢复 normal。
11. 全量测试、selfcheck、包外 smoke。

## 9. 验收

- 全量测试通过；selfcheck 仍 `red=66 yellow=20 green=89 total=175 operations=6`。
- 打包模式 `启动.bat` 在正常账户下能启动；人为把 index 目录设为只读（或注入 fake runner）时显示中文错误且不扫描。
- 不改变任何 P0/P1/P2/P3 清理规则、allowlist、隔离/释放判定。
- 版本 `1.5.2-p3.3`；构建候选包后归档 1.5.1 与 1.5.0，更新 README/发布文档/SHA256。
