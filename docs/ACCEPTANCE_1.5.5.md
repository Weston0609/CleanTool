# 1.5.5 真机验收清单（发布前最后五道门）

本文件把 `docs/P3_3_CODE_REVIEW.md:94` 列出的剩余门槛转成可执行的验收步骤。全部为**人工/真机项**，代理在构建机上无法代替完成；每完成一项，在本文件末尾的记录表填一行，并把原始输出存到 `reports/p3-acceptance/`。

当前候选包（不要再改源码后复用本清单，改源码就要重建包并重新验收）：

- `release/CleanTool-1.5.5-p3.3-embed-win64.zip`
- 大小 15,473,013 B；SHA256 `d4940781432d3c61b89f27f7012aac9790166bea3b3f161425624a51fae435c5`；构建 2026-11-30T06:34:49Z；未签名
- 包内已通过的自动化项：361 tests OK、selfcheck OK、包外 smoke 12/12、16 页签 GUI、P3.2.1 合成闭环、npm/pip 伪造缓存 E2E、DO 只读 preview（详见 `docs/P3_3_IMPLEMENTATION.md` §6）

## 0. 每台机器先做的准备

1. 用资源管理器解压到普通目录，例如 `D:\Tools\CleanTool`；**不要**放 `C:\Windows`、`Program Files` 或受保护目录。
2. 校验 zip：`certutil -hashfile CleanTool-1.5.5-p3.3-embed-win64.zip SHA256`，结果必须与 `.zip.sha256` 一致。
3. 确认普通非管理员账户：`whoami /groups | findstr /i "S-1-16"` 不应出现 `High Mandatory Level`；`net session` 应失败（拒绝访问）。
4. 记录环境：`winver`、`systeminfo | findstr /i "OS 名称 系统型号"`、`whoami`、`echo %LOCALAPPDATA%`。
5. 版本自检：
   ```
   CleanTool.bat --version     -> cleantool 1.5.5-p3.3
   CleanTool.bat selfcheck     -> selfcheck: OK
   ```
6. 跑一次 `CleanTool.bat diagnostics --out diag-<machine>.json --json`，把导出的 JSON 存为证据；预览/导出内容中的 `deleted_anything` 必须为 `false`。
7. 用证据收集脚本 `build/acceptance_1_5_5.cmd`（复制到包根目录，与 `CleanTool.bat` 同级）：它只做只读检查——包内 `SHA256SUMS.txt` 全量校验、版本、selfcheck、diagnostics、npm/pip 状态、DISM/DO 只读 status+preview、C 盘空间、UAC 配置，并把全部输出写入 `acceptance-<计算机名>.txt`。脚本本身不执行任何清理、不提权。运行后先看 `files=… bad=0` 与 `cleantool 1.5.5-p3.3`；`selfcheck` 里若出现 `index_prune_failed ... WinError 5`，说明当前进程删不掉旧索引文件（ACL/安全软件），记录到证据里即可，不影响扫描与隔离。

## A. 普通桌面人工验收（GUI）

目的：证明双击 `启动.bat` 在真实桌面能启动、16 个页签可用、扫描只读、没有英文异常弹窗。

步骤：

1. 双击 `启动.bat`，等待窗口出现（标题应为 `C 盘清理助手 · 1.5.5-p3.3 · P2 放心区清理 + P3 官方维护 + npm/pip`）。
2. 确认页签共 16 个：风险摘要 / 清理 / 文件列表 / Top 50 / 全盘占用 / 谨慎区（只读）/ 谨慎区清理（P3.2.1）/ npm 缓存（P3.2.2）/ pip 缓存（P3.2.2）/ 隔离与回档 / 官方维护 / DO 缓存（P3.2.3）/ 规则库 / 路径检查 / 边界说明 / 支持与诊断。
3. 点“重新扫描”，等扫描完成；确认风险摘要数字出现、没有红色“数据目录不可写”横幅、没有 `OperationalError`/`PermissionError` 弹窗。
4. 依次点开 4 个扫描类页签各做一次只读操作（全盘占用选一个目录、谨慎区地图、P3.2.1 扫描、文件列表翻页），确认都能返回结果且不删除任何文件。
5. 关闭窗口；确认没有残留后台进程（任务管理器里 `python.exe` 退出）。

