# P3 实现说明：官方维护（DISM StartComponentCleanup）

版本：`1.0.0`。状态：**P3.1 已冻结进 1.0.0 发布包（2026-11-29），并已在 1.0.0 上完成真实 DISM 成功与 UAC 取消各一次。历史真机验收在 0.10.0/0.10.1 上完成：0.10.0 共 9 次 `completed`/exit 0（7 次主表 + 2 次静默快速返回）+ 1 次真实 UAC 取消；0.10.1 完成 1 次成功运行并确认状态栏修复。0.10.4 是已归档预览，增加 UAC 策略预检（UAC 禁用/不提示时 fail-closed）。1.0.0 同步时长文案、UAC 预检、移除发布包测试工具，并修复 `p2-scan --out`。**

P3 只增加一个操作：通过 Windows 官方接口运行 DISM 的 `/StartComponentCleanup`。它不是文件清理，不进入四区候选，不走隔离区，不走 `purge.py`，也没有任何“直接删除 WinSxS”的路径。

---

## 1. 范围与非协商边界

### 1.1 唯一操作

~~~text
操作 ID: DISM_START_COMPONENT_CLEANUP
可执行文件: %SystemRoot%\System32\dism.exe（通过 GetSystemDirectoryW 解析）
参数: /Online /Cleanup-Image /StartComponentCleanup
权限: 每次单独 UAC
预计: 1–30 分钟；通常几分钟，最长可到 30 分钟；可能要求重启
可回档: 否
取消: 不支持
~~~

`/ResetBase` **不提供**，也不排期。它会让已安装更新不可卸载，风险等级不同，不能作为“顺手加的开关”。

### 1.2 主进程永远非提升

扫描、分类、P2 计划、隔离、恢复、purge 全部继续在非提升令牌下运行。P3 不因为“已经能提权”而放宽任何 P0/P1/P2 校验，也不把绿色文件清理搬进提升进程。

提权只发生在用户勾选确认并点击“以管理员身份运行 DISM”之后；被提升的进程是 Microsoft 签名的 `dism.exe`，不是本工具自己的代码。

### 1.3 提权面只接受操作 ID

`P3Service.start(operation_id, *, confirmed)` 只接受 `DISM_START_COMPONENT_CLEANUP`。模块不接收路径、通配符、命令行、脚本或环境变量拼接；`P3_OPERATION["arguments"]` 是写死的常量。

### 1.4 没有删除/移动原语

`cleantool/p3.py` 不包含 `os.remove`、`os.unlink`、`shutil.rmtree`、`MoveFileExW`、`DeleteFileW`、`RemoveDirectoryW`，也不 import `subprocess`。测试按 AST 调用点扫描，而不是按源码文本匹配。

### 1.5 结果独立

DISM 的结果是“官方维护”独立区块，**永不进入**四个隔离区数字（可清理候选 / 已隔离未释放 / 隔离区实际占用 / 已真正释放）。可用空间变化只作为观察值：

- `free_before` / `free_after` / `free_delta` 来自 C: 的 `shutil.disk_usage().free`；
- 不把 `free_delta` 称为“已真正释放”；
- 非 0 退出码不显示释放字节；
- `deleted_anything` 在 P3 模块中恒为 `false`（它描述的是本工具的文件删除入口，不是 DISM 内部行为）。

---

## 2. 可执行文件解析

`cleantool/p3.py:73` 的 `system32_dir()` 优先调用：

~~~python
ctypes.windll.kernel32.GetSystemDirectoryW(buffer, len(buffer))
~~~

只有 API 失败才回退到固定的 `C:\Windows\System32`。`dism_path()` 返回 `system32_dir() / "dism.exe"`。

**为什么不用 `%SystemRoot%`：** 启动非提升 GUI 的用户可以改写自己的环境变量。如果用它选择随后通过 `runas` 启动的 exe，一个可写环境变量就会变成提权原语。回归测试 `test_dism_path_ignores_a_changed_systemroot_environment` 把 `SystemRoot` 指到 `C:\Users\Public\evil`，断言解析结果仍是系统目录下的 `dism.exe`。

`%SystemDrive%` 仍用于读取 C: 可用空间；它不参与选择可执行文件。

