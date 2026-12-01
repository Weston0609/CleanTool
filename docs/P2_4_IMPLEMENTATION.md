# P2.4 实现与验证（便携包、日志/诊断、三机演练）

版本：0.9.4-p2.4（历史实现记录：自定义 TEMP 锚点修复 + 0.9.3 日期展示）  
状态：0.9.4 的 3/3 gate **已因 `_p2_confirm_var` GUI 回调缺陷作废**；当前 P2.4 验证包是 0.9.7-p2.4，gate 1/3（仅 machine-1），machine-4/machine-5 待重跑。0.9.2/0.9.3 的报告仅作历史审计。  
范围：只做 P2.4；不改 P0 四区、不改 P2 allowlist（仍 82 条）、不新增删除原语、不新增 MoveFileEx 调用点。

## 1. 本阶段交付

- 便携 one-folder 构建（方案 B）：tools/build_embeddable.py，官方 CPython 3.12.6 embed-amd64 + 本工具可读源码 + .bat，输出 release/CleanTool-0.9.4-p2.4-embed-win64/、zip、zip.sha256、SHA256SUMS.txt、.embed-build.json。
- 单入口：app_main.py。无参数隐藏控制台并启动 GUI；有参数走 CLI。main.py 与 cleantool/__main__.py 也先初始化日志。
- 日志：cleantool/logs.py。默认 %LOCALAPPDATA%/CleanTool/logs/cleantool.log；滚动 5 个文件，每个 2 MiB；初始化失败只返回 enabled=false，不阻塞启动。
- 诊断：cleantool/diagnostics.py。仅本地、无网络、无文件内容；默认脱敏路径和账户/机器标识；导出必须显式指定路径。
- CLI：diagnostics 子命令；--out 才落盘，否则只打印 JSON 预览。
- GUI：第 10 页“支持与诊断”，包含数据/日志目录、预览、导出 JSON、打开目录；没有删除按钮。
- 演练：tools/run_drill.py 与 tools/verify_drills.py；报告写 reports/drills/。
- 支持文档：docs/P2_4_SUPPORT.md（随包复制为 SUPPORT.md）；三机说明：docs/P2_4_DRILL.md。

## 1.1 0.9.3 日期展示（上一补丁，0.9.4 保留）

范围只影响 GUI 展示，不改扫描、隔离、恢复、释放与 allowlist：

- `release_time_text()` 每行显示“可释放时间（本地）”：已到期显示“已可释放”，未到期显示本地 `YYYY-MM-DD HH:MM`；`moved_at` 缺失/非法/无时区时显示“保障期未知，可恢复，不可释放”，不显示日期、不推算。
- 到期判定只读服务端 `can_purge`（其来源是 `is_purge_due()`），GUI 不重新计算 72 小时。
- 汇总 `release_schedule()` 给出最早/全部可释放时间；只要存在保障期未知条目，“全部可释放”不给日期。
- 隔离完成状态用 `release_completion_text()`，明确“不会自动删除”；日期只按本次 run 实际隔离的 entry_id 计算，不会拿隔离区里更早的到期条目冒充新条目的可释放时间。
- 测试：`tests/test_gui_release.py` 16 项，覆盖空/非法/naive `moved_at`、UTC+8 跨日期边界、due 只认 `can_purge`、缺失文件、空隔离区、全部到期、未来最早/全部、混合 due+future+unknown、完成文案不造日期、完成文案只认本次隔离条目。

## 1.2 0.9.4 自定义 TEMP 修复（本次补丁）

0.9.3 在 `%TEMP%` 不在 `%LOCALAPPDATA%\Temp` 下的机器上会启动失败：`cleantool/catalog.py` 会追加动态规则 `GREEN-USER-TEMP-ENV`，而 `cleantool/rules_store.py` 把当前环境下的每条绿规则都当作包内必须存在的锚点，包内静态 `green.json` 没有这条动态规则，于是 fail-closed 报 `missing green anchor: GREEN-USER-TEMP-ENV`。