通过标准：16 页签齐全；扫描完成；无未捕获异常；关闭正常。失败时把 `%LOCALAPPDATA%\CleanTool\logs` 下最新日志一并留存。

## B. 真实 DO 清理：成功一次 + 取消一次

前提：把 UAC 恢复到默认提示级别（`ConsentPromptBehaviorAdmin=5`，重启生效）；确认当前普通账户能通过 UAC 提权。

> 2026-11-30 状态：machine-1 已恢复默认 UAC 提示，P3.1 DISM 的成功与取消两条路径已在该设置下重验通过（`20261130-145735-e7a10048`、`20261130-145747-8b075015`）；DO（P3.2.3）的两条路径仍未执行，B1/B2 待填。

### B1 成功路径

```
CleanTool.bat p323-status
CleanTool.bat p323-preview
CleanTool.bat p323-clean --apply --confirm DELIVERY_OPTIMIZATION_CACHE --wait
```

- 在 UAC 弹窗点“是”；
- 期望最终 `status=completed`、`exit_code=0`（或 Microsoft 文档允许的等价成功码）；`deleted_anything` 恒为 `false`，因为它只统计工具自己的移动/删除原语，不把外部 cmdlet 的清理量算进来；
- 记录 `p323-status` 执行前后的 `running`/`last_result` 变化。

### B2 取消路径

再次执行同一条命令，在 UAC 弹窗点“否”：

- 期望 `status=cancelled`，`message` 含“用户取消了 UAC 提权”；
- 不留下 `running=true` 的卡死状态：随后 `p323-status` 应回到 `idle`；
- 事件日志/状态文件里不应出现半截命令。

通过标准：两条路径都符合上述期望；GUI 的 DO 页签同样点一次“预览”和“执行”（成功或取消任选其一，另一条可只用 CLI）。**注意：这是真实删除 Delivery Optimization 缓存，只影响 Windows 更新分发缓存，不影响个人文件。**

## C. 真实 npm/pip 缓存受控验证

前提：在测试账户下，缓存里已有可丢弃内容；记录清理前的体积。

> 2026-11-30 状态：machine-1 已各执行一次并核对（npm `exit 0`/702 ms、`_cacache` 移除；pip `exit 0`/530 ms、`Files removed: 1127`），C1/C2 记为 pass；其它机器或其它版本布局仍需复测。

### C1 npm

先 `npm cache verify` 记录清理前的 size / content count；`CleanTool.bat p322-status` 应显示非空的 `node.exe`、`npm-cli.js` 与推断缓存目录；`CleanTool.bat p322-clean`（不 `--apply`）只预览固定命令与缓存目录。

```
npm cache verify
CleanTool.bat p322-status
CleanTool.bat p322-clean
CleanTool.bat p322-clean --apply --confirm NPM_CACHE_CLEAN
npm cache verify
```

期望：`status=completed`、`exit_code=0`、`external_command=true`、`deleted_anything=false`；审计日志 `%LOCALAPPDATA%\CleanTool\logs\p322.log` 有本次记录；清理后 content count 应为 0 或显著下降。清理后 `npm install` 应仍能正常工作（会重新下载依赖，这属于预期）。

### C2 pip

```
py -m pip cache info
CleanTool.bat p322-pip-status
CleanTool.bat p322-pip-clean
CleanTool.bat p322-pip-clean --apply --confirm PIP_CACHE_PURGE
py -m pip cache info
```

期望：`status=completed`、`exit_code=0`、`stdout_tail` 含 `Files removed: N`；审计日志 `p322-pip.log` 有记录；之后 `py -m pip download --no-deps <任意小包>` 能成功。