---

## 3. 状态机与持久化

状态文件默认在 `%LOCALAPPDATA%\CleanTool\p3\p3-state.json`，同目录还有 `p3-history.jsonl` 与 `p3.log`。

~~~text
idle
  └─ start(confirmed) ─> starting ─> running ─> completed
                                          ├─ failed
                                          ├─ cancelled（UAC 取消）
                                          └─ unknown（启动/崩溃后无法确认）
~~~

- `start()` 先写 intent（`status=starting`、`run_id`、`free_before`、`started_at`），写失败返回 `STATE_UNWRITABLE`，**不启动 DISM**。
- 写入成功后才启动线程；线程把状态改为 `running`，再调用固定启动器。
- 启动器返回后解析退出码并写最终状态、history、log。
- 进程在 `starting/running` 时退出，下次启动 `_reconcile()` 把它改成 `unknown`，消息明确“上次结果未知，不会自动重试”，不自动删除、不自动重启。
- 坏 JSON 只被忽略，不让 GUI 启动失败。

### 3.1 退出码

| 退出码 | 结果 | 文案 |
|---|---|---|
| 0 | `completed` | DISM 组件清理已完成 |
| 3010 / 1641 | `completed` + `reboot_required=true` | 已完成，需要重启才能完成 |
| 其他 | `failed` | 返回退出码 N；未视为成功 |

UAC 被取消时 `ShellExecuteExW` 返回 `ERROR_CANCELLED (1223)`，状态为 `cancelled`，不写成功日志，不启动进程。

### 3.2 不支持取消

`cancel_supported=false`。DISM 运行中，非提升进程无权终止提升子进程；GUI 不提供取消按钮，关闭窗口也会被阻止并提示“关闭窗口不会停止 DISM，请等待完成”。这是保守行为，不是遗漏。

---

## 4. runas 启动细节

`_shell_execute_runas()` 使用 `ShellExecuteExW`：

- `fMask = SEE_MASK_NOCLOSEPROCESS`，拿到进程句柄；
- `lpVerb = "runas"`；
- `lpFile = dism_path()`（固定）；
- `lpParameters = P3_OPERATION["arguments"]`（固定）；
- `nShow = SW_SHOWNORMAL`；
- `WaitForSingleObject(INFINITE)` 等待；
- `GetExitCodeProcess` 读取退出码；
- `CloseHandle` 释放句柄。

没有 `shell=True`，没有 `subprocess`，没有把用户输入拼进参数。

---

## 5. 服务集成

### 5.1 ScanService

`ScanService.__init__` 新增 `p3_state_dir`、`p3_launcher` 注入点，创建 `P3Service(on_finish=self._on_p3_finish)`。

新增：

- `p3_preview()`：返回固定操作、环境、可用空间、日志/状态路径，`deleted_anything=false`；
- `p3_status()`：状态、是否运行、最后结果，并附加 `cleanup_busy/cleanup_kind`；
- `p3_start(operation_id, *, confirmed)`：扫描忙返回 `SCAN_IN_PROGRESS`；用 `ScanCoordinator.begin_cleanup("p3_official")` 占用清理槽；被拒绝时不启动 DISM；P3 拒绝/异常时释放槽；完成回调释放槽。

同一清理槽意味着 DISM 运行期间不能开始扫描、隔离、恢复、释放或另一个 DISM。槽只保护状态迁移，不在整个 DISM 运行期间持有 Python 锁。

`describe()` 的 capabilities 增加 `official_maintenance=true`，顶层增加 `p3` 预览。

### 5.2 CLI

~~~bat
python main.py p3-status
python main.py p3-preview
python main.py p3-dism
python main.py p3-dism --apply --confirm DISM_START_COMPONENT_CLEANUP
python main.py p3-dism --apply --confirm DISM_START_COMPONENT_CLEANUP --wait
~~~

- `p3-dism` 默认 dry-run，只输出预览，退出 0；
- `--apply` 必须同时提供精确的 `--confirm DISM_START_COMPONENT_CLEANUP`，否则退出 1；
- `--operation` 的 argparse `choices` 只有 `DISM_START_COMPONENT_CLEANUP`；
- `--wait` 轮询到结束；超时仍 running 时返回 1，避免把“未完成”误报成成功；
- 没有任何路径/通配/命令参数。

