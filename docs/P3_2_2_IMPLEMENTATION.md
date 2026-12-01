# P3.2.2 实现：npm + pip 官方缓存命令（两个增量）

- 状态：npm 增量已包含在 `1.3.0-p3.2.2`；pip 增量已实现并验收，`1.4.0-p3.2.2` 候选包已构建并完成包内验证（2026-11-29）。
- 范围：只做 npm 与 pip，不扩展到 scoop/yarn/pnpm；不碰 Windows Update、日志、旧版本残留。
- 版本：`1.4.0-p3.2.2`。
- 前置：P3.2 规格见 [P3_2_SPEC.md](P3_2_SPEC.md)；P3.2.1 见 [P3_2_1_IMPLEMENTATION.md](P3_2_1_IMPLEMENTATION.md)。

## 1. 为什么只做 npm

P3.2 规格要求“先只做 npm 或 pip 一个，验证后再扩展”。npm 的官方清理命令稳定、参数少、退出码明确，适合先验证“第三方命令执行面”的固定解析、固定参数、超时、截断、确认和审计，再考虑复制到其他包管理器。

本工具**不直接删除 npm 缓存**，也不计算“释放了多少字节”。空间是否释放、释放多少，由 npm 自己决定；结果是“外部命令已执行”，不是“本工具删除了文件”。

## 2. 硬边界

- 只接受固定操作 `NPM_CACHE_CLEAN`；没有路径、通配、目录或自定义参数入口。
- 固定 argv：`node.exe <npm-cli.js> cache clean --force`。
- 不经过 shell；`shell=False`，argv 为列表。
- 默认只预览；`--apply` 且精确确认 `--confirm NPM_CACHE_CLEAN` 才执行。
- 找不到 `node.exe` 或 `npm-cli.js` 时禁用，不下载、不猜测、不回退到别的包管理器。
- 当前进程已提升时拒绝执行；P3.2.2 不请求管理员权限。
- 300 秒超时；超时/非零退出/启动失败都不重试。
- stdout/stderr 只保留末尾 4000 字符，并标记是否截断。
- `deleted_anything` 恒为 false；成功执行时 `external_command=true`、`applied=true`。
- 不新增 `os.remove` / `os.unlink` / `shutil.rmtree` / `DeleteFileW` / `RemoveDirectoryW` / `MoveFileExW`。

## 3. 文件与 API

新增：

- `cleantool/p322.py`：解析、状态、预览、执行、审计。
- `schemas/p322.npm_clean.v1.schema.json`：结果 schema。
- `schemas/p322.status.v1.schema.json`：状态 schema。
- `tests/test_p322.py`：服务、CLI 边界与 schema 测试。

关键常量：

- `P322_OPERATION_ID = "NPM_CACHE_CLEAN"`
- `P322_RESULT_SCHEMA = "cleantool.p322.npm_clean.v1"`
- `P322_STATUS_SCHEMA = "cleantool.p322.status.v1"`
- `NPM_ARGUMENTS = ("cache", "clean", "--force")`
- `DEFAULT_TIMEOUT_SECONDS = 300`
- `MAX_OUTPUT_CHARS = 4000`

`NpmCacheService`：

- `resolve()`：返回可用性、node/npm 路径、推断的缓存目录、提升状态、argv、拒绝原因。
- `status()`：只读状态，不执行命令。
- `plan()`：未找到 node/npm -> `rejected/NPM_NOT_AVAILABLE`；已提升 -> `rejected/ELEVATED`；否则 `planned/OK`。
- `clean(apply=False, confirmed=False)`：未确认 -> `rejected/CONFIRMATION_REQUIRED`；apply 时执行一次。
- 审计日志：仅当 `state_dir` 有效时写 `p322.log`（JSONL），日志失败不影响命令结果。

## 4. 解析顺序

`node.exe`：

1. `CLEANTOOL_NODE_EXE`
2. `%ProgramFiles%\nodejs\node.exe`
3. `%ProgramFiles(x86)%\nodejs\node.exe`
4. `%LOCALAPPDATA%\Programs\nodejs\node.exe`
5. `shutil.which("node.exe")` / `shutil.which("node")`

`npm-cli.js`：

1. `CLEANTOOL_NPM_CLI`
2. `<node 目录>\node_modules\npm\bin\npm-cli.js`
3. `<node 目录>\lib\node_modules\npm\bin\npm-cli.js`
4. `%LOCALAPPDATA%\Programs\nodejs\node_modules\npm\bin\npm-cli.js`
5. `%APPDATA%\npm\node_modules\npm\bin\npm-cli.js`

