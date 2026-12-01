# P2.4 三机演练（公测硬门槛）

本文件是 P2 公测前的真实环境验证记录。它回答一个问题：

> 在三台彼此独立的 Windows 机器上，“扫描 → 隔离 → 回档 → 到期 → 释放”是否 100% 成功，且没有红/黄/未知文件被操作？

**当前状态：0.9.7-p2.4 验证中（1/3，仅 machine-1）。** 0.9.7 内置了 P2.5 测试工具，并修复了包装层报告标签；0.9.4/0.9.5 的 gate 只代表上一版本，已归档，不计入 0.9.7 gate。0.9.7 必须重新集齐三台不同机器。

## 1. 为什么必须是三台不同机器

P2 的隔离依赖同盘 MoveFileExW、真实用户 `%LOCALAPPDATA%`、NTFS 权限和 Windows 版本差异。同一台机器重复跑只能证明代码可重复，不能证明环境兼容。因此 `tools/verify_drills.py` 同时要求：

- 至少 3 份 `pass=true` 的 `cleantool.p2.drill.v1` 报告；
- 每份报告的 `tool_version` 与 `--expected-version` 完全一致（默认当前构建的 `TOOL_VERSION`）；
- `machine_label` 至少 3 个不同值；
- `host_fingerprint` 至少 3 个不同值（MachineGuid + 主机名的 SHA256，报告里不出现主机名）；
- 每份报告都包含成功的 `p2_release_apply`，且 `deleted_anything=true`。

缺任何一项，gate 就是失败；不能把 P2.4 标成“全部完成”。

## 2. 机器要求

每台机器必须满足 P2 环境门禁（`cleantool/p2.py` 的 `inspect_environment`）：

- Windows 10 22H2（build >= 19045）或 Windows 11 22H2（build >= 22621），x64；
- **普通非管理员账户**，非域/Azure AD，单活动会话；
- 系统盘 C: 为固定 NTFS，`%LOCALAPPDATA%` 在 C:；
- 不是被 P2 标记为不支持的虚拟机/沙盒（BIOS 明确标记时 P2 会禁用清理）；
- 有至少约 30 KB 空闲空间给合成文件和隔离区。

如果 `whoami /groups | findstr /i "S-1-16"` 显示 `High Mandatory Level` 或 `net session` 返回成功，说明当前窗口仍是管理员提升令牌，不能用于本演练；换标准账户，不要关闭 UAC 或修改门禁。

## 3. 每台机器执行

### 3.1 校验便携包

构建机已经生成方案 B 包：

    release\CleanTool-0.9.7-p2.4-embed-win64.zip

包哈希以发布页/同目录 `.zip.sha256` 与 `.embed-build.json` 为准；本文件在包内，不能写死自身 zip 的哈希（写死后重新打包会立刻过期）。把 zip 与 `.zip.sha256` 一起复制到测试机，先校验：

    Get-FileHash .\CleanTool-0.9.7-p2.4-embed-win64.zip -Algorithm SHA256

与 `.zip.sha256` 不一致就不要解压运行。解压后（不需要安装 Python；不要单独运行 `python.exe` 当入口）：

    .\CleanTool.bat --version
    .\CleanTool.bat selfcheck
    .\CleanTool.bat diagnostics --log-lines 20

确认版本为 `cleantool 0.9.7-p2.4`、selfcheck 输出 `selfcheck: OK`、诊断输出 `deleted_anything=false`，再双击 `启动.bat` 打开 GUI 做一次只读扫描烟测；在“隔离与回档”页确认“可释放时间（本地）”列存在。未签名包出现 SmartScreen 是预期现象；不要通过关闭 Defender 来绕过。

### 3.2 运行自动化演练

自动化演练使用包内 `tools/run_drill.py`，由 `run-drill.bat` 调用包内 `python.exe`；测试机**不需要安装 Python**，也不是 exe 的隐藏参数。它只在以下位置创建合成文件：

    %LOCALAPPDATA%\Temp\CleanTool-Drill\<run_id>\

隔离区、索引和缓存也在专用前缀下：

    %LOCALAPPDATA%\CleanTool\drill-quarantine\<run_id>\
    %LOCALAPPDATA%\CleanTool\drill-index\<run_id>\
    %LOCALAPPDATA%\CleanTool\drill-cache\<run_id>.json

测试机不需要打开命令行：在解压目录双击 `生成演练报告.bat`。脚本会用包内 `python.exe` 生成一个不含计算机名的稳定标签（`machine-<哈希>`），把报告写到：

    reports\drills\machine-<哈希>.json

同一台机器重复运行会得到同一个标签，不会增加 gate 的独立机器数。内部调试仍可使用 `run-drill.bat --label ... --out ...`，但公测收报告以 `生成演练报告.bat` 为准；不要手改报告里的 label 或文件内容。

演练步骤与断言：