- `cleantool/catalog.py`：新增 `ENV_DERIVED_RULE_IDS = frozenset({"GREEN-USER-TEMP-ENV"})`；`GREEN-USER-TEMP` 主规则 pattern 恒为 `%LOCALAPPDATA%\Temp`，只有 `%TEMP%` 与它互不包含时才追加 `GREEN-USER-TEMP-ENV`。
- `cleantool/rules_store.py`：锚点强制集改用 `CORE_GREEN_ANCHORS`（排除环境派生规则）；包内静态 89 条仍是锚点。
- 新增 `tests/test_env_temp_rules.py` 4 个真子进程测试，覆盖自定义 TEMP、祖先 TEMP、包加载与 selfcheck；全量 224 tests OK（skipped=1）。
- 自定义 `TEMP=D:\cleantool-custom-temp` 下源码和 0.9.4 包 selfcheck 均为 `green=90 total=176`；正常环境仍 `green=89 total=175`。

## 2. 便携包（方案 B：官方 embeddable Python）

选择方案 B 的原因：不编译 Python 启动器，杀软误报面更小；源码可读、可审计；用户机器不需要安装 Python。P2.4 三机演练和公测包都以这一形态交付，不再构建 PyInstaller 版本。

构建命令：

    python tools/build_embeddable.py

构建脚本从 python.org 下载官方 `python-3.12.6-embed-amd64.zip`（也可用 `--python-zip` 指定离线包），校验并解压，然后复制：

- cleantool/（源码）
- rules/（规则 JSON）
- schemas/（JSON Schema）
- release/p2_allowlist.json（82 条冻结 allowlist）
- main.py、tools/run_drill.py、tools/verify_drills.py
- docs/P2_4_SUPPORT.md -> SUPPORT.md；docs/P2_4_DRILL.md -> DRILL.md
- 可选 Tk：Lib/tkinter、DLLs/_tkinter.pyd、tcl86t.dll、tk86t.dll、zlib1.dll、tcl/

官方 embeddable 本身不带 Tk。脚本从本机 Python 复制 Tk 运行时，复制后用包内 python.exe 试 `import tkinter`；失败则回滚 Tk 文件并明确写 `gui_included=false`，不冒充完整 GUI 包。Tk 依赖 `zlib1.dll`，缺少时会出现 `ImportError: DLL load failed while importing _tkinter`，这是构建时必须一起复制的文件。

产物：

    release/CleanTool-0.9.4-p2.4-embed-win64/
      python.exe
      python312.dll
      cleantool/
      rules/
      schemas/
      release/p2_allowlist.json
      main.py
      packaged.json
      CleanTool.bat
      run-drill.bat
      verify-drills.bat
      启动.bat
      README.txt
      SUPPORT.md
      DRILL.md
      SHA256SUMS.txt
      tools/run_drill.py
      tools/verify_drills.py
    release/CleanTool-0.9.4-p2.4-embed-win64.zip
    release/CleanTool-0.9.4-p2.4-embed-win64.zip.sha256
    release/CleanTool-0.9.4-p2.4-embed-win64.embed-build.json

0.9.4 历史构建的 zip 为 15,773,419 B、SHA256 `8e87208311dd1494ae5f93e384c48c877acaa702e985c73532d202b3dbe27624`（2026-11-24T16:54:55Z），与 `.embed-build.json`、`.zip.sha256` 一致；包内 DRILL 当时为 3/3，但该 gate 已作废，包已归档。0.9.3 的 15,772,589 B / `d824...` 与 0.9.2 的 `5ce666...` 只用于审计，不是当前交付。

SHA256SUMS.txt 覆盖包内文件；发布时只认 `.embed-build.json`、`.zip.sha256` 与实际 zip 三者一致的值。包内官方 embed zip 的 SHA256 为 `a86a2e28870967745d255cc597d1e4d19ae79e65e927cdc324baa0256202231c`。发布时只认 `.embed-build.json`、`.zip.sha256` 与实际 zip 三者一致的值。

