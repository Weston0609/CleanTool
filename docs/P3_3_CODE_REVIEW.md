# P3.3 五模块代码评审（1.5.4）

状态：评审完成；发现 3 个应修问题已修复，其余为已接受风险或验证缺口。本文对应源码 1.5.4-p3.3 的评审基线；1.5.5-p3.3 在此基础上只修 npm/pip 确认按钮交互，不是 1.5.3 的发布说明。

## 1. 范围

评审对象是 P3.2.0–P3.3 新增的五块代码，不重新评审 P0 四区、P1 扫描/索引、P1.4/P1.5 隔离与释放的主体逻辑。

| 模块 | 文件 | 入口 |
| --- | --- | --- |
| 官方维护 DISM / DO | `cleantool/p3.py`、`cleantool/p323.py` | GUI 官方维护页、`p3-dism`、`p323-*` |
| npm 官方缓存 | `cleantool/p322.py` | GUI npm 页、`p322-*` |
| pip 官方缓存 | `cleantool/p322_pip.py` | GUI pip 页、`p322-pip-*` |
| 谨慎区黄色清理 | `cleantool/yellow_cleanup.py` | GUI 谨慎区页、`p321-*` |
| 启动数据目录预检 | `cleantool/preflight.py`、`cleantool/service.py` | 四个扫描入口 |

## 2. 方法

1. 逐行阅读五个模块，画出入参、路径解析、子进程、UAC、状态落盘和失败分支。
2. 对 `subprocess`、`ShellExecuteExW`、`MoveFileExW`、`os.remove` 做全包检索，确认调用点和参数来源。
3. 对黄色清理追踪 `scan → plan → apply → quarantine → restore/purge`，重点看计划生成后文件变化、规则变化、应用状态变化。
4. 对预检追踪超时、缓存、GUI 禁用和扫描入口 gate。
5. 运行聚焦测试 48 个（npm/pip/DO），再跑全量 361 个测试；全量通过，skipped=1。

## 3. 发现与处置

### CR-01 npm 子进程可被 `NODE_OPTIONS`/`NODE_PATH` 注入（已修）

- 位置：`cleantool/p322.py:172` 的 `_runner_env`。
- 问题：原实现直接复制调用方环境。Node 在加载 `npm-cli.js` 之前会执行 `NODE_OPTIONS=--require <任意.js>`；这样“固定 argv”只固定了命令行，没有固定实际执行的代码。属于同一用户权限内的代码注入，不是提权，但不应存在于清理工具。
- 修复：新增 `cleantool/p322.py:37` 的 `_CHILD_ENV_DENY = frozenset({"NODE_OPTIONS", "NODE_PATH"})`；`_runner_env` 按大小写不敏感过滤。
- 回归：`tests/test_p322.py` 的 `test_apply_strips_node_injection_environment`。
- 残余：`npm_config_cache` 仍按用户配置保留，因为 npm 自己决定缓存目录；工具只显示“推断”路径，不直接删除该目录。

### CR-02 pip 子进程可被 `PYTHONPATH`/`PYTHONHOME` 注入（已修）

- 位置：`cleantool/p322_pip.py:173` 的 `_runner_env`。
- 问题：解释器会在 `-m pip` 之前处理这些变量；`PYTHONPATH` 可让一个用户目录里的 `pip` 模块覆盖真正的 pip。同样是同权限代码注入。
- 修复：新增 `cleantool/p322_pip.py:40` 的 `_CHILD_ENV_DENY = frozenset({"PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"})`；`_runner_env` 大小写不敏感过滤。
- 回归：`tests/test_p322_pip.py` 的 `test_apply_strips_python_injection_environment`。
- 残余：`PIP_CACHE_DIR` 保留，因为 pip 自己按该变量选择缓存；工具不覆盖、不直接删除。

### CR-03 DO 可用空间观测读取 `%SystemDrive%`（已修）

- 位置：原 `cleantool/p323.py:90` 的 `system_drive_root`，以及 `cleantool/p3.py:72` 的同类实现。
- 问题：`%SystemDrive%` 是非提升进程可改的环境变量。它不参与删除路径（PowerShell 由 `GetSystemDirectoryW` 派生），但会让“操作前/后可用空间”观测到错误的盘，属于展示失真，也与 P3.1“不信任环境变量选择可执行文件”的原则不一致。
- 修复：`cleantool/p3.py:72` 改用 `GetWindowsDirectoryW` 返回的盘符，失败回退 `C:\\`；`cleantool/p323.py` 改为从 `p3` 导入，删除重复实现。
- 回归：`tests/test_p323.py` 的 `test_system_drive_ignores_writable_systemdrive`，patch `SystemDrive=Z:` 后仍返回 Windows 目录所在盘。

### CR-04 npm 缓存路径是推断值（接受）

- `cleantool/p322.py:53` 的 `_cache_candidates` 只读取 `npm_config_cache`、`%LOCALAPPDATA%\npm-cache`、`%APPDATA%\npm-cache`，不解析 `.npmrc`，也不启动 npm 查询。
- 影响：界面可能显示一个不是 npm 实际使用的目录；但执行的是 `npm cache clean --force`，由 npm 决定删除目标，工具没有把该路径传给删除调用。
- 处置：GUI 和结果继续明确标注“缓存目录（推断）”；不新增 npm 探测子进程，避免状态刷新变慢和增加命令面。

