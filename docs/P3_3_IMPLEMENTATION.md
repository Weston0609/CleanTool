# P3.3 启动数据目录预检：实现与验证

- 版本：`cleantool 1.5.5-p3.3`
- 状态：源码已实现并通过验证；1.5.5 内部候选包构建记录见第 6 节。1.5.5 在 1.5.4 之上只修 npm/pip 未勾选确认时按钮仍可点击的交互问题；1.5.4 在 1.5.3 之上只做五模块评审修正（npm/pip 子进程环境过滤、DO 系统盘派生），预检代码未改。
- 范围：只增加启动/扫描前的数据目录可写性检查；不改 P0 四区、不改 allowlist、不改隔离/释放判定、不新增删除或移动原语

## 1. 问题

真实 GUI 曾在扫描时抛出：

```
OperationalError: unable to open database file
```

根因是进程对 `%LOCALAPPDATA%\CleanTool\index` 无写权限（受限令牌、ACL 或安全软件），不是 SQLite 查询逻辑错误。旧实现要等到第一次扫描创建 staging 数据库时才失败，用户看到英文异常，也无法判断是路径、权限还是磁盘问题。

## 2. 实现

### 2.1 `cleantool/preflight.py`

- `PREFLIGHT_SCHEMA = "cleantool.preflight.v1"`
- `PREFLIGHT_CHECK_TIMEOUT_SECONDS = 3.0`
- `_existing_probe_target(path)`：向上找到最近的已存在祖先，返回 `(target, will_create)`。
- `_probe_directory(name, path)`：目标存在但不是目录 -> `NOT_A_DIRECTORY`；没有已存在祖先 -> `NO_EXISTING_ANCESTOR`；用 `tempfile.NamedTemporaryFile(mode="wb", dir=target, prefix=".cleantool-preflight-", delete=True)` 写入固定内容、flush、`os.fsync`；`OSError` -> `UNWRITABLE`，message 为 `"<ExceptionType>: <message>"`。
- `check_directory(name, path, *, timeout_seconds=None)`：把 `_probe_directory` 放进 daemon 线程并 `join(timeout)`；超时返回 `TIMEOUT`，message 为“检测超过 3 秒未返回；路径可能被安全软件、网络位置或权限过滤驱动阻塞。”。阻塞的 `os.open` 无法可移植地取消，线程被有意放弃。
- `run_data_dir_preflight(index_dir, logs_dir, quarantine_root)`：始终检查三项，返回 `schema/ok/checked_at_utc/checks/message/deleted_anything=false`。
- 源码不出现 `os.remove(`/`os.unlink(`，继续满足 `tests/test_scanner.py` 的唯一删除原语断言。

### 2.2 `cleantool/service.py`

- `StartResult` 增加 `code`，`to_dict()` 返回 `status/scan_id/message/code`。
- `ScanService.__init__` 增加 `logs_dir`、`preflight_runner`，并缓存 `_preflight_result`。
- `data_dir_preflight(refresh=False, force=False)`：默认返回缓存；`refresh=True` 重新探测；若缓存含 `TIMEOUT`，`refresh=True` 仍返回缓存，只有 `force=True` 才重试。这样每次扫描不会重复创建阻塞线程。
- `_scan_preflight_block()` 在四个写索引入口前执行：
  - `start_candidate_scan` / `start_occupancy_scan` -> `StartResult(status="busy", code="DATA_DIR_UNWRITABLE")`
  - `p2_scan` -> `{status:"rejected", code:"DATA_DIR_UNWRITABLE", scan_id:""}`
  - `p321_scan` -> `_p321_busy_scan("DATA_DIR_UNWRITABLE", message)`
- 失败发生在任何线程/清理槽启动之前：不创建索引、不进入 running、不改变上一次完整结果、`deleted_anything=false`。

### 2.3 `cleantool/gui.py`