1. 创建 3 个合成文件（4096 / 8192 / 12288 B），逐个用完整规则库分类，必须命中 `GREEN-USER-TEMP` 且 `deletable=true`；
2. p2_scan 只读扫描，必须 `mode=p2_cleanup`、`status=complete`；
3. 从 P2 候选里按完整路径找回 3 个 record_id；
4. p2_plan 必须 `planned`，且正好 3 项；
5. 执行隔离，3 个源文件消失，隔离目标存在且大小一致，`deleted_anything=false`；
6. 立即回档，3 个源文件恢复，逐个 SHA256 与创建时一致；
7. 再次隔离，确认可以重复操作；
8. p2_due 在 `retention_days=0` 下必须列出这 3 条；这是模拟 72 小时到期，不是产品默认；
9. `p2_release(confirm="释放", apply=True)` 必须成功，`bytes_released=24576`，这 3 条状态变为 `purged`，源文件不存在；
10. 只有全部通过，报告才写 `pass=true`。

演练失败时，报告仍会落盘并写 `failure`；对仍处于 `quarantined` 的条目会尝试一次 best-effort restore。失败报告不计入 gate。

### 3.3 记录

每台机器保留：

- 报告：`reports\drills\<label>.json`（或 `<label>-<run_id>.json`）
- 包哈希：`release\CleanTool-0.9.7-p2.4-embed-win64.zip.sha256`
- 执行人、机器用途、Windows 版本、时间（可写在内部记录里；报告本身已有 fingerprint 与时间）

报告写出前由 `tools/run_drill.py` 自动脱敏：包根写 `<package>`，用户临时目录写 `%LOCALAPPDATA%`，用户目录写 `%USERPROFILE%`，路径中等于账户名的组件写 `%USERNAME%`，主机名写 `<hostname>`；`policy.path` 固定写成 `<package>\release\p2_allowlist.json`，不会带出 `xwechat_files\wxid_...`。仍然不要手工往报告里补用户名、真实文件路径或主机名。当前报告只包含合成文件路径（已占位化）、隔离区占位路径和指纹哈希。

## 4. 汇总验证

在构建机收集三份报告后（源码树用 `python tools/verify_drills.py`；包内用 `verify-drills.bat`）：

    python tools/verify_drills.py --dir reports/drills --require 3 --expected-version 0.9.7-p2.4

或：

    verify-drills.bat --dir reports\drills --require 3 --expected-version 0.9.7-p2.4

`--expected-version` 默认就是当前构建的 `TOOL_VERSION`，显式写出来是为了在命令历史里留下“这次 gate 验的是哪个版本”。报告版本不符会 fail，例如旧 0.9.5 报告对 0.9.7 gate 会得到：

    tool_version mismatch: '0.9.5-p2.4' != '0.9.7-p2.4'

通过时输出：

    3/3 machines passed; three distinct labels and fingerprints present

退出码 0。否则退出码 1，并显示缺几份、是否重复机器、哪些报告版本不符。

## 5. 当前证据

### 5.1 0.9.7-p2.4（当前 1/3）

| 项目 | machine-1 |
|---|---|
| machine_label | machine-5bc1aa077016（哈希标签，不含计算机名） |
| host_fingerprint 前缀 | a3dae1848260 |
| run_id | 20261126-203759-8d094a69 |
| scan_id | 20261126-203800-fde22c44 |
| 扫描 | 63 files / 20,430,562 B，coverage=complete |
| 计划 | 3 项 / 24,576 B |
| 回档 | 3/3 SHA256 一致 |
| 释放 | 24,576 B，3 条 purged |
| 证据 | `reports/drills/machine-1.json` |

当前 gate 未通过：`python tools/verify_drills.py --dir reports/drills --require 3 --expected-version 0.9.7-p2.4` 输出 1/3；machine-4、machine-5 待补。machine-1 报告生成于 12:37；最终包在同日 13:02 重建，只把两个定位 bat 从 LF 改为 CRLF 并更新文档，cleantool/、rules/、schemas/、allowlist 未变；报告仍是同一业务代码。0.9.7 的包在打包冒烟后清理了 `__pycache__`，因此不携带 pyc；包根内置 `生成演练报告.bat`、`生成测试文件.bat`、`定位演练文件.bat`、`定位并隔离演练文件.bat`、`测试工具说明.txt`。

### 5.2 0.9.4-p2.4 历史 3/3（仅审计，不计入 0.9.7 gate）

三份报告均 `pass=true`、10 个 step 全部 ok，`tool_version=0.9.4-p2.4`，`policy.path=<package>\release\p2_allowlist.json`，`deleted_anything=true` 只出现在释放步骤。