### 5.3 GUI

新增“官方维护”页签，位置在“隔离与回档”之后：

- 红色警示：不可回档、可能需要重启、通常几分钟、最长可到 30 分钟、运行中不能取消；
- 展示固定命令、DISM 路径、当前 C: 可用空间、状态；
- 用户必须勾选“我明白此操作不可回档，且可能需要重启”，按钮才启用；
- 运行中按钮禁用，状态显示“正在运行，请不要关闭窗口/关机”；
- 结束显示 run_id、退出码、是否需重启、free_before/free_after/free_delta、日志路径；
- 不进入四数字，不显示“已释放”；
- 没有任意路径输入、没有 `/ResetBase`、没有 Windows.old。

---

## 6. Schema

| Schema | 用途 |
|---|---|
| `schemas/p3.preview.v1.schema.json` | `p3-preview` / GUI 预览 |
| `schemas/p3.state.v1.schema.json` | `p3-state.json` 与 `p3-status` |
| `schemas/p3.operation.v1.schema.json` | `start` 结果（started/rejected/failed） |

三个 schema 都自包含 `$defs`，不跨文件 `$ref`；`deleted_anything` 固定 `false`，`requires_admin` 固定 `true`，`can_rollback` 固定 `false`，`cancel_supported` 固定 `false`。

---

## 7. 测试与验证

### 7.1 自动测试

- `tests/test_p3.py`：17 个。覆盖固定参数、未知操作、缺确认、成功持久化、3010 重启、非 0 失败、UAC 取消、reconcile running→unknown、状态目录不可写、已提升环境拒绝、AST 无删除/移动原语、CLI 固定 operation、CLI `--apply` 缺 confirm、ScanService 清理槽释放；另含 UAC 策略预检 4 个（UAC 禁用、管理员提权不提示、读取失败、提示可用）。
- `tests/test_p3_schema.py`：3 个。校验 preview/state/operation schema，包括非法状态与非法 `deleted_anything`。
- `tests/test_gui_p3_status.py`：7 个。覆盖 `p3_status_bar_text()` 的 completed/running/cancelled/failed/unknown/idle 文案，以及状态迁移只更新一次、无 previous 时不覆盖。
- 全量：`PYTHONIOENCODING=utf-8 python -m unittest discover -s tests` → **259 tests OK (skipped=1)**（0.10.4 新增 4 项 UAC 策略预检测试；0.10.3 内置测试工具后新增 5 项 test_helper 测试；复核补 1 项 `tests/test_gui_layout.py` 清理页布局回归测试）。
- `python main.py selfcheck` → `red=66 yellow=20 green=89 total=175 operations=6`，规则版本 `p1.1-catalog-1`，hash `sha256:2f00c93a...`。

### 7.2 本机实测

~~~bat
python main.py --version
python main.py p3-preview --json
python main.py p3-status --json
python main.py p3-dism --json
~~~

0.10.3 实测结果（历史）：版本 `0.10.3-p3`；`can_run=true`、`elevated=false`、`dism_path=C:\Windows\System32\dism.exe`；`state=idle`、`running=false`、`can_start=true`；dry-run 返回 `status=preview`，未弹 UAC、未启动 DISM。0.10.4 在 UAC 策略不满足时 `can_run=false`，见 7.3.1。

GUI 无头 smoke：11 个页签，顺序为风险摘要、清理、文件列表、Top 50、全盘占用、隔离与回档、官方维护、规则库、路径检查、边界说明、支持与诊断；“官方维护”按钮初始 disabled，勾选确认后 normal。

### 7.3 0.10.3-p3 预览包（历史：测试工具内置 + 按钮布局）