- 启动顺序：`_build_ui()` -> `_apply_preflight()` -> `_refresh_p2_policy()` -> `_refresh_all()`。
- 失败时禁用 `btn_rescan`、`btn_occupancy`、`p2_scan_btn`、`p321_scan_btn`，跳过自动 `_startup_scan`，横幅以红色显示具体路径与系统错误，状态栏显示同一消息。
- `_refresh_banner` 中“数据目录不可写”优先级最高，不会被缓存摘要覆盖。
- 四个扫描入口开头调用 `_scan_allowed()`，每次 refresh；失败直接返回，不启动后台线程。
- 从失败恢复为成功时，重新启用 `btn_rescan`/`btn_occupancy`，并重新计算 P2/P3.2.1 策略按钮状态，不需要重启。
- footer 同步为“扫描只读 · 无任意路径删除入口 · 清理/回档/释放需显式确认 · 官方维护仅固定 DISM/DO · npm/pip 仅官方命令 · P3”。

## 3. 结果结构

`schema=cleantool.preflight.v1`

```json
{
  "schema": "cleantool.preflight.v1",
  "ok": false,
  "checked_at_utc": "2026-11-30T00:00:00+00:00",
  "checks": [
    {
      "name": "quarantine",
      "path": "C:\\Users\\u\\AppData\\Local\\CleanTool\\quarantine",
      "exists": false,
      "will_create": true,
      "probe_path": "C:\\Users\\u\\AppData\\Local\\CleanTool",
      "ok": false,
      "code": "TIMEOUT",
      "message": "检测超过 3 秒未返回；路径可能被安全软件、网络位置或权限过滤驱动阻塞。"
    }
  ],
  "message": "数据目录不可写：quarantine=...（...）。请确认当前账户有写权限，并从资源管理器双击 启动.bat。",
  "deleted_anything": false
}
```

代码：`OK`、`UNWRITABLE`、`NOT_A_DIRECTORY`、`NO_EXISTING_ANCESTOR`、`TIMEOUT`、`INTERNAL`。

## 4. 测试

新增/修改：

- `tests/test_preflight.py`：7 个
  - 三个目录可写，quarantine 不存在时 `will_create=true` 且不创建目录；
  - 普通文件 -> `NOT_A_DIRECTORY`；
  - patch `NamedTemporaryFile` 抛 `PermissionError` -> `UNWRITABLE`；
  - patch `_probe_directory` 阻塞 0.5 秒，`timeout_seconds=0.05` -> `TIMEOUT`，调用方 1 秒内返回；
  - 四个扫描入口在 fake 失败 runner 下均 `DATA_DIR_UNWRITABLE`；
  - 正常结果缓存只调用 runner 一次，refresh 再调一次；
  - `TIMEOUT` 结果粘性：连续两次 `start_candidate_scan` 只调用一次 runner，`force=True` 才重试。
- `tests/test_gui_preflight.py`：2 个
  - 失败时四个按钮 disabled、状态栏含“数据目录不可写”、横幅含 `index=` 且背景 `#FEE2E2`；
  - 恢复后 `btn_rescan`/`btn_occupancy` 恢复 normal。
- `tests/test_scan_service.py`、`tests/test_service.py`：构造 `ScanService` 时补 `quarantine_root` 到临时目录，避免测试环境探测真实 `%LOCALAPPDATA%\CleanTool`。

验证结果：

- 全量 `PYTHONIOENCODING=utf-8 python -m unittest discover -s tests`：**361 tests OK (skipped=1)**。
- `python main.py selfcheck`：`selfcheck: OK`；`red=66 yellow=20 green=89 total=175 operations=6`；`rules_version=p1.1-catalog-1`。
- `python main.py --version`：`cleantool 1.5.5-p3.3`。
- GUI 无头构造（fake LOCALAPPDATA/APPDATA/TEMP）：16 页签、`_data_dir_ok=True`、`btn_rescan`/`btn_occupancy` 均为 normal。

## 5. 环境说明与限制

