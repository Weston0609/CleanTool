# P3.2.2 第二个增量评审：pip 官方缓存清理

状态：评审通过，作为 1.4.0-p3.2.2 实现；未扩展到 scoop/yarn/pnpm，也未开始 P3.2.3。

## 1. 为什么是 pip，而不是继续加多个包管理器

- pip 的官方命令是 `python -m pip cache purge`，只清 pip 自己的 wheel/http 缓存，不接收路径、不递归删除用户目录。
- pip 覆盖面广，且与 npm 同属“包管理器缓存”黄区；先做一个可验证的第二样本，比一次打开四个包管理器安全。
- scoop 的缓存目录和命令受安装方式影响；yarn/pnpm 有多个版本和 corepack 变体；这些都需要单独评审，不能复制 pip 的结论。
- P3.2.3 的 Windows Update/Delivery Optimization/Windows.old 仍未有可冻结的官方入口组合，尤其是 Windows.old 和 SoftwareDistribution 没有稳定 CLI；继续留到单独规格。

## 2. 固定解释器解析

只允许以下来源，按顺序；不做注册表扫描、不递归搜索磁盘、不下载 Python：

1. `CLEANTOOL_PIP_PYTHON` 显式覆盖（测试/诊断/高级用户）。
2. `%SystemRoot%\py.exe` 或 PATH 中的 `py.exe`：使用固定 `-3`，由 Python Launcher 选择默认 Python 3。
3. PATH 中的 `python.exe` / `python3.exe`：固定 `-m pip`。
4. 以上都没有就禁用，不猜测安装目录。

如果解析到的是打包自带的 embeddable `python.exe`（没有 pip），探测会失败并显示 `PIP_NOT_AVAILABLE`；不回退到系统 Python。

## 3. 固定命令

探测（只读）：

    <py.exe> -3 -m pip --disable-pip-version-check --no-input --version
    <py.exe> -3 -m pip --disable-pip-version-check --no-input cache dir
    <python.exe> -m pip --disable-pip-version-check --no-input --version
    <python.exe> -m pip --disable-pip-version-check --no-input cache dir

执行：

    <py.exe> -3 -m pip --disable-pip-version-check --no-input cache purge
    <python.exe> -m pip --disable-pip-version-check --no-input cache purge

- `shell=False`；不拼接用户输入；不接受路径或额外参数。
- `cwd` 为解释器所在目录；stdin=DEVNULL；stdout/stderr=PIPE；CREATE_NO_WINDOW。
- 探测 15 秒、执行 300 秒；失败不重试；输出只保留末尾 4000 字符。
- 注入 `PIP_DISABLE_PIP_VERSION_CHECK=1`、`PIP_NO_INPUT=1`、`NO_COLOR=1`；不覆盖用户自己的 `PIP_CACHE_DIR`。

## 4. 安全不变量

- 提升进程拒绝执行；不请求 UAC。
- 找不到解释器、pip、缓存目录不可读、探测超时/非零退出：禁用或拒绝，不执行 purge。
- 默认 dry-run；必须 `--apply --confirm PIP_CACHE_PURGE`，GUI 必须勾选确认。
- `deleted_anything=false`；成功时 `external_command=true`，因为删除发生在 pip 进程内部。
- 不把 pip 缓存写成可回档；结果不进入隔离区四数字。
- 审计日志只写 JSONL 结果，不写缓存内容。

## 5. 结果与展示

- 状态展示：解释器路径、launcher 类型（py/python）、pip 版本、pip 自报缓存目录、缓存目录是否存在、固定 argv。
- 结果展示：状态、代码、退出码、耗时、stdout/stderr 末尾；明确“pip 可能重新下载依赖/需要联网”。
- 解释器或 pip 不可用时，GUI 的执行按钮禁用，预览仍显示原因。

## 6. 测试矩阵

1. `py.exe` 解析：固定 `-3`，argv 精确。
2. `python.exe` 解析：无 `-3`，argv 精确。
3. 找不到解释器：不可用，不执行。
4. pip 探测失败/超时：不可用，不执行 purge。
5. 提升：拒绝。
6. 未确认：拒绝。
7. 成功：调用一次，shell=False，deleted_anything=false，external_command=true。
8. 非零退出：failed，不重试。
9. 超时：timeout，不重试。
10. 输出截断 4000。
11. JSONL 审计。
12. 状态/结果 schema。
13. GUI 子页签存在、确认框未勾选时执行按钮不可用。
14. 不修改 npm 的 p322 测试与行为。

## 7. 明确不做

- 不自动安装/升级 pip。
- 不清理 `pip` 以外的 Python 缓存（如 `__pycache__`、虚拟环境）。
- 不解析 `pip cache purge` 的输出计算“释放字节数”。
- 不把 pip 缓存加入隔离区，不提供回档。