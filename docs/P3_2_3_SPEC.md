# P3.2.3 规格：Delivery Optimization 官方缓存清理

- 状态：**源码已实现并验收（2026-11-30），1.5.0-p3.2.3 候选包已构建并验证**
- 日期：2026-11-30
- 范围：只做 Delivery Optimization（DO）缓存；Windows Update 下载缓存与 Windows.old 不在本次范围
- 前置：[P3_2_SPEC.md](P3_2_SPEC.md) 的 P3.2.3 候选条目；P3.1 的固定 DISM 官方维护已冻结

---

## 1. 为什么只先做 DO

Windows 更新缓存与 Windows.old 目前没有经过本项目验证的、稳定的 Microsoft 官方 CLI/API 入口。直接停服务删目录、改注册表调用 cleanmgr、或删除 Windows.old 都违反 P0/P3 的硬边界，因此不进入本次实现，也不提供按钮。

Delivery Optimization 有 Microsoft 文档化的 PowerShell cmdlet：

- `Get-Command Delete-DeliveryOptimizationCache` 在目标 Windows 上存在；
- `Delete-DeliveryOptimizationCache -Force` 删除 DO 缓存中的 eligible 文件；
- 默认不删除 pinned 文件；只有显式 `-IncludePinnedFiles` 才包含 pinned；
- 删除不可撤销；
- 文档：https://learn.microsoft.com/en-us/powershell/module/deliveryoptimization/delete-deliveryoptimizationcache

本工具**不使用** `-IncludePinnedFiles`，也不接受 FileId、路径、通配符或自定义命令。

---

## 2. 不变量

1. P0 四区不变：RED > YELLOW > GREEN > UNKNOWN；未知永远保护。
2. DO 结果不进入四个隔离数字；不写 P2/P3.2.1 隔离区；不参与 72 小时回档承诺。
3. 永久删除普通文件的唯一入口仍是 `cleantool/purge.py`；本模块没有 `os.remove`、`os.unlink`、`shutil.rmtree`、`DeleteFileW`、`RemoveDirectoryW`、`MoveFileExW`。
4. 主程序保持普通权限；只有 Microsoft 签名的 `powershell.exe` 通过 UAC 提权，运行固定 cmdlet。
5. 每次执行都需要独立 UAC；UAC 被禁用、管理员免提示、当前进程已提升，均 fail-closed 禁用。
6. 不自动运行、不建计划任务、不重试、不取消正在运行的提权进程。
7. 不接受用户输入拼接进命令；没有路径/参数输入框；操作 ID 是闭集，只有一个值。
8. 删除不可回档；UI 必须明确写出“不可回档”，不得与 3 天回档混用。

---

## 3. 固定操作

```text
operation_id: DELIVERY_OPTIMIZATION_CACHE
exe:          %SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe
arguments:    -NoLogo -NoProfile -NonInteractive -Command
              $ErrorActionPreference='Stop'; Delete-DeliveryOptimizationCache -Force
```

- 不使用 shell；PowerShell 由 `ShellExecuteExW(verb="runas")` 启动。
- 运行中不可取消；关闭主窗口不终止已提升进程。
- 只删除未 pinned 的 DO 缓存；pinned 文件保留。
- 退出码 0 才视为完成；非 0 为失败，不显示成功。
- 输出/状态只记录退出码、起止时间、C: 可用空间 before/after 与观测差值；不承诺具体释放量。

---

## 4. 服务与状态

新增 `cleantool/p323.py`：

- `P323_OPERATION_ID = "DELIVERY_OPTIMIZATION_CACHE"`
- `P323_RESULT_SCHEMA = "cleantool.p323.operation.v1"`
- `P323_STATE_SCHEMA = "cleantool.p323.state.v1"`
- `P323Service(state_dir=None, launcher=None, probe=None, free_space=None, on_finish=None)`
- `preview()`：只读环境检查，探测 cmdlet 是否存在；返回命令、环境原因、C: 可用空间。
- `status()`：读取状态文件，不执行 PowerShell、不探测 cmdlet。
- `start(operation_id, confirmed=False)`：只接受固定 ID 和显式确认；intent-first 写状态；后台启动。
- 状态：idle / starting / running / completed / failed / cancelled / unknown。
- 启动前若状态目录不可写，返回 `STATE_UNWRITABLE`，不启动。
- 崩溃后遗留 starting/running 在下次构造时标为 unknown，不自动重试。

环境检查顺序：

1. Windows；
2. powershell.exe 存在（从 Windows API 解析 System32，不信任环境变量）；
3. 当前进程未提升；
4. UAC 策略允许每次提示；
5. `Delete-DeliveryOptimizationCache` 可用。

任一项不满足：`can_run=false`，UI 禁用按钮，CLI 返回非 0。

---

## 5. CLI

```text
p323-status   只读状态（不执行）
p323-preview  只读预览（探测 cmdlet，不执行）
p323-clean    默认预览；--apply --confirm DELIVERY_OPTIMIZATION_CACHE 才执行
```

- `--state-dir` 仅用于测试/诊断。
- 成功/已启动退出 0；拒绝、失败、取消退出 1。
- 文本输出必须显示“不可回档”“不会进入四个数字”“pinned 文件保留”。

---

## 6. GUI

在“官方维护”页之后新增“DO 缓存（P3.2.3）”页签：

- 固定命令展示（只读）；
- 环境检查结果；
- 一个确认勾选框：“我明白此操作不可回档，且可能重新下载更新”；
- “以管理员身份运行 DO 清理”按钮；
- 只读结果框；
- 无路径输入、无通配符、无自定义命令、无取消按钮。

运行期间按钮禁用；状态栏提示不要关闭窗口。关闭窗口时若 DO 正在运行，与 DISM 一样阻止关闭。

---

## 7. 验收

- 全量测试通过；`selfcheck` 四区计数不变。
- 新增测试覆盖：固定参数、无删除原语、未知操作拒绝、缺确认拒绝、当前已提升拒绝、UAC 禁用拒绝、cmdlet 缺失拒绝、UAC 取消不算成功、非 0 退出不算成功、崩溃恢复 unknown、状态目录不可写、CLI 缺确认不启动。
- 不允许在测试中执行真实 `Delete-DeliveryOptimizationCache`；launcher/probe 全部注入。
- 构建 1.5.0 候选包后再做包内状态检查与 GUI 构造冒烟；真实清理只能由用户在普通权限 GUI 中显式确认后触发。

---

## 8. 明确不做

- Windows Update 下载缓存（无已验证官方入口）；
- Windows.old（无已验证官方入口）；
- `-IncludePinnedFiles`；
- 清理普通文件、浏览器缓存、聊天数据、Program Files；
- 在提权进程中清理普通文件；
- 自动运行、计划任务、自动重试。