- 构建机的 DSH 助手终端对真实 `%LOCALAPPDATA%\CleanTool` 的写探针会阻塞，因此超时路径在真机上被实际触发；这不是产品逻辑死循环。普通资源管理器启动不受该沙盒限制。
- 预检只覆盖工具自己的 `index`/`logs`/`quarantine`，不探测浏览器缓存目录；浏览器目录仍由扫描器逐项 `skipped_denied` 处理。
- 预检不自动修 ACL、不提权、不切换数据目录、不提供“忽略并继续”。
- `TIMEOUT` 在同一进程内粘性；修好权限后需要重启工具（或显式 `force=True`）才重试。
- 本增量只 gate 四个写索引的扫描入口，不 gate 隔离/释放/purge；这些入口仍按各自规则 fail-closed。

## 6. 候选包

- 包：`release/CleanTool-1.5.5-p3.3-embed-win64.zip`（解压目录同名）。
- 大小：15,473,013 B；SHA256：`d4940781432d3c61b89f27f7012aac9790166bea3b3f161425624a51fae435c5`。
- 构建时间：2026-11-30T06:34:49Z；1,391 个 zip 条目；无 `__pycache__`/`.pyc`、无 `tools/`/`reports/`；未签名。
- `.zip.sha256` 与 `.embed-build.json` 均为上述 hash；构建 smoke 显示 version 1.5.5-p3.3、selfcheck OK、diagnostics schema 正确、Tk 8.6、P2 policy enabled 82 条、rules_hash 一致。
- 包外 `python tools/smoke_embeddable.py --dir release/CleanTool-1.5.5-p3.3-embed-win64`：ok=true、errors=[]、deleted_anything=false，12/12 项通过（含 p2_policy_enabled/rules_hash/entries）。
- 包内验证（1.5.5，2026-11-30 以最终包重跑）：16 页签 GUI（风险摘要、清理、文件列表、Top 50、全盘占用、谨慎区（只读）、谨慎区清理（P3.2.1）、npm 缓存（P3.2.2）、pip 缓存（P3.2.2）、隔离与回档、官方维护、DO 缓存（P3.2.3）、规则库、路径检查、边界说明、支持与诊断），P3.2.1 子页 2 个；npm/pip 执行按钮初始 `disabled`，勾选确认后 `normal`，取消勾选后再次 `disabled`（两者 `available=true`、非管理员）。
- 1.5.5 包内重跑记录（脚本 `build/p321_e2e_155.sh`、`build/p322_e2e_155.sh`、`build/gui_smoke_155.py`；用伪造 LOCALAPPDATA/APPDATA 或 npm_config_cache/PIP_CACHE_DIR，不触碰真实缓存）：
  - P3.2.1 合成闭环：`scan_id=20261130-062923-37c63581`，候选 2 条（YELLOW-CHROME-AI-1 2304 B、YELLOW-VSCODE-CACHEDDATA 1024 B）；plan → clean `succeeded=2`/3328 B → list 2 条 `quarantined` → restore 后 2 条均 `restored`；Chrome `model.bin` 前后 SHA256 一致（`6188a8d3…5061b`），VS Code `cache.dat` 恢复为 `aed10f9f…0e5b`。
  - npm fake cache：`p322-clean --apply --confirm NPM_CACHE_CLEAN` -> `status=completed`、`exit_code=0`、`duration_ms=2765`、`external_command=true`、`deleted_anything=false`；伪造 `_cacache/content-v2/fake-entry` 已消失；审计日志 `p322.log` 已写。
  - pip fake cache：`p322-pip-clean --apply --confirm PIP_CACHE_PURGE` -> `status=completed`、`exit_code=0`、`duration_ms=391`、`stdout_tail="Files removed: 1"`、`deleted_anything=false`；伪造 wheel 已消失；审计日志 `p322-pip.log` 已写。
  - DO：`p323-status=idle`；`p323-preview` 固定命令正确，因构建机 `ConsentPromptBehaviorAdmin=0` 返回 `UAC_PROMPT_DISABLED` 且 `deleted_anything=false`，为预期 fail-closed。
- `SHA256SUMS.txt` 全量校验通过。
- 1.5.4 已移到 `release/archive/1.5.4/`，1.5.3 已移到 `release/archive/1.5.3/`；release 根只保留 1.5.5 一套、`archive/`、`p2_allowlist.json`、`p3_yellow_allowlist.json`。
