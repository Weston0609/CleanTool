# P3.2.3 实现：Delivery Optimization 官方缓存清理

- 状态：**1.5.0-p3.2.3 源码实现完成，候选包已构建并验证**
- 日期：2026-11-30
- 规格：[P3_2_3_SPEC.md](P3_2_3_SPEC.md)
- 范围：只做 Delivery Optimization（DO）官方 cmdlet；Windows Update 下载缓存与 Windows.old 仍不实现
- 版本：`cleantool 1.5.0-p3.2.3`

---

## 1. 为什么选 DO

P3.2.3 候选里有三个对象：Windows Update 下载缓存、Delivery Optimization、Windows.old。只有 DO 有 Microsoft 文档化、可在目标系统上探测的 PowerShell 入口：

- `Get-Command Delete-DeliveryOptimizationCache` 可用；
- `Delete-DeliveryOptimizationCache -Force` 删除 eligible 的 DO 缓存与持久数据；
- 默认不删除 pinned 文件；本工具**不使用** `-IncludePinnedFiles`；
- 删除不可撤销。

Windows Update 的 `SoftwareDistribution\Download` 与 Windows.old 仍没有本项目验证过的稳定官方 CLI/API。停服务后删目录、cleanmgr 注册表技巧、直接删除 Windows.old 都违反既有边界，因此继续不提供按钮。

文档：https://learn.microsoft.com/en-us/powershell/module/deliveryoptimization/delete-deliveryoptimizationcache

---

## 2. 不变量

1. P0 四区不变：RED > YELLOW > GREEN > UNKNOWN；未知永远保护。
2. DO 结果不进入四个隔离数字，不写绿色/黄色隔离区，不参与 72 小时回档承诺。
3. 永久删除普通文件的唯一入口仍是 `cleantool/purge.py`；`cleantool/p323.py` 没有删除/移动原语。
4. 主程序保持普通权限；只有 Microsoft 签名的 `powershell.exe` 通过 UAC 提权。
5. 每次执行单独 UAC；UAC 被禁用、管理员免提示、当前进程已提升，一律 fail-closed。
6. 不自动运行、不建计划任务、不重试、不取消正在运行的提权进程。
7. 不接受路径、通配符、FileId 或自定义命令；操作 ID 是闭集。
8. UI/CLI 必须明确写“不可回档”，不得与 3 天回档混用。

---

## 3. 固定操作

```text
operation_id: DELIVERY_OPTIMIZATION_CACHE
exe:          %SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe
arguments:    -NoLogo -NoProfile -NonInteractive -Command
              $ErrorActionPreference='Stop'; Delete-DeliveryOptimizationCache -Force
```

- 无 shell；由 `ShellExecuteExW(verb="runas")` 启动。
- 退出码 0 才算完成；非 0 为失败，不解码成成功。
- UAC 取消（1223）记为 cancelled，不是成功。
- 只记录退出码、起止时间、C: 可用空间 before/after 与观测差值；不承诺释放量。

---

## 4. 代码结构

新增 `cleantool/p323.py`：

- 常量：`P323_OPERATION_ID`、`P323_STATE_SCHEMA`、`P323_PREVIEW_SCHEMA`、`P323_RESULT_SCHEMA`、`P323_STATE_DIR_NAME`。
- 复用 `cleantool/p3.py` 的 `system32_dir()`、`is_elevated()`、`uac_prompt_policy()` 与可用空间读取。
- `_run_probe()`：固定 argv、20 秒、`CREATE_NO_WINDOW`、无 shell，只执行 `Get-Command`。
- `_environment(*, probe=None)`：返回 `elevated`、`powershell_path`、`cmdlet_available`、`can_run`、`reasons`。原因码：`NOT_WINDOWS`、`POWERSHELL_NOT_FOUND`、`ALREADY_ELEVATED`、`UAC_DISABLED`、`UAC_PROMPT_DISABLED`、`UAC_POLICY_UNKNOWN`、`CMDLET_UNAVAILABLE`。
- `P323Service(*, state_dir=None, launcher=None, probe=None, free_space=None, on_finish=None)`：`preview()`、`status()`、`wait()`、`start(operation_id, *, confirmed=False)`。
- 状态目录默认 `%LOCALAPPDATA%\CleanTool\p323`；文件 `p323-state.json`、`p323-history.jsonl`、`p323.log`。
- 状态：`idle` / `starting` / `running` / `completed` / `failed` / `cancelled` / `unknown`。
- intent-first：先写状态再启动；状态目录不可写返回 `STATE_UNWRITABLE`，不启动。
- 崩溃遗留 `starting`/`running` 在下次构造时标 `unknown`，不自动重试。

---

## 5. 服务接入

`cleantool/service.py`：