只接受普通文件，拒绝 reparse point。缓存目录只用于展示和 npm 的环境推断，不用于删除；顺序为 `npm_config_cache` / `NPM_CONFIG_CACHE`、`%LOCALAPPDATA%\npm-cache`、`%APPDATA%\npm-cache`。

## 5. 执行环境

- `cwd` 固定为 node.exe 所在目录。
- `stdin=DEVNULL`，`stdout/stderr=PIPE`，`shell=False`。
- `creationflags=CREATE_NO_WINDOW`（可用时），避免弹出黑框。
- 注入安静/离线倾向的环境默认值：`npm_config_update_notifier=false`、`npm_config_fund=false`、`npm_config_audit=false`、`NO_COLOR=1`。
- 不修改用户的 npm 配置，不写 `.npmrc`。

## 6. CLI

```bat
python main.py p322-status
python main.py p322-clean
python main.py p322-clean --apply --confirm NPM_CACHE_CLEAN
```

- `p322-status`：只读，显示 available/elevated/node/npm/cache/reasons。
- `p322-clean`：默认 dry-run，显示固定命令和提示；只有 `--apply --confirm NPM_CACHE_CLEAN` 才执行。
- 退出码：`planned`/`completed` 为 0；其余为 1。
- `--json` 输出完整结果；文本输出包含退出码、耗时、stdout/stderr 末尾。
- 没有 `p322-clean --path`、`--command`、`--args` 或“强制清理”选项。

## 7. GUI

第 14 个页签“npm 缓存（P3.2.2）”，位于“谨慎区清理（P3.2.1）”之后、“隔离与回档”之前。

- 只读状态行：可用性、node.exe、npm-cli.js、推断缓存目录。
- 三个按钮：刷新状态、预览命令、执行 npm 清理。
- 唯一确认勾选框：“我明白这会清空 npm 缓存，后续安装可能需要重新下载依赖”。
- 黄色警告框：第三方命令执行面、不是隔离区、npm 缓存无法回档、`deleted_anything` 仍为 false。
- 没有路径输入、参数输入、强制清理或“仍然继续”。
- 缺 node/npm 或进程已提升时，执行按钮禁用并给出原因。
- 执行在后台线程，200ms 轮询收口；运行中禁用预览/执行，不并发。

## 8. 验证事实

- `python -m unittest tests.test_p322 -v`：11 tests OK。
- 全量：`python -m unittest discover -s tests` -> 307 tests OK（skipped=1）。
- `python main.py selfcheck`：OK；红 66 / 黄 20 / 绿 89 / 总 175 / operations=6。
- `python main.py --version`：`cleantool 1.3.0-p3.2.2`。
- 真实 E2E（伪造缓存，未触碰真实 npm 缓存）：
  - 命令：`npm_config_cache=D:/清理工具/build/p322-e2e/cache python main.py p322-clean --apply --confirm NPM_CACHE_CLEAN --json`
  - 结果：`status=completed`、`exit_code=0`、`duration_ms=1968`、`deleted_anything=false`、`external_command=true`。
  - 伪造缓存中的 `_cacache/demo.txt` 消失；真实 `%LOCALAPPDATA%\npm-cache` 未被本测试触碰。