**资源 fail-closed（方案 B 的关键改动）**：包根有 `packaged.json` 时，`cleantool/resources.py` 把包根作为资源根；`rules/manifest.json` 缺失、损坏、schema 不合法都直接 Raise，`RuleService` 不回退内置 catalog，P2 allowlist 缺失则 `enabled=false`。源码树（没有 packaged.json）才允许旧的回退行为。`tools/smoke_embeddable.py` 会临时把 manifest 改成坏 JSON，要求 selfcheck 非 0 且不出现 `selfcheck: OK`，随后逐字节恢复。

未做代码签名。构建环境没有证书；`.embed-build.json` 记录 signed=false，README/SUPPORT 如实说明 SmartScreen。签名不是本机可伪造的能力。

## 3. 日志

cleantool/logs.py：

- default_data_dir() = %LOCALAPPDATA%/CleanTool；可用 CLEANTOOL_LOG_DIR 覆盖日志目录（测试/支持用）。
- setup_logging(log_dir=None, level=INFO) 幂等：只移除并重建带 _cleantool_managed 标记的 handler，不碰其他 logging 配置。
- 失败（目录不可写、被占用）返回 enabled=false 与 error，不抛异常；GUI 仍可启动。
- 滚动：LOG_MAX_BYTES=2 MiB，LOG_BACKUP_COUNT=4，加当前文件共 5 个；log_status() 返回目录、文件、总字节、上限，供诊断页显示。
- 不记录文件内容；服务事件仍可能含路径，诊断导出时再脱敏。

入口初始化：app_main.py、main.py、cleantool/__main__.py、cleantool/gui.py 的 main()。不放在 cleantool.cli.main 内，避免单元测试无意写真实用户目录。

## 4. 诊断导出

cleantool/diagnostics.py：

- schema=cleantool.diagnostics.v1；read_only=true；includes_file_contents=false；deleted_anything=false。
- 内容：工具版本、Python/OS、数据目录、日志摘要与尾部、ScanService.describe()（缓存/索引/能力/P2 策略/隔离摘要/事件）。
- 默认 path_policy=paths redacted：盘符绝对路径替换为 <path>；%USERPROFILE% 前缀替换；\Users\<name> 替换为 \Users\%USERNAME%。
- 新增敏感字段脱敏：computer_name、user_domain、username、user_name、hostname 一律写 <redacted>。这修补了首次打包烟测暴露的问题：环境详情里曾出现真实计算机名和账户域。
- include_paths=true 是用户显式选择，保留完整路径，但仍替换账户名；不会包含文件内容。
- 日志尾部最多 200 行 / 256 KiB；超限标记 tail_truncated。
- write_diagnostics 用同目录临时文件 + os.replace 原子写；失败不删除临时文件（为遵守包内“无删除原语”守卫）。
- 无网络、无遥测、无云同步。

## 5. CLI 与 GUI

CLI：

    python main.py diagnostics --log-lines 100
    python main.py diagnostics --out diag.json --include-paths

--out 才写文件；默认只打印 JSON。--json 用于脚本读取导出结果，不改变隐私默认值。

GUI“支持与诊断”页：

- 显示数据目录、日志目录、日志文件数/总量、诊断路径策略。
- “包含完整路径”复选框默认关闭。
- “预览诊断”只生成并显示 JSON；“导出诊断 JSON”打开文件对话框，用户选路径后才写。
- “打开数据目录”“打开日志目录”只调用资源管理器，不删除。
- 页面没有清理、释放、删除入口。

## 6. 演练工具

tools/run_drill.py 只在以下专用路径创建合成文件：

    %LOCALAPPDATA%/Temp/CleanTool-Drill/<run_id>/
    %LOCALAPPDATA%/CleanTool/drill-quarantine/<run_id>/
    %LOCALAPPDATA%/CleanTool/drill-index/<run_id>/
    %LOCALAPPDATA%/CleanTool/drill-cache/<run_id>.json