通过标准：两条命令都返回 0；清理前后体积有可解释变化；真实缓存之外的文件（如项目 `node_modules`、虚拟环境）未被触碰。**不要**在有他人正在构建的机器上执行。

## D. 第二台机器

要求：与构建机不同的 Windows 版本或不同主机（Win10 22H2 / Win11 22H2 各一台最理想），普通非管理员账户；建议其中一个用户名含空格或非 ASCII 字符，以覆盖路径编码。

在第二台机器上重跑：第 0 节全部、A 全部、B1（成功路径一次）、C1/C2 各一次。把结果写成 `reports/p3-acceptance/machine-2.md`，格式参照 `reports/p3-acceptance/machine-1.md`。

通过标准：A、B1、C1、C2 全部 pass，且 `tool_version=1.5.5-p3.3`、`host_fingerprint` 与 machine-1 不同。

## E. 签名（可选但发布必需）

1. 准备代码签名证书（OV/EV 均可；EV 免 SmartScreen 预热）。
2. 对 `python.exe`、`pythonw.exe`、`CleanTool.bat` 涉及的 exe 与最终 zip 内的可执行文件签名，再重打 zip 并重算 SHA256。
3. 签名后用 `signtool verify /pa /v <file>` 验证；在干净机器上双击确认 SmartScreen 不再拦截。
4. 若签名后 hash 改变，必须同步更新 `.zip.sha256`、`.embed-build.json`、`docs/P3_3_IMPLEMENTATION.md` §6、`docs/RELEASE_NOTES_1.5.5.md` 与 `SHA256SUMS.txt`，并重新跑一次第 0 节。

## 记录表

| 门 | 机器 | 日期 | 结果 | 证据文件 | 备注 |
| --- | --- | --- | --- | --- | --- |
| 0 包校验/自检 | 构建机 | 2026-11-30 | pass | `docs/P3_3_IMPLEMENTATION.md` §6 | 代理已验证 zip hash、selfcheck、包内 smoke 与三项包内 E2E |
| A 普通桌面 GUI | machine-1 | 2026-11-30 | 部分 pass | `reports/p3-acceptance/machine-1-1.5.5.md` §1 | 16 页签、扫描完成；全盘占用/谨慎区只读操作与关窗检查待补 |
| P3.1 DISM 成功 + UAC 取消 | machine-1 | 2026-11-30 | pass | `reports/p3-acceptance/machine-1-1.5.5.md` §2 | `e7a10048` completed/exit 0；`8b075015` cancelled/未启动 |
| B1 DO 成功 | machine-1 | 待填 | 待填 | | 需 UAC=5 |
| B2 DO 取消 | machine-1 | 待填 | 待填 | | |
| C1 npm 真实缓存 | machine-1 | 2026-11-30 | pass | `reports/p3-acceptance/machine-1-1.5.5.md` §3 | exit 0/702 ms；`_cacache` 已移除，`_npx` 27 MB 为 npm 自身不清的独立缓存 |
| C2 pip 真实缓存 | machine-1 | 2026-11-30 | pass | `reports/p3-acceptance/machine-1-1.5.5.md` §4 | exit 0/530 ms；`Files removed: 1127`，HTTP 缓存 0 B |
| D 第二台机器 | machine-2 | 待填 | 待填 | | |
| E 签名 | — | 待填 | 待填 | | |

全部 pass 之前，1.5.5 只能称“内部候选包”。已完成的 machine-1 证据见 `reports/p3-acceptance/machine-1-1.5.5.md`，不得对外分发；README 与发布说明中的“未签名/未真机验收”表述保持不变。

## 回滚

若某项失败且需要回退：`release/archive/1.5.4/` 与 `release/archive/1.5.3/` 保留历史包；回退只换包，不迁移 `%LOCALAPPDATA%\CleanTool` 数据（1.5.4/1.5.5 schema 相同）。失败项修好后必须重建包并重新执行本文档全部门，不能只重跑失败项。