- 真实 `p322-status`：本机 node/npm 可用，npm 缓存存在，非提升，reasons 为空。
- schema：status/planned/completed/rejected 均通过 jsonschema 校验。
- 1.3.0 候选包（已归档）：`release/archive/1.3.0/CleanTool-1.3.0-p3.2.2-embed-win64.zip`；15,450,995 B；SHA256 `08c862da49ab177a90a366302106f4477b4749186f962a79b6084e69e609c177`；构建于 `2026-11-29T15:00:43Z`；1,383 个条目；无 `__pycache__`、`.pyc`、`tools/` 或 `reports/`。
- 包外 `tools/smoke_embeddable.py`：11/11 通过，`deleted_anything=false`；包内 P2 策略 82 条、`rules_hash` 一致；包内 GUI 可构造 14 页签。
- 包内 P3.2.2 E2E（伪造 `npm_config_cache`，未触碰真实缓存）：`p322-status` 为 available、非提升；`p322-clean --apply --confirm NPM_CACHE_CLEAN` 返回 `completed`、`exit_code=0`、`duration_ms=609`、`external_command=true`、`deleted_anything=false`；伪造缓存中的 `_cacache/demo.txt` 已消失。
- 1.2.0 已归档到 `release/archive/1.2.0/`。
- 1.4.0 候选包：`release/CleanTool-1.4.0-p3.2.2-embed-win64.zip`；15,460,199 B；SHA256 `b52e97f26bc375771958dc3fa62aff969f8378aab8bfe7795dc8d977e2c2e60a`；构建于 `2026-11-29T15:33:51Z`；1,386 个条目；无 `__pycache__`、`.pyc`、`tools/` 或 `reports/`。
- 包外 smoke：11/11 通过，`deleted_anything=false`；包内 GUI 15 页签；包内 P321 合成 E2E 与 npm fake cache E2E 也重跑通过；包内 pip E2E 使用 fake `PIP_CACHE_DIR`，`p322-pip-status` 的缓存路径正确、`cache_exists=true`，`p322-pip-clean --apply --confirm PIP_CACHE_PURGE` 返回 `completed`/`exit_code=0`/`external_command=true`/`deleted_anything=false`，演示 wheel 消失。1.3.0 已归档到 `release/archive/1.3.0/`；`release/` 根只保留 1.4.0 一套与 allowlist。

## 8.1 pip 第二个增量（1.4.0-p3.2.2）

pip 是 P3.2.2 的第二个包管理器增量。选择 pip 的原因：官方 `cache purge` 稳定、参数少、退出码明确，且能覆盖大量 Python 用户；scoop/yarn/pnpm 的解析差异大，Windows Update/Windows.old 仍没有可冻结的官方入口，因此不在本增量内。

### 8.1.1 解释器解析（只接受显式位置）

只接受以下来源，按顺序取第一个普通文件；不扫描注册表、不递归搜索磁盘、不下载或安装 Python：

1. `CLEANTOOL_PIP_PYTHON` 指定的 `py.exe`（launcher_kind=py）或 `python.exe`（launcher_kind=python）。
2. `%SystemRoot%\py.exe`（或 `%WINDIR%\py.exe`）。
3. `PATH` 上的 `py.exe`、`python.exe`、`python3.exe`。

`py.exe` 固定追加 `-3`；`python.exe`/`python3.exe` 不追加。拒绝 reparse point；按 normcase 去重。找不到解释器时 `available=false`、`PIP_NOT_FOUND`，不猜测。

### 8.1.2 固定命令与探测

- 固定 argv：`py.exe -3 -m pip --disable-pip-version-check --no-input cache purge`，或 `python.exe -m pip … cache purge`。
- 探测只跑 `--version` 与 `cache dir`；探测超时 15 秒。
- 执行时 `shell=False`、`cwd=解释器目录`、`stdin=DEVNULL`、`stdout/stderr=PIPE`、`CREATE_NO_WINDOW`；执行超时 300 秒；失败不重试。
- 注入 `PIP_DISABLE_PIP_VERSION_CHECK=1`、`PIP_NO_INPUT=1`、`NO_COLOR=1`；不覆盖用户 `PIP_CACHE_DIR`，也不解析用户 pip 配置。
- 当前进程已提升时拒绝，不请求管理员权限。

### 8.1.3 输出解码修复

本机真实测试发现：pip 在管道输出中文路径时使用控制台代码页（本机 cp936），此前统一按 UTF-8 解码会把 `d:\清理工具\...` 变成替换字符，导致 `cache_exists=false`。已改为 `_decode_output()`：先严格 UTF-8，再当前 locale，再 `mbcs`，最后 UTF-8 replace；`subprocess` 改为捕获 bytes，超时输出也走同一解码。新增回归测试 `test_output_decoder_accepts_gbk_and_utf8`。

### 8.1.4 API、Schema 与 CLI

- `cleantool/p322_pip.py`：`PIP_OPERATION_ID=PIP_CACHE_PURGE`、`PipCacheService`；方法 `status()`、`resolve()`、`plan()`、`clean(apply=False, confirmed=False)`。
- `schemas/p322.pip_status.v1.schema.json`、`schemas/p322.pip_clean.v1.schema.json`；`deleted_anything` 恒 false；成功时 `external_command=true`，`completed` 要求 `exit_code=0`。
- CLI：`p322-pip-status`（只读）、`p322-pip-clean`（默认预览；`--apply --confirm PIP_CACHE_PURGE` 才执行）；`--operation` 只接受 `PIP_CACHE_PURGE`。
- 审计日志：传入 `--state-dir` 时写 `p322-pip.log`（JSONL）；默认不写。