- 路径：`release/CleanTool-0.10.3-p3-embed-win64/` 与同名 `.zip`；zip **15,419,884 B**，SHA256 `8fb2e27f17578f73136ac236b694b4d982c16992e5ab099617350404481f1ef8`，构建于 `2026-11-26T13:05:42Z`，1,388 个 zip 条目，`testzip=None`，无 `__pycache__`/`.pyc`；包根内置 `生成测试文件.bat` / `生成演练报告.bat` / `定位演练文件.bat` / `定位并隔离演练文件.bat` / `测试工具说明.txt`。
- `tools/smoke_embeddable.py` 8/8：packaged_marker、python_runtime、version `0.10.3-p3`、selfcheck_ok、坏 manifest fail-closed、恢复 manifest、diagnostics、tkinter 8.6；`deleted_anything=false`。
- 包内直接运行 `python.exe main.py p3-preview --json`：`can_run=true`、`elevated=false`、固定参数、`deleted_anything=false`；构建时 `p3-status --json` 读取本机 10 条历史（9 条 completed + 1 条 cancelled；`last_run_id=20261126-090142-c056ba19`、`last_status=cancelled`、`last_exit_code=null`、`last_free_delta=-135168`）；18:08 真机运行后为 11 条（10 completed + 1 cancelled）；`p3-dism --json` dry-run 返回 `status=preview`，退出 0。
- 该包是 **P3 预览**，不是 P2.5 公测包；P2.4 的 0.9.7 gate 仍是 1/3。0.10.3 只改打包层与清理页按钮布局：内置测试工具（含定位器）、machine-<哈希> 标签、把“生成计划/执行计划”移到计划框上方；DISM/隔离/purge/allowlist 逻辑未改。0.10.0/0.10.1/0.10.2 包分别在 `release/archive/0.10.0-p3/`、`release/archive/0.10.1-p3/`、`release/archive/0.10.2-p3/`，仅作历史。

### 7.3.1 0.10.4-p3 历史预览包（UAC 策略预检，已归档）

- 路径（已归档）：`release/archive/0.10.4-p3/CleanTool-0.10.4-p3-embed-win64/` 与同名 `.zip`；zip **15,420,658 B**，SHA256 `49fb8c0ca953e4b3940b378d645b5524075adb9813467b8b1a03efaf11cbecdb`，构建于 `2026-11-27T12:58:37Z`，1,388 个 zip 条目，`testzip=None`，无 `__pycache__`/`.pyc`。
- `tools/smoke_embeddable.py` 8/8：packaged_marker、python_runtime、version `0.10.4-p3`、selfcheck_ok、坏 manifest fail-closed、恢复 manifest、diagnostics、tkinter 8.6；`deleted_anything=false`。
- 包内 `python.exe main.py p3-preview --json` 在本机返回 `can_run=false`、`reasons=[{"code":"UAC_PROMPT_DISABLED"}]`，因为本机当前 `EnableLUA=1`、`ConsentPromptBehaviorAdmin=0`；这是 0.10.4 的预期 fail-closed 行为，不是 DISM 失败。`p3-preview` schema 校验通过。
- 允许路径（`ConsentPromptBehaviorAdmin` 为 1–5）未在 0.10.4 上通过改写注册表验证；恢复默认 UAC 提示后重新打开“官方维护”页即可得到 `can_run=true`。1.0.0 已在默认 UAC 下完成真实运行（见 7.4/7.5）。
- 0.10.4 只增加 UAC 策略预检；DISM 固定参数、单独 UAC、隔离/purge/allowlist、四数字语义均未改。0.10.3 包已移到 `release/archive/0.10.3-p3/`，仅作历史。

### 7.3.2 1.0.0 发布包（P0–P3.1 冻结）

- 路径：`release/CleanTool-1.0.0-embed-win64/` 与同名 `.zip`；zip **15,382,477 B**，SHA256 `e9fe52d31239a8d1d40f449e7737cba807dfee6ad9652e7db3b26818e71cb6ff`，构建于 `2026-11-29T07:46:01Z`，1,375 条目，`testzip=None`，无 `__pycache__`/`.pyc`、无 `tools/`/`reports/`/测试 bat/`test_helper.py`。
- 全量 **260 tests OK (skipped=1)**；包外 smoke **11/11**：含 `release_no_test_tools`、`p2_policy_enabled`、`p2_policy_rules_hash`、`p2_policy_entries`；P2 策略 `enabled=true`、82 条、`rules_hash=sha256:2f00c93a…dab3d1`。
- 1.0.0 只做发布收口：DISM 时长文案统一为“通常几分钟，最长可到 30 分钟”；UAC 策略预检沿用 0.10.4；发布包移除演练/测试工具；修复 `p2-scan --out` 的 `to_dict` 崩溃（`write_json_data`）。
- 2026-11-29 17:12 已在 1.0.0 上完成真实 DISM 成功（`run_id=20261129-091207-f2a945fb`，`completed`、exit 0、`reboot_required=false`）与 UAC 取消（`run_id=20261129-091211-aee58543`，`cancelled`、exit `null`）；成功运行新增 17:12:08 的 DISM 会话，取消没有新增会话。两次 `deleted_anything=false`。同日本机 `ConsentPromptBehaviorAdmin=0` 时，`p3-dism --apply` 先在 1.0.0 上返回 `rejected` / `ENVIRONMENT_UNSUPPORTED` / `UAC_PROMPT_DISABLED`，fail-closed 路径也已验证。