### CR-05 可执行文件覆盖变量（接受，文档化）

- `CLEANTOOL_NODE_EXE`、`CLEANTOOL_NPM_CLI`、`CLEANTOOL_PIP_PYTHON` 仍可覆盖解析结果。
- 影响：调用方可用它们让工具运行另一个用户级可执行文件；工具始终非提升，因此不构成提权。它们也没有路径参数或 shell 拼接。
- 处置：保留为诊断/测试覆盖，不进入普通用户文档的主流程；在开发笔记中明确“仅非提升、仅选择可执行文件、不改变固定 argv”。后续大版本可改为仅构造参数注入，彻底移除环境变量入口。

### CR-06 预检超时线程不可取消（接受）

- `cleantool/preflight.py` 在 `thread.join(timeout)` 超时后遗弃 daemon 线程，因为 Windows 上没有安全的跨线程取消文件探针的方法。
- 影响：反复 `force=True` 且目录持续阻塞时，可能累积少量阻塞线程。
- 处置：TIMEOUT 结果粘性缓存，正常路径不会反复创建；极端权限/网络盘场景记录为已知限制。

### CR-07 黄色应用关闭检查存在 TOCTOU（接受）

- `cleantool/yellow_cleanup.py` 在 `apply` 前检查应用进程，然后逐条移动；检查与移动之间用户可能重新打开 Chrome/VS Code。
- 影响：文件可能被占用，`MoveFileExW` 失败并逐条记为失败；不会绕过路径、规则、指纹、大小/mtime 校验，也不会删除未列入计划的内容。
- 处置：保持现状；失败逐条可见，整批不因单条失败而回滚已成功条目。

### CR-08 真实缓存/真实 DO 未验证（发布前验证缺口）

- npm/pip 只用伪造缓存目录做过 E2E；没有对真实 npm/pip 缓存执行 `--apply`。
- DO 在真实机器上只验证了 UAC 策略不满足时的 fail-closed；本机 `ConsentPromptBehaviorAdmin=0`，没有执行真实 `Delete-DeliveryOptimizationCache`。
- 这些是验证缺口，不是代码缺陷；对外发布前必须在普通桌面、恢复默认 UAC、第二台机器上补做。

## 4. 未发现问题的部分

- npm/pip 的 argv 是常量拼接，`shell=False`，`stdin=DEVNULL`，`cwd` 固定为解释器/node 所在目录；不接受路径或额外参数。
- DO 的 PowerShell 路径由 `GetSystemDirectoryW` 派生，参数是固定字符串，使用 `ShellExecuteExW runas`，每次单独 UAC；没有 `-IncludePinnedFiles`。
- 黄色清理的 `scan` 在 `max_files`、深度 64、denied、reparse 时把 `status` 设为 `partial`；`plan` 只接受 `complete`，不会用半份索引生成计划。
- 黄色清理的 `_check_record` 在执行前重新做规范化、规则/allowlist 指纹、`classify`、隔离区/索引区排除、`lstat`、普通文件/非 reparse、size/mtime 校验；`apply` 先整单复检再分批。
- 删除原语仍只在 `cleantool/purge.py`；全量测试的 `test_no_deletion_primitives_in_package` 通过。

## 5. 结论

1.5.3 文档中“已完成五模块代码评审”的表述早于本次评审，不能作为发布依据。修复 CR-01/CR-02/CR-03 后，源码升为 `1.5.4-p3.3` 并重建包；1.5.4 的 npm/pip 页面在未勾选确认框时执行按钮仍可点击，只在状态栏提示，用户会误以为无法清理。1.5.5-p3.3 只把按钮改为未勾选时禁用，并补布局断言。1.5.3、1.5.4 均已归档，不对外分发。

当前内部候选包：`release/CleanTool-1.5.5-p3.3-embed-win64.zip`，15,473,013 B，SHA256 `d4940781432d3c61b89f27f7012aac9790166bea3b3f161425624a51fae435c5`，构建时间 2026-11-30T06:34:49Z。

剩余发布门槛：普通桌面人工验收、恢复默认 UAC 后的真实 DO 成功与取消、第二台机器、真实 npm/pip 缓存的受控验证、签名。未完成前，1.5.5 仍是内部候选包。

## 6. 本次验证

- 聚焦：`python -m unittest tests.test_p322 tests.test_p322_pip tests.test_p323 -v` → 48 tests OK。
- 全量：`PYTHONIOENCODING=utf-8 python -m unittest discover -s tests` → 361 tests OK (skipped=1)。
- selfcheck 与版本在打包前另跑；结果写入 `docs/P3_3_IMPLEMENTATION.md` 和发布说明。
- 包外 smoke 12/12；包内 16 页签 GUI、P3.2.1 合成闭环、npm/pip fake cache 命令、DO 只读 status/preview 均通过；`SHA256SUMS.txt` 全量校验通过。