### 8.1.5 GUI

第 15 个页签“pip 缓存（P3.2.2）”，位于“npm 缓存（P3.2.2）”之后、“隔离与回档”之前：

- 只读状态行：可用性、解释器与 launcher 类型、pip 版本、pip 自报缓存目录与存在性。
- 三个按钮：刷新状态、预览命令、执行 pip 清理；执行按钮在缺解释器/pip 或已提升时禁用。
- 唯一确认勾选框：“我明白这会清空 pip 缓存，后续安装可能需要重新下载依赖”。
- 黄色警告框：第三方命令执行面、不是隔离区、pip 缓存无法回档、`deleted_anything` 仍为 false。
- 后台线程执行 + 200ms 轮询；同一时间只允许一个 pip 任务。

### 8.1.6 验证事实

- 全量：`PYTHONIOENCODING=utf-8 python -m unittest discover -s tests` -> **325 tests OK（skipped=1）**。
- `python main.py selfcheck` -> OK；red=66 yellow=20 green=89 total=175 operations=6。
- `python main.py --version` -> `cleantool 1.4.0-p3.2.2`。
- 本机真实 `p322-pip-status`：available=true、非提升、解释器 `C:\Windows\py.exe`（py）、pip 24.2、缓存目录为 `c:\users\13639\appdata\local\pip\cache`，存在。
- 真实 fake cache E2E（`PIP_CACHE_DIR=D:/清理工具/build/pip-e2e/cache`，未触碰真实 pip 缓存）：
  - 先放入 `cache/wheels/demo-1.0-py3-none-any.whl`；
  - `p322-pip-clean --apply --confirm PIP_CACHE_PURGE --json` 返回 `completed`、`exit_code=0`、`external_command=true`、`deleted_anything=false`；
  - `stdout_tail` 为 `Files removed: 1`，演示 wheel 消失，缓存目录文件数为 0；
  - 结果通过 `p322.pip_clean.v1` schema 校验。
- GUI 无头构造：15 页签，包含“pip 缓存（P3.2.2）”，无异常。
- 1.4.0 包内 pip E2E：fake `PIP_CACHE_DIR` 下 `p322-pip-status` 路径与存在性正确；dry-run 为 `planned`；`--apply --confirm PIP_CACHE_PURGE` 为 `completed`、`exit_code=0`、`external_command=true`、`deleted_anything=false`，演示 wheel 消失；包内 GUI 15 页签；包外 smoke 11/11。

## 9. 已知限制

- npm 可能删除它自己的缓存，**无法回档**；本工具不提供 npm 缓存的隔离或恢复。
- “推断的缓存目录”与 npm 实际使用的目录可能因 `.npmrc`、环境变量或 npm 版本不同而不一致；本工具不解析 `.npmrc`，也不把该路径用于删除。
- 第三方命令可能联网（例如 npm 自身行为）；已关闭 update notifier/audit/fund，但不能保证 npm 完全不联网。
- 300 秒超时后停止等待；不保证 npm 子进程及其子进程已经退出。
- 只做 npm 与 pip；scoop/yarn/pnpm 仍需单独规格与评审。
- pip 可能删除它自己的缓存，**无法回档**；本工具不提供 pip 缓存的隔离或恢复。
- pip 的“缓存目录”来自 pip 自报，可能与实际使用目录因配置不同而不一致；该路径只展示，不用于本工具直接删除。
- pip 可能联网检查索引或下载；已注入 `PIP_NO_INPUT=1` 与版本检查开关，但不能保证 pip 完全不联网。
- pip 只接受显式解释器位置；不扫描注册表、不递归搜索、不下载 Python。找不到时禁用。
- 不计算释放空间；npm 与 pip 自己决定删什么。
- 未签名；Windows SmartScreen 可能提示。

## 10. 下一步

1. 1.3.0 候选包、包内 smoke、`p322-status` 与伪造缓存 E2E 已完成，已归档。
2. 1.4.0 候选包、325 tests、本机与包内 fake cache pip E2E、包内 GUI 15 页签、包外 smoke 均已完成。
3. 未做外部公测；1.4.0 包未签名。
3. 若要扩展 scoop/yarn/pnpm，必须先单独评审固定可执行文件解析、官方命令、超时/输出/失败语义和“可能联网/重新下载”的提示；不得直接批量开启多个包管理器。