### 7.4 真实验收与仍未做的事

- 2026-11-26 已在 machine-1 用 `0.10.0-p3` 实际以管理员身份运行 DISM：主表 7 次均为 `completed`、`exit_code=0`、`reboot_required=false`，前两次为实际清理（109 秒/31 秒），后五次为已清理后的 1–2 秒快速返回；另有 2 次在 UAC 不提示期间的静默快速返回，同样 `completed`/exit 0。详见 [reports/p3-acceptance/machine-1.md](../reports/p3-acceptance/machine-1.md)。其余自动化测试仍使用注入的 `launcher`，避免在每次测试中改变组件存储。
- 真实 UAC 取消路径已在 `0.10.0-p3` 上通过：`20261126-090142-c056ba19`，17:01:42 → 17:01:47，`status=cancelled`、`exit_code=null`、`message=用户取消了 UAC 提权。`、`deleted_anything=false`；`C:\Windows\Logs\DISM\dism.log` 在该时间没有新增会话，说明 UAC 点“否”后没有启动 `dism.exe`。
- 2026-11-26 18:08 已在 `0.10.1-p3` 上完成一次真机成功运行：`20261126-100823-07025f3f`，`status=completed`、`exit_code=0`、`reboot_required=false`、`free_delta=-3,596,288` B（噪声）；DISM 日志新增 18:08:24 会话，父进程为桌面包内 `python.exe`。运行完成后底部状态栏显示完成文案，不再残留“已请求 UAC”。
- 2026-11-29 17:12 已在 `1.0.0` 上完成真实 DISM 成功与 UAC 取消：成功 `20261129-091207-f2a945fb`（`completed`、exit 0、`reboot_required=false`、`free_delta=-3,473,408` B 噪声），取消 `20261129-091211-aee58543`（`cancelled`、exit `null`、`free_delta=-65,536` B 噪声）；DISM 日志只新增 17:12:08 的成功会话，取消无新增。`p3-history.jsonl` 现为 13 条：11 条 `completed` + 2 条 `cancelled`。
- `0.10.1-p3` 只改官方维护页状态栏文案；P3 服务、启动器、固定参数、状态机、schema、隔离/释放逻辑均未改。
- 仍未真机覆盖：DISM 重启（3010/1641）、非零失败退出码、关闭窗口守卫；0.10.4 的 UAC 策略预检已在本机以 `ConsentPromptBehaviorAdmin=0` 验证 fail-closed，但“允许路径”未通过改写注册表验证。这些属于发布后补充，不影响已完成的主路径、UAC 取消与状态栏结论。
- 没有实现 Windows.old、`/ResetBase`、cancel、自动重试、计划任务。

### 7.5 真实 DISM 验收摘要