流程：

1. 创建 3 个合成文件（4096/8192/12288 B），逐个 classify 必须为 GREEN-USER-TEMP 且 deletable。
2. P2 只读扫描，要求 mode=p2_cleanup、status=complete。
3. 从候选按完整路径找回 3 个 record_id。
4. plan（apps_closed=true），必须 planned 且 3 项。
5. apply 隔离；源消失、目标存在、大小一致、deleted_anything=false。
6. restore 回档；逐文件 SHA256 与创建时一致。
7. 再次隔离，确认可重复。
8. retention_days=0 下 p2_due 必须列出这 3 条（模拟 72 小时到期，不是产品默认）。
9. p2_release(confirm="释放", apply=True) 必须成功，bytes_released=24576，3 条 purged，源不存在。
10. 全部通过才写 pass=true。

失败时报告仍落盘；对仍 quarantined 的条目尝试 best-effort restore。报告 schema=cleantool.p2.drill.v1。

隐私：写报告前调用 sanitize_report()，把包根替换为 <package>，%LOCALAPPDATA%、%USERPROFILE%、\Users\<name> 和主机名替换；computer_name/user_domain 等键写 <redacted>；host_fingerprint 保留（它是 MachineGuid+hostname 的 SHA256，不是明文）。policy.path 先经 sanitize_policy() 变成 <package>\release\p2_allowlist.json；若通过 CLEANTOOL_P2_ALLOWLIST 指向包外，只保留文件名，避免把 D:\xwechat_files\wxid_... 这类目录带进证据。报告不再包含可识别的用户目录。

tools/verify_drills.py 的门槛：

- 至少 3 份报告；
- 每份报告的 tool_version 必须等于 --expected-version（默认当前 TOOL_VERSION）；
- schema 正确、pass=true；
- simulated_due=true 且 retention_days=0；
- 有成功的 p2_release_apply，且 deleted_anything=true；
- machine_label 与 host_fingerprint 各至少 3 个不同值。

版本门槛是 fail-closed：旧 0.9.1 报告即使 pass=true 也不会被 0.9.2 gate 接受；要复核归档证据必须显式传 --expected-version 0.9.1-p2.4。

同机重复报告会被 accepted 但不增加 distinct 数，永远不会通过 3 台门槛。

## 7. 已跑结果

三份 0.9.4-p2.4 报告均 pass=true，10 个 step 全部 ok：

| 项目 | machine-1 | machine-4 | machine-5 |
|---|---|---|---|
| host_fingerprint 前缀 | a3dae1848260 | 5cb62be88aeb | 4e41a42786d2 |
| run_id | 20261125-001014-72f5eb3e | 20261125-002758-718bec79 | 20261125-005016-68d5b5c2 |
| scan_id | 20261125-001014-271488b6 | 20261125-002758-bea894f1 | 20261125-005016-515060bb |
| 扫描 | 63 files / 20,430,562 B，complete | 10,379 files / 1,378,914,118 B，partial | 61 files / 4,176,273 B，partial |
| 计划 | 3 项 / 24,576 B | 3 项 / 24,576 B | 3 项 / 24,576 B |
| 回档 | 3/3 SHA256 一致 | 3/3 SHA256 一致 | 3/3 SHA256 一致 |
| 释放 | 24,576 B，3 条 purged | 24,576 B，3 条 purged | 24,576 B，3 条 purged |

三份报告均已脱敏，policy.path=`<package>\release\p2_allowlist.json`，deleted_anything=true 只出现在释放步骤。

gate 输出（--expected-version 0.9.4-p2.4）：

    3/3 machines passed; three distinct labels and fingerprints present

gate 结果存 `reports/drills/gate/gate-0.9.4.json`（accepted=3、distinct_labels=3、distinct_fingerprints=3、passed=true）。machine-5 前三次尝试因以管理员提升令牌运行被 P2 环境门禁拒绝（elevated=true，只完成 create_synthetic_files，未扫描/隔离/删除）；改用标准账户后通过。失败报告在整理时被覆盖，`reports/drills/archive-failed-0.9.4/` 没有保留 JSON，不能伪造；审计时只引用 run_id 与失败原因。