| 项目 | machine-1 | machine-4 | machine-5 |
|---|---|---|---|
| host_fingerprint 前缀 | a3dae1848260 | 5cb62be88aeb | 4e41a42786d2 |
| 机器 | 构建机 | 独立测试机 | 新测试机 |
| run_id | 20261125-001014-72f5eb3e | 20261125-002758-718bec79 | 20261125-005016-68d5b5c2 |
| scan_id | 20261125-001014-271488b6 | 20261125-002758-bea894f1 | 20261125-005016-515060bb |
| 扫描 | 63 files / 20,430,562 B，coverage=complete | 10,379 files / 1,378,914,118 B，coverage=partial | 61 files / 4,176,273 B，coverage=partial |
| 计划 | 3 项 / 24,576 B | 3 项 / 24,576 B | 3 项 / 24,576 B |
| 回档 | 3/3 SHA256 一致 | 3/3 SHA256 一致 | 3/3 SHA256 一致 |
| 释放 | 24,576 B，3 条 purged | 24,576 B，3 条 purged | 24,576 B，3 条 purged |
| 证据 | `reports/drills/archive-0.9.4/machine-1.json` | `reports/drills/archive-0.9.4/machine-4.json` | `reports/drills/archive-0.9.4/machine-5.json` |

gate 结果已存为 `reports/drills/archive-0.9.4/gate-0.9.4.json`：

    3/3 machines passed; three distinct labels and fingerprints present

coverage=partial 来自用户 Temp 下的正常权限拒绝，不是演练中断；扫描状态仍是 complete。这不影响 3 个合成文件的精确断言。

### 5.3 0.9.3-p2.4 历史证据（仅审计，不计入本 gate）

0.9.3 只完成 machine-1（1/3），报告在 `reports/drills/archive-0.9.3/machine-1-0.9.3.json`。0.9.3 在自定义 `%TEMP%` 的机器上会因 `GREEN-USER-TEMP-ENV` 锚点缺失而启动失败，因此被 0.9.4 替代；0.9.3 的 1/3 不证明 0.9.4。

### 5.4 0.9.2-p2.4 历史证据（仅审计，不计入本 gate）

三份报告均来自 0.9.2-p2.4 包，均通过 10 个 step；gate 结果已存为 `release/archive/0.9.2-p2.4/gate/gate-0.9.2.json`。

| 项目 | machine-1 | machine-2 | machine-4 |
|---|---|---|---|
| host_fingerprint 前缀 | a3dae1848260 | 4733cb46e39a | 5cb62be88aeb |
| 工具版本 | 0.9.2-p2.4 | 0.9.2-p2.4 | 0.9.2-p2.4 |
| run_id | 20261124-183656-44bc72a9 | 20261124-184213-2d4dde11 | 20261124-201635-3c1951a3 |
| 回档 | 3/3 SHA256 一致 | 3/3 SHA256 一致 | 3/3 SHA256 一致 |
| 释放 | 24,576 B，3 条 purged | 24,576 B，3 条 purged | 24,576 B，3 条 purged |
| 证据 | `release/archive/0.9.2-p2.4/reports/machine-1.json` | `release/archive/0.9.2-p2.4/reports/machine-2.json` | `release/archive/0.9.2-p2.4/reports/machine-4.json` |

**标签说明：** machine-2 的报告 label 是 machine-2，但它的 host_fingerprint 与 0.9.1 归档里的旧 machine-3 相同（4733cb46e39a...），说明这两份报告来自同一台物理机。0.9.2 gate 按“本次报告的 label + 指纹”判重，三份仍是三个不同 label 与三个不同指纹。0.9.4/0.9.5 轮次使用 machine-1、machine-4、machine-5；0.9.7 起包装层改用 machine-<哈希> 标签，仍然按 label + 指纹判重。不要手改报告里的 label 或指纹。

## 6. 失败尝试与门槛结论

- 0.9.4 的 machine-5 前三次都因为以管理员权限运行被 P2 环境门禁拒绝（`elevated=true`，只完成 `create_synthetic_files`，未扫描/隔离/删除）。其中一次 label 误写成 machine-2；后来改用标准账户并以 `--label machine-5` 重跑才通过。失败尝试不计入 gate，也不能通过改 label 或改 JSON 伪造。三次失败 JSON 在整理文件名时被覆盖，未保留；run_id 与原因记录在 `reports/drills/archive-failed-0.9.4/README.txt`，不得据此重建报告。
- 0.9.4-p2.4 三机硬门槛曾达成（3/3），但该 gate 因 GUI 回调缺陷已作废；三份报告只作历史审计。
- **0.9.7-p2.4 当前 1/3，尚未通过**：只有 machine-1 通过，machine-4、machine-5 待补；补齐前不得进入 P2.5 公测。
- 0.9.5 的 1/3 已归档，只作历史审计，不能顶替 0.9.7。
- 下一步是把 0.9.7 包发给 machine-4、machine-5，双击 `生成演练报告.bat` 生成报告；3/3 通过后才更新最终包与公测材料。