| 项 | 结果 |
|---|---|
| 真实运行包 | `0.10.0-p3`（15,408,798 B，SHA256 `354aea77e453b4fbad84aa8e6785094dc4a9fa5130aac146d8fd6491af995e2e`）、`0.10.1-p3`（15,409,751 B，SHA256 `702e2382e2c112a1b8d9ecc70e758bfd793db2f18bd5ff8bebbf91bbecf68d6c`）与 `1.0.0`（15,382,477 B，SHA256 `e9fe52d31239a8d1d40f449e7737cba807dfee6ad9652e7db3b26818e71cb6ff`） |
| 运行次数 | 13 条记录：11 次 `completed`（0.10.0 9 次 + 0.10.1 1 次 + 1.0.0 1 次）+ 2 次 `cancelled` / `exit_code=null` |
| 前两次 | `20261126-073219-29b01b47`（109 秒，+1,657,131,008 B）；`20261126-073829-d15fddae`（31 秒，+52,264,960 B） |
| 后五次 | `07:57:23/27/30/32` 四次与 `07:59:32` 一次，均 1–2 秒返回 0；已无可清理组件，负 `free_delta` 是系统写盘噪声 |
| 0.10.1 验证 | `20261126-100823-07025f3f`，18:08:23 → 18:08:25，`completed`、exit 0、`reboot_required=false`；状态栏显示完成文案，不再残留“已请求 UAC” |
| 1.0.0 验证 | 成功 `20261129-091207-f2a945fb`（17:12:07 → 17:12:09，`completed`、exit 0、`reboot_required=false`）；取消 `20261129-091211-aee58543`（17:12:11 → 17:12:12，`cancelled`、exit `null`） |
| Windows DISM 日志 | 11 个真实会话（0.10.0 的 7 个主表 + 2 个静默提权 + 0.10.1 的 1 个验证 + 1.0.0 的 1 个成功运行）；命令行固定为 `dism.exe /Online /Cleanup-Image /StartComponentCleanup`，父进程为包内 `python.exe`，均 `Reboot required=no`；两次 UAC 取消均无新增会话 |
| 状态校验 | `p3-state.json` / `p3-history.jsonl` / `p3-status` envelope 均通过 schema 校验；`deleted_anything=false` |
| UAC 取消 | **通过**：`20261126-090142-c056ba19`（0.10.0）与 `20261129-091211-aee58543`（1.0.0），均 `status=cancelled`、`exit_code=null`，DISM 日志无新增会话 |

### 7.6 0.10.1 状态栏修复

- 症状：第 7 次 DISM 已完成（状态“已完成”，exit 0），底部状态栏仍显示“已请求 UAC：请在 Windows 提示中确认。DISM 运行中不要关闭窗口。”
- 根因：`_refresh_p3_runtime()` 只重绘 P3 面板与按钮，不更新底部 `status_label`；`_p3_run()` 写入的“已请求 UAC…”因此一直保留。
- 修复：新增纯函数 `p3_status_bar_text(state)`，把 `starting/running/completed/failed/cancelled/unknown/idle` 映射为状态栏文案与级别；`_refresh_p3_runtime()` 用 `_p3_last_reported_state` 只在状态变化时更新，避免覆盖其他操作的状态；`_build_official_tab()` 初始化该字段。
- 测试：`tests/test_gui_p3_status.py` 7 个，断言 completed 不再出现“已请求 UAC”，并覆盖 running/cancelled/failed/unknown/idle 与状态迁移只更新一次。
- 真机验证：2026-11-26 18:08 在 `0.10.1-p3` 上运行 DISM，完成后用户确认底部状态栏显示完成文案，不再残留“已请求 UAC”；对应 `run_id=20261126-100823-07025f3f`、`status=completed`、`exit_code=0`。

---

## 8. 已知限制

- DISM 的输出只通过退出码判断；没有解析 DISM 进度，GUI 只能显示“正在运行”。
- 关闭 GUI 进程不会终止已提升的 DISM；下次启动只能看到 `unknown`，不能确认上次是否完成。
- `free_delta` 受系统其他进程写盘影响，不能作为精确释放量；只作观察。
- `p3-dism --wait` 超时退出码为 1，可能让脚本误以为操作失败；这是有意的 fail-closed，避免把未完成当成功。
- 没有代码签名；UAC 显示的是 Microsoft 签名的 `dism.exe`，不是本工具。
- UAC 策略预检只读 `EnableLUA` 与 `ConsentPromptBehaviorAdmin`；不修改注册表，也不覆盖标准用户凭据提示策略（`ConsentPromptBehaviorUser`）。策略不满足或读取失败时禁用官方维护。
- 没有把 DISM 日志纳入诊断导出；只记录本工具的状态/时间/退出码/可用空间。
- P3 不改变 P2.5 公测结论；P3 发版仍需单独的发布检查与打包验证。