结论：0.9.4-p2.4 三机硬门槛当时达成（3/3），但随后发现 P2 扫描完成回调写错控件变量（`self._p2_confirm_var`），该 gate 已作废；P2.4 尚未完成，必须用 0.9.7 重跑三机。

三份报告均以 0.9.4-p2.4 业务代码运行。收齐报告后，为把包内 DRILL.md 的状态从 1/3 更新为 3/3 又重建过 zip（最终 8e8720...）；cleantool/、rules/、schemas/、release/p2_allowlist.json 与报告运行时一致，变化只在打包元数据、DRILL.md 与证据路径。

## 7.1 UI 诚实性修复（0.9.2）

用户截图指出风险摘要红/黄/未知三张卡显示“≥ 0 B / 0 文件”。根因不是格式化，而是 candidate 扫描只进入绿色白名单根，summary 却仍返回四区 `by_tier`，UI 无法区分“扫过且为 0”与“根本没扫”。

- ScanService summary 新增 `mode` 与 `scope_tiers`：candidate/P2 为 `["green"]`，occupancy 为四区；未知 mode 为空列表。
- GUI 风险卡：scope 缺失显示“范围未知”；tier 不在 scope 显示“未扫描 / 本次扫描不覆盖此区”；在 scope 内才计算；`coverage=partial` 才加 `≥` 与“已测得下限”；完整且 0 才显示 0 B。
- 点击未扫描卡不跳文件页，状态栏提示“未扫描不等于 0”，并指引用全盘占用索引看红/黄/未知占用。
- 回归测试见 tests/test_gui_overview.py 4 个用例。
- 版本从 0.9.1-p2.4 提升到 0.9.2-p2.4，旧包保留为历史；当前交付见第 2 节哈希。

## 8. 测试

全量（P2.4 新增测试后）：

    python -m unittest discover -s tests

P2.4 交付时：185 tests，OK（1 个 symlink 测试按平台跳过）。其后 P2.5 运行包新增 beta gate 测试，当前全量见 README。其中 P2.4 新增：

- tests/test_diagnostics.py：6 个（日志幂等/滚动/不可写不抛；诊断默认脱敏/完整路径脱敏/原子写/敏感字段）。
- tests/test_p2_4_tools.py：11 个（三台不同机器通过；同指纹重复不通过；失败报告不计入；版本不符拒绝；默认版本为当前构建；显式旧版本可复核归档；policy.path 与用户路径脱敏；policy.environment.localappdata 强制占位；混合分隔符仍能替换；敏感键脱敏）。
- tests/test_resources.py：5 个（资源路径越界拒绝；打包缺 manifest 不回退；坏 manifest 跑 selfcheck 非 0；缺 allowlist 时清理禁用；源码根仍有规则与 allowlist）。
- tests/test_gui_overview.py：4 个（未扫描区不显示 0；partial 保留 ≥ 与“已测得下限”；只有覆盖区才允许 0 B；缺 scope 显示范围未知）。

实际数字以本次运行为准，见第 10 节。

## 9. 安全边界