- `ScanService.__init__` 新增 `p323_state_dir`、`p323_launcher`、`p323_probe`。
- `self._p323 = P323Service(..., on_finish=self._on_p323_finish)`。
- `_on_p323_finish` 释放 `ScanCoordinator` 的 cleanup 槽。
- `p323_preview()`、`p323_status()`、`p323_start(operation_id, *, confirmed)`。
- 扫描忙 -> `SCAN_IN_PROGRESS`；cleanup 槽忙 -> `CLEANUP_IN_PROGRESS`；非 `started` 立即释放槽。
- `describe()` 的 capabilities 新增 `delivery_optimization=True`。

---

## 6. CLI

```text
p323-status   只读状态（不执行 PowerShell）
p323-preview  只读预览（探测 cmdlet，不执行删除）
p323-clean    默认预览；--apply --confirm DELIVERY_OPTIMIZATION_CACHE 才执行
```

- `--wait` 可等待后台操作结束，`--timeout` 默认 1800 秒。
- 成功/已启动退出 0；拒绝、失败、取消退出 1。
- 文本输出包含“不可回档”“不会进入四个数字”“pinned 文件保留”。

---

## 7. GUI

在“官方维护”之后新增“DO 缓存（P3.2.3）”页签（当前共 16 页签）：

- 固定命令、环境检查、C: 可用空间、状态；
- 一个确认勾选框：“我明白此操作不可回档，且可能重新下载更新”；
- “以管理员身份运行 DO 清理”按钮；
- 只读结果框；
- 无路径输入、无通配符、无自定义命令、无取消按钮。

运行期间按钮禁用；关闭窗口时若 DO 正在运行，与 DISM 一样阻止关闭。

---

## 8. 测试与验证

- 新增 `tests/test_p323.py` 19 项：固定参数（无 `-IncludePinnedFiles`）、未知操作、缺确认、完成持久化、非 0 失败、UAC 取消、崩溃恢复 `unknown`、状态目录不可写、已提升拒绝、UAC 禁用/免提示拒绝、cmdlet 缺失拒绝、全部可用、schema 校验、模块无删除/移动原语且仅一处 `subprocess.run`、CLI 固定 choices 与缺确认、ScanService 槽释放、缺确认不占槽。
- 全量 `python -m unittest discover -s tests`：**344 tests OK (skipped=1)**。
- `selfcheck`：OK，red=66 yellow=20 green=89 total=175 operations=6。
- `--version`：`cleantool 1.5.0-p3.2.3`。
- 本机 `p323-status`：state=idle、running=false、operation 固定、`deleted_anything=false`。
- 本机 `p323-preview`：cmdlet_available=true；但 `ConsentPromptBehaviorAdmin=0`，返回 `UAC_PROMPT_DISABLED`，`can_run=false`。因此本机没有执行真实 DO 删除，也不能声称真机 DO 成功。
- 未在测试中执行真实 `Delete-DeliveryOptimizationCache`；launcher/probe 全部注入。

---

## 8.1 1.5.0-p3.2.3 候选包

- 包：`release/CleanTool-1.5.0-p3.2.3-embed-win64.zip`；15,471,676 B；SHA256 `17987dab0868e3ba5eb34ab1311526b95550fe7a38bcf53f57a4b9cd61fc649f`；构建时间 2026-11-29T16:04:52Z；未签名。
- zip 1,390 个条目；无 `__pycache__`/`.pyc`、无 `tools/`/`reports/`；`SHA256SUMS.txt` 1,389 行，`sha256sum -c` 全部通过。
- 包外 `tools/smoke_embeddable.py`：ok=true、errors=[]、deleted_anything=false；11/11 通过，含版本 1.5.0-p3.2.3、selfcheck、坏 manifest fail-closed、diagnostics、Tk 8.6、P2 策略 82 条与 rules_hash。
- 包内 `p323-status`：state 正常、`deleted_anything=false`；`p323-preview`：cmdlet_available=true、本机 `UAC_PROMPT_DISABLED` 时 `can_run=false`；`p323-clean` 默认预览退出 0，未执行删除。
- 包内 GUI 构造 16 页签，含“DO 缓存（P3.2.3）”；包内 README.txt/SUPPORT.md 与源码 docs 字节一致。
- 1.4.0 已归档到 `release/archive/1.4.0/`；release 根只剩 1.5.0 一套。

---

## 9. 本机限制与真机验收前提

本机 UAC 被设置为“不提示直接提升”（`ConsentPromptBehaviorAdmin=0`），工具正确地 fail-closed。若要在真机验收 DO：

1. 由用户在 Windows 设置中恢复默认 UAC（每次提示），并重启/注销；
2. 用普通权限从资源管理器启动 `启动.bat`；
3. 确认页面环境检查通过；
4. 勾选确认后运行；
5. 记录退出码、C: 可用空间变化与状态文件。

工具本身不修改 UAC 策略，也不提供绕过。

---

## 10. 明确不做

- Windows Update 下载缓存、Windows.old；
- `-IncludePinnedFiles`；
- 清理普通文件、浏览器缓存、聊天数据、Program Files；
- 在提权进程中清理普通文件；
- 自动运行、计划任务、自动重试、取消运行中的提权进程。