- 不新增删除原语：cleantool/*.py 仍只有 cleantool/purge.py 的 os.remove(，测试守卫继续扫描。
- 不新增 MoveFileEx 调用点：仍只有 cleantool/quarantine.py；P2.4 新模块不含移动/删除。
- 无计划任务、无自动 purge、无后台释放；3 天只是回档窗口。
- 诊断不联网、不包含文件内容、默认脱敏；导出必须用户显式选择路径。
- 便携包不写安装器、服务、驱动、启动项；不请求管理员权限。
- P2 只清理 82 条 allowlist；红/黄/未知文件没有清理入口。

## 10. 验证记录

- 0.9.4 历史构建（方案 B，已归档）：2026-11-24T16:54:55Z，官方 CPython 3.12.6 embed-amd64；zip 15,773,419 B，1,400 个 SHA256SUMS 条目；zip SHA256 为 8e87208311dd1494ae5f93e384c48c877acaa702e985c73532d202b3dbe27624。
- 0.9.2 历史构建（仅归档）：2026-11-24T12:21:39Z，zip 15,769,989 B，SHA256 5ce666a28c5f3762ba85cc0366129844eb6edbbcd8db497baf93701923b9e94a，位于 release/archive/0.9.2-p2.4/。
- 压缩包内容检查：包含 python.exe、packaged.json、cleantool/、rules/、schemas/、release/p2_allowlist.json、SUPPORT.md、DRILL.md；不包含内部 docs/ 目录。
- 打包后烟测（tools/smoke_embeddable.py）：ok=true，errors=[]；packaged_marker/python_runtime/version/selfcheck/diagnostics/tkinter 全部 true；broken_manifest_fails_closed=true；restored_manifest_ok=true；deleted_anything=false。
- 坏 manifest 实测：selfcheck 报 `RuleLoadError: manifest: invalid JSON ...` 并非 0 退出，且没有 `selfcheck: OK`；恢复后 selfcheck 重新 OK。
- 当前全量测试：Ran 259 tests，OK（skipped=1）；失败 0（含 0.10.4 的 4 项 UAC 策略预检测试）。P2.4 交付时为 224 tests，0.9.3 为 220 tests，均为历史值。新增 `tests/test_gui_layout.py` 1 项，断言清理页操作排先于计划文本框布局、计划框 height=5。
- GUI 无头构造 smoke：10 个页签，包含“支持与诊断”；窗口 1320×860；可正常关闭；不触发扫描。
- 已清理本轮失败演练的合成目录（%LOCALAPPDATA%\Temp\CleanTool-Drill 与 CleanTool\drill-index/drill-quarantine/drill-cache）；只删除演练专用路径，不触碰用户文件。
- 0.9.4 三机 gate 曾为 3/3（machine-1、machine-4、machine-5），distinct labels=3，distinct fingerprints=3；结果存 reports/drills/gate/gate-0.9.4.json，passed=true，**现已作废**。0.9.7 当前 1/3；0.9.2 的 3/3 与 0.9.3 的 1/3 也只作历史。gate 校验 tool_version；把旧版本报告交给默认 gate 会得到 `tool_version mismatch`。

## 11. 已知限制

- 0.9.4 使用 machine-1、machine-4、machine-5；machine-3 未参与，不写回任何报告。三机门槛按 3 个不同 label/指纹达成，报告内容不得手改。
- 演练使用包内 python.exe + tools/run_drill.py，不新增“演练/隐藏清理”产品入口；打包后另做 --version / selfcheck / diagnostics 烟测。GUI 只验证 import tkinter 8.6 与源码无头构造 smoke（10 页签、可关闭）。
- retention_days=0 只用于演练 due/release 路径；产品默认仍 3 天。
- 未签名；SmartScreen 提示是预期，不能通过关闭 Defender 绕过。
- 诊断脱敏修复后必须重新构建；第 2 节哈希必须与 `.embed-build.json`、`.zip.sha256` 一致。0.9.1–0.9.5 的产物已移到 `release/archive/`，只作历史；`release/` 根目录当前只保留 1.0.0 发布包和 `p2_allowlist.json`；0.9.7 与 0.10.4 已移入 `release/archive/`，仅作历史。
- run 摘要落盘（跨进程撤销）尚未实现；按用户要求放在三机演练之后，当前 GUI 撤销仍只在本进程内。
- 构建脚本会清理 build/p2.4-embeddable 与同名 release 目录；这是构建产物，不是用户数据。
- 当前默认隔离区为空，旧 v1 manifest 兼容由 tests/test_quarantine.py 覆盖；包内真实旧隔离区数据未单独构造，不把“未测试”写成“已通过”。
