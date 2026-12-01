# 开发与运行纪律（P2.4/P2.5）

状态：2026-11-26，0.9.7-p2.4 验证包已重建（内置定位器），machine-1 通过，三机 gate 当前 1/3（待 machine-4、machine-5）。本文记录运行约束与后续补丁；已实施项会明确标注。

## 1. 产品运行入口

- 带持久副作用的进程——GUI、扫描、隔离、恢复、purge——**只从 Windows 资源管理器双击 `启动.bat` 启动**。
- 助手终端/CI 运行在 DSH 沙箱内，进程继承受限身份；对 `%LOCALAPPDATA%\CleanTool` 只有读/执行权限。从这里启动 GUI 会得到：

  ```text
  OperationalError: unable to open database file
  ```

  这不是产品 bug；扫描在发布任何结果前失败，没有半份索引，没有动用户文件，`deleted_anything=false`。
- 开发命令、单元测试、只读 CLI 可以在助手终端跑；真实数据操作只由用户在普通会话执行。
- 测试扫描/隔离一律使用 fake `LOCALAPPDATA` + fake `TEMP`，不碰真实隔离区。

## 2. 数据目录 ACL

- `%LOCALAPPDATA%\CleanTool` 是工具自建数据目录，包含 `cache`、`index`、`logs`、`quarantine`，不含用户文档。
- 正常 DACL 应包含当前账户的 `(F)`；`CodexSandboxUsers:(RX)` 是沙箱继承 ACE，不表示产品数据目录损坏。
- **不要在助手终端里用写文件测试判断 ACL**：该测试本身被沙箱拒绝，失败不能证明普通账户无权限。
- 只有在**普通资源管理器会话打开的 cmd** 中写测试也失败，才执行：

  ```bat
  icacls "%LOCALAPPDATA%\CleanTool" /reset /T
  ```

  该命令只重置工具自己的数据目录，不碰 Documents、桌面、下载、微信等用户文件。reset 后复测 `icacls` 与 SQLite probe。
- 受限令牌无法靠 ACL reset 修复。若 reset 后仍失败，检查启动令牌/安全软件；不要提权 GUI，P2 环境门禁会拒绝 elevated。

## 3. Gate 状态（0.9.4 已被 GUI 缺陷作废，0.9.7 重跑中 1/3）

- 版本：`0.9.4-p2.4` 曾通过 gate（3/3，machine-1、machine-4、machine-5，`reports/drills/gate/gate-0.9.4.json`），但 2026-11-25 发现 P2 扫描完成回调缺陷（见第 6 节），**该 gate 不再作为发布依据**；0.9.4 的报告已移到 `reports/drills/archive-0.9.4/`。
- 0.9.7 验证包已重建，zip SHA256 为 `807dc952e41c03dc6b427029e6c71ccbac6453068a770a1e0cf3ec0ea88e55ee`；machine-1 已通过，gate 当前 1/3，待 machine-4、machine-5 用同一包重跑。
- 2026-11-26 21:05 再次重建 0.9.7 与 0.10.3：定位演练文件.bat / 定位并隔离演练文件.bat 原为 LF-only，Windows cmd 按行解析时报“不是内部或外部命令”；已统一为 CRLF，并用替身命令做了 cmd 解析测试（两包均 rc=0、无“不是内部或外部命令”）。0.9.7 新 hash 807d…、15,407,730 B、13:02:57Z；0.10.3 新 hash 8fb2…、15,419,884 B、13:05:42Z。此次仅改测试包装层 bat 行尾，不涉及扫描/隔离/purge/allowlist。
- 0.9.4 的 machine-1 是 00:10 的普通 CLI drill；0.9.3 的 22:34 drill 只作历史。
- gate 通过后若再改代码、规则、allowlist 或打包方式，必须升版本并重新跑三台，旧报告不能顶替。
- 文档更新不需要重跑 gate；产品包重建仅改 DRILL 状态、且业务代码/hash 输入不变时，需在发布说明里注明。

## 4. 后续补丁候选（0.9.6 / P2.5 patch）

不在 gate 前实施。需求：

1. 启动预检 `index`、`logs`、`quarantine` 三个目录：各试建一个临时文件并删除；任一不可写则 fail-closed，显示具体路径，并提示“请从资源管理器双击 启动.bat”，拒绝进入扫描/清理。
2. 不静默切换到其他数据目录，不 fallback 到包内或 `%TEMP%`，不因预检失败继续假装只读可用。
3. 隔离区不可写时，清理/隔离按钮禁用并说明原因；不能等到用户点“执行”才发现。
4. 测试覆盖：目录只读、目录不存在、日志目录不可写、quarantine 不可写；预检失败时不得产生移动/删除，`deleted_anything=false`。
5. 该补丁完成后重建包、更新 SHA256，并重新跑三机 gate。
6. 自定义 `TEMP` 锚点（**0.9.4 已修复，0.9.6 继承**）：0.9.3 在 `%TEMP%` 不在 `%LOCALAPPDATA%\Temp` 下时会报 `missing green anchor: GREEN-USER-TEMP-ENV`。0.9.4 的 `cleantool/catalog.py` 与 `cleantool/rules_store.py` 已排除环境派生锚点，并新增 `tests/test_env_temp_rules.py`。修复本身不再属于待办，但 0.9.4 的 gate 已因第 6 节缺陷作废，0.9.6 重建后仍需重跑三机。

## 5. 未知条目属性面板（0.9.4 / P3 候选，不在 gate 前实施）

目标：让“未知”不黑箱，但**只展示可验证事实，不产生清理判定**。未知条目仍 `deletable=false`、不进入候选、不提供删除入口。

### 5.1 展示内容

- 文件/目录基本事实：路径、大小、修改时间、只读/隐藏/系统属性。
- 数字签名：`WinVerifyTrust` 结果（有效/未签名/签名无效/证书链不受信/已过期/检查失败）、签名者与颁发者；不得写成“安全”。
- 版本资源：CompanyName、ProductName、FileDescription、FileVersion、OriginalFilename；缺失时显示“无版本资源”。
- 已安装程序归属：只读查询卸载注册表键（HKLM/HKCU，32/64 位），按 InstallLocation / DisplayIcon 前缀匹配；显示“可能属于：<DisplayName>”，匹配不到显示“未匹配到已安装程序”。归属是**路径线索**，不是删除授权。

### 5.2 文案与边界

- 面板固定标题/说明：“以下是从文件属性和签名读取的事实，不是清理建议。未知条目默认受保护，不提供删除入口。”
- 不写“系统自带”“可以删除”“建议清理”；数字签名只能回答“谁签的/是否可验证”，不能回答“能不能删”。
- 不执行、不加载文件内容；不联网；签名吊销检查如离线则明确显示“未检查吊销”。
- 不修改 `classify`、`deletable`、`plan`、`apply`；不新增移动/删除原语。
- 按需查询单条，带超时和取消；结果可按 path+size+mtime 缓存，禁止全盘批量查签名。

### 5.3 测试

- 无签名文件、有效签名、签名无效、证书过期、无版本资源、注册表匹配/不匹配、路径含空格/Unicode。
- 断言：查询前后 `deletable` 仍为 false；不生成计划；不产生移动/删除；`deleted_anything=false`。

## 6. 0.9.4 GUI P2 扫描完成回调缺陷（2026-11-25，源码已修，0.9.6 包已重建）

- 症状：P2 只读扫描完成后，清理页候选为空，状态栏出现 `AttributeError: 'tkinter.ttk' object has no attribute '_p2_confirm_var'`。截图来自 0.9.3，但 0.9.4 包内同一行仍有该缺陷。
- 根因：`cleantool/gui.py:1093` 在 `_on_p2_scan_done` 中写成 `self._p2_confirm_var.set(False)`；实际控件变量是 `self.p2_confirm_var`。异常发生在 `p2_attach()` 之后、`_load_p2_candidates()` 之前，所以索引已挂上但候选列表没有刷新；扫描本身只读，没有移动/删除，`deleted_anything=false`。
- 修复：改为 `self.p2_confirm_var.set(False)`；新增 `tests/test_gui_p2_scan.py`，用无 Tk 的 fake app 直接调用 `CleanToolApp._on_p2_scan_done`，断言不抛异常、确认变量被清空、候选刷新被调用。
- 验证：全量 225 tests OK (skipped=1)；selfcheck 仍为 red=66 yellow=20 green=89 total=175 operations=6；0.9.6 包 smoke 8/8，machine-1 的 10 个 drill step 全部 ok，报告 `tool_version=0.9.6-p2.4`。
- 发布影响：`release/CleanTool-0.9.4-p2.4-embed-win64.zip` 仍含旧 `gui.py`，**不得用于 P2.5**；不得原地替换 zip 内文件或沿用 0.9.4 版本号，否则哈希/审计与三机报告不一致。
- 已处置：版本升到 `0.9.6-p2.4`，重建 embed 包；0.9.4 包与报告归档。剩余动作是 machine-4、machine-5 用同一 0.9.7 包重跑，最后 gate 以三份 0.9.7 报告为准。

## 7. 源码卫生与布局回归（2026-11-27）

- 新增仓库根 `.gitattributes`：`*.bat text eol=crlf`、`*.cmd text eol=crlf`。这是防止 bat 再次以 LF 入库的第二道闸；构建脚本仍会在复制后检查/修正行尾。
- 新增 `tests/test_gui_layout.py`：不启动扫描、不连服务，只用 Tk 构建清理页，断言“生成计划/执行计划”操作排先于计划文本框布局，且计划框 `height=5`。这样布局修复不依赖人工截图。
- DISM 时长文案已在 1.0.0 统一：`cleantool/p3.py` 的 `estimated_minutes` 为 `1–30`，`cleantool/gui.py` 警示框写“通常几分钟，最长可到 30 分钟”，`cleantool/catalog.py` 与 `rules/operations.json` 的 `duration` 同步；不再写死 10–30。文案只保留上限与“通常几分钟”，支持文档说明已清理过的机器可能几秒返回。

## 8. P3 UAC 策略预检（0.10.4-p3，2026-11-27）

- 动机：P3 的安全承诺是“每次操作单独 UAC”。但当 `EnableLUA=0` 或 `ConsentPromptBehaviorAdmin=0` 时，`ShellExecuteExW(runas)` 会静默启动提升的 `dism.exe`，不出现 UAC 窗口；0.10.3 及更早版本仍会执行，承诺不成立。
- 实现：`cleantool/p3.py` 新增 `uac_prompt_policy()`，只读 `HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Policies\\System` 的 `EnableLUA` 与 `ConsentPromptBehaviorAdmin`；任一不满足或读取失败，`_environment()` 返回 `can_run=false` 并追加 `UAC_DISABLED` / `UAC_PROMPT_DISABLED` / `UAC_POLICY_UNKNOWN` 原因。GUI 会显示原因并禁用“以管理员身份运行 DISM”。
- 边界：不修改注册表、不绕过 UAC、不提权主程序、不新增删除/移动原语；标准用户的 `ConsentPromptBehaviorUser` 凭据提示策略未纳入（见 P3_IMPLEMENTATION 已知限制）。
- 本机事实：2026-11-27 `EnableLUA=1`、`ConsentPromptBehaviorAdmin=0`；源码与 0.10.4 包内 `p3-preview` 均返回 `can_run=false`、`UAC_PROMPT_DISABLED`，schema 校验通过。恢复默认 UAC 提示后重新打开官方维护页才会 `can_run=true`；未通过改写注册表制造“允许路径”证据。
- 测试：`tests/test_p3.py` 新增 4 项（UAC 禁用、管理员提权不提示、策略读取失败、提示可用）；全量 259 tests OK (skipped=1)。
- 包：`release/CleanTool-0.10.4-p3-embed-win64.zip`，15,420,658 B，SHA256 `49fb8c0ca953e4b3940b378d645b5524075adb9813467b8b1a03efaf11cbecdb`，built_at_utc=`2026-11-27T12:58:37Z`；0.10.3 已归档到 `release/archive/0.10.3-p3/`。

## 9. 1.0.0 发布收口（2026-11-29）

- P2.5 外部公测取消：不招募、不分发；P2.5 文档顶部标记“已取消，仅历史”，记录在 [P2_5_CANCELLED.md](P2_5_CANCELLED.md)。0.9.7-p2.4 测试包与 0.10.4-p3 预览包移入 `release/archive/`，仅作审计。
- 发布范围冻结为 P0–P3.1；P3.2/P4 留 v1.1/v1.2。发布包由 `tools/build_embeddable.py --release` 构建，排除 `tools/`、`reports/`、`cleantool/test_helper.py`、`DRILL.md`、`run-drill.bat`、`verify-drills.bat` 和五个中文 beta-kit 文件；源码保留这些测试工具用于回归。
- 发布包：`release/CleanTool-1.0.0-embed-win64.zip`，15,382,477 B，SHA256 `e9fe52d31239a8d1d40f449e7737cba807dfee6ad9652e7db3b26818e71cb6ff`，built_at_utc=`2026-11-29T07:46:01Z`，1,375 条目，未签名；包外 smoke 11/11，P2 策略 `enabled=true`、82 条、rules_hash 不变。
- 修复：`p2-scan --out` 曾把 dict 传给 `write_json()` 导致 `AttributeError: 'dict' object has no attribute 'to_dict'`；新增 `write_json_data()` 与 `tests/test_report.py`。
- 验证：260 tests OK (skipped=1)；自定义 `%TEMP%` 下包内 selfcheck 绿 90/总 176；包内合成文件完成隔离→回档→再隔离→显式释放。
- 已完成：2026-11-29 17:12 在 1.0.0 上跑真实 DISM 成功（`20261129-091207-f2a945fb`，completed/exit 0/reboot false）与 UAC 取消（`20261129-091211-aee58543`，cancelled/exit null）；DISM 日志只新增成功会话，取消无新增。此前本机 `ConsentPromptBehaviorAdmin=0` 时 `p3-preview` 返回 `can_run=false` / `UAC_PROMPT_DISABLED` 的 fail-closed 也已验证。仍未真机覆盖 DISM 3010/1641、非零失败退出码、运行中关窗守卫。

## 10. P3.2.0 谨慎区只读地图（源码 1.1.0-p3.2，2026-11-29）

- 只读，不提供黄色区清理/隔离/释放入口；不进入 P2 82 条 allowlist，不进入四数字。
- 代码：`cleantool/yellowmap.py`、`models.YellowItem`、`schemas/p3.yellow_inventory.v1.schema.json`、`ScanService.p32_*`、CLI `p32-scan`/`p32-list`、GUI 第 12 页“谨慎区（只读）”。
- 真实扫描：20 条规则、878,603,292 B、1,506 文件、2,091 目录、`reparse_skipped=1`、`denied=0`、`errors=0`、`coverage=partial`、`deleted_anything=false`。
- 已修：`glob_subtree` 最后一个组件是字面目录时错误返回空根；glob 展开阶段的拒绝/重解析统计被复制到每个根；`max_files` 先计数后检查导致上限 1 时零处理。
- 验证：284 tests OK (skipped=1)；selfcheck 基线不变；导出报告通过 schema，账户名出现 0 次。
- 复核修正：GUI 不再写死“20 条黄色规则”；摘要显示 status/状态说明/生成时间；权限拒绝根按 denied 计 partial，不报“不存在”、不填 0；`p32-list` 提示改为读取 `--in` 报告；页脚先 pack 到底部；禁止原语测试补 `os.rename(`/`os.replace(`/`os.rmdir(`/`ctypes`/`open(`/`RemoveDirectoryW`。
- P3.2.1 规格草案已写：`docs/P3_2_1_SPEC.md`，只做 4 条黄色应用缓存；独立黄色 allowlist 与 `quarantine-yellow`；Toolhelp32 关闭检测，running/unknown 一律拒绝；manifest v1.2；72h 后同一 `purge.py` 显式释放；黄色数字与绿色四数字分开；1.0.0 遇 v1.2 拒绝整批、不改写。
- 1.0.0 发布包保持冻结；P3.2.0 不单独发版。

## 11. P3.2.1 黄色应用缓存隔离（源码 1.2.0-p3.2.1，2026-11-29）

- 范围：只允许 `YELLOW-CHROME-AI-1/2/3` 与 `YELLOW-VSCODE-CACHEDDATA` 四条；独立 `release/p3_yellow_allowlist.json`、独立 `%LOCALAPPDATA%\CleanTool\quarantine-yellow`、manifest v1.2。其余 16 条黄色规则仍只读观察，不进入执行。
- 代码：`cleantool/yellow_cleanup.py`（allowlist、Toolhelp32 关闭检测、扫描/计划/隔离/恢复/释放/状态）、`cleantool/quarantine.py` 的 v1.2 黄色策略分支、`cleantool/purge.py` 的策略感知硬断言（唯一 `os.remove(` 调用点不变）、`ScanService.p321_*`、CLI `p321-*`、GUI 第 13 页“谨慎区清理”。
- 安全语义：应用运行中或无法确认一律拒绝；计划只收 `record_id`；执行前重新解析索引、重新判定策略与关闭状态；中途应用启动则停止后续条目，已成功条目保持 `quarantined`，结果 `partial`，不回滚、不删除。72h 后仍需显式“释放”确认。
- 测试：293 tests OK (skipped=1)；合成 fake LOCALAPPDATA/TEMP 完成扫描→计划→隔离→恢复→再隔离→72h→释放闭环；GUI 13 页签布局测试；selfcheck 基线 red=66 yellow=20 green=89 total=175 operations=6。
- 真实 CLI 合成 E2E（2026-11-29）：`p321-scan → p321-candidates → p321-clean --apply → p321-list → p321-restore --apply` 全退出码 0，2048 B 文件隔离后恢复且内容一致。修复两个真实 CLI 缺陷：`_p321_service` 未把 `Path` 转 `str` 导致 `TypeError: path must be a string`；`_resolve_scan(scan_id)` 未把显式扫描设为当前扫描，导致同进程 plan 后 apply 误报 `SCAN_CHANGED`。
- 构建：`tools/build_embeddable.py` 已复制 `release/p3_yellow_allowlist.json` 并写入 `packaged.json.resources`；**1.2.0-p3.2.1 候选包已构建**（`release/CleanTool-1.2.0-p3.2.1-embed-win64.zip`，SHA256 `baf20813d93897f9cd4c30eb7bd878ee2d78720ab38ace01e39e071ca212cc49`，未对外分发）。1.0.0 发布包保持 P0–P3.1 冻结，已归档到 `release/archive/1.0.0/` 供回滚。
- 1.0.0 降级测试已做：旧包读取伪造 v1.2 manifest 返回 `BAD_MANIFEST`，空 entries、errors 可见、`deleted_anything=false`，不改写。
- 发布前仍需：包内策略 `enabled=true` 冒烟、包外 smoke、发布说明与最终 SHA256。

## 12. P3.2.2 npm 官方缓存命令（1.3.0-p3.2.2 候选包，2026-11-29）

- 范围：只做 npm 一个包管理器，固定 `NPM_CACHE_CLEAN`；不扩展到 pip/scoop/yarn/pnpm，不碰 Windows Update、系统日志、旧版本残留。
- 代码：`cleantool/p322.py`（node/npm 解析、固定 argv、预览/执行、JSONL 审计）、`ScanService` 不需要改动、CLI `p322-status`/`p322-clean`、GUI 第 14 页“npm 缓存”。
- 固定命令：`node.exe <npm-cli.js> cache clean --force`；`shell=False`，无路径/通配/自定义参数；找不到 node/npm 即禁用，不下载不猜测。
- 安全语义：默认只预览；`--apply` 且 `--confirm NPM_CACHE_CLEAN` 才执行；当前进程已提升时拒绝；300 秒超时；非零退出/启动失败/超时都不重试；stdout/stderr 只留末尾 4000 字符；`deleted_anything=false`，`external_command=true` 表示外部命令已执行。
- 不可回档：npm 可能删除自己的缓存，本工具不提供 npm 缓存的隔离或恢复；GUI 明确写“无法回档 npm 缓存”。
- 安静环境默认值：`npm_config_update_notifier=false`、`npm_config_fund=false`、`npm_config_audit=false`、`NO_COLOR=1`；不修改用户 `.npmrc`。
- 测试：`tests/test_p322.py` 11 个（固定 argv/无 shell、未确认/提升/缺 node 拒绝、非零退出不重试、超时、4000 字符截断、JSONL 审计、两个 schema 校验）；全量 307 tests OK (skipped=1)；GUI 第 14 页布局测试 3 个。
- 真实 E2E：伪造 `npm_config_cache` 执行 `p322-clean --apply --confirm NPM_CACHE_CLEAN`，`status=completed`、`exit_code=0`、`duration_ms=1968`、`deleted_anything=false`；伪造缓存中的文件消失，真实 npm 缓存未被测试触碰。
- 审计日志：只有传入 `--state-dir` 才写 `p322.log`（JSONL，含完整结果）；日志失败不影响命令结果。
- 文档：`docs/P3_2_2_IMPLEMENTATION.md`；P3.2 规格状态已更新为 npm 第一个增量已实现。
- 1.3.0 候选包（已归档）：`release/archive/1.3.0/CleanTool-1.3.0-p3.2.2-embed-win64.zip`，15,450,995 B，SHA256 `08c862da49ab177a90a366302106f4477b4749186f962a79b6084e69e609c177`，2026-11-29T15:00:43Z，1,383 条目，无 `.pyc`/`tools/`/`reports/`；`smoke_embeddable` 11/11；包内 GUI 14 页签；包内伪造缓存 npm E2E 为 `completed`、`external_command=true`、`deleted_anything=false`。1.2.0 已归档到 `release/archive/1.2.0/`。

## 13. P3.2.2 pip 官方缓存命令（1.4.0-p3.2.2 候选包，2026-11-29）

- 范围：只增加 pip 一个包管理器，固定 `PIP_CACHE_PURGE`；不扩展到 scoop/yarn/pnpm，不碰 Windows Update、系统日志、旧版本残留。
- 解释器：只接受 `CLEANTOOL_PIP_PYTHON`、`%SystemRoot%\py.exe`、`PATH` 上的 py.exe/python.exe/python3.exe；不扫描注册表、不递归搜索、不下载 Python；`py.exe` 固定 `-3`。
- 固定命令：`-m pip --disable-pip-version-check --no-input cache purge`；`shell=False`，无路径/通配/自定义参数；找不到解释器或 pip 即禁用。
- 安全语义：默认只预览；`--apply` 且 `--confirm PIP_CACHE_PURGE` 才执行；当前进程已提升时拒绝；探测 15 秒、执行 300 秒；非零退出/启动失败/超时都不重试；输出只留末尾 4000 字符；`deleted_anything=false`，`external_command=true` 表示外部命令已执行。
- 输出解码缺陷：pip 管道输出中文路径使用控制台代码页（本机 cp936），统一 UTF-8 解码曾把路径变成替换字符并导致 `cache_exists=false`；已改为 UTF-8 → locale → mbcs → UTF-8 replace 的顺序，`subprocess` 捕获 bytes。
- 不可回档：pip 可能删除自己的缓存，本工具不提供 pip 缓存的隔离或恢复；GUI 明确写“无法回档 pip 缓存”。
- 环境：注入 `PIP_DISABLE_PIP_VERSION_CHECK=1`、`PIP_NO_INPUT=1`、`NO_COLOR=1`；不覆盖用户 `PIP_CACHE_DIR`，不解析用户 pip 配置。
- 测试：`tests/test_p322_pip.py` 15 个（固定 argv/无 shell、未确认/提升/缺解释器/缺 pip 拒绝、非零退出不重试、超时、4000 字符截断、JSONL 审计、两个 schema、GBK/UTF-8 解码）；`tests/test_gui_layout.py` 新增 pip 页 3 个；全量 325 tests OK (skipped=1)。
- 真实 E2E：`PIP_CACHE_DIR=D:/清理工具/build/pip-e2e/cache`，放入 `cache/wheels/demo-1.0-py3-none-any.whl`；`p322-pip-clean --apply --confirm PIP_CACHE_PURGE` 返回 `completed`、`exit_code=0`、`stdout_tail=Files removed: 1`，演示文件消失，真实 pip 缓存未被触碰。
- GUI：第 15 页“pip 缓存（P3.2.2）”，位于 npm 页后、隔离与回档前；无路径输入，唯一确认勾选框，缺解释器/pip 或提升时禁用执行。
- 文档：`docs/P3_2_2_IMPLEMENTATION.md` 新增 8.1；P3.2 规格状态已改为 npm+pip 已实现并包含在 1.4.0 候选包。
- 1.4.0 候选包（已归档）：`release/archive/1.4.0/CleanTool-1.4.0-p3.2.2-embed-win64.zip`，15,460,199 B，SHA256 `b52e97f26bc375771958dc3fa62aff969f8378aab8bfe7795dc8d977e2c2e60a`，2026-11-29T15:33:51Z，1,386 条目，无 `.pyc`/`tools/`/`reports/`；包外 smoke 11/11，包内 GUI 15 页签，包内 fake `PIP_CACHE_DIR` E2E 为 `completed`/`external_command=true`/`deleted_anything=false`；1.3.0 已归档到 `release/archive/1.3.0/`。

## 14. P3.2.3 Delivery Optimization 官方缓存清理（1.5.0-p3.2.3 候选包，2026-11-29）

- 范围：只做 Delivery Optimization（DO），固定 `DELIVERY_OPTIMIZATION_CACHE`；Windows Update 下载缓存与 Windows.old 仍无入口，仍不接受“停服务后直接删目录”。
- 固定命令：`powershell.exe -NoLogo -NoProfile -NonInteractive -Command $ErrorActionPreference='Stop'; Delete-DeliveryOptimizationCache -Force`；不带 `-IncludePinnedFiles`，pinned 文件保留；每次操作都走 UAC，不缓存授权、不做计划任务、不允许取消。
- 安全语义：DO 是 Microsoft 签名的官方 cmdlet；本工具代码不提升，只通过 `ShellExecuteExW(runas)` 启动固定参数的 powershell；UAC 取消（1223）记 `cancelled`，非零退出不当作成功；状态目录不可写时 fail-closed 不启动；崩溃遗留 `starting/running` 在下次启动标 `unknown`，不自动重试。
- 不可回档：DO 缓存删除后没有隔离副本；`deleted_anything=false`、`official_maintenance=true`，释放量只作为 C: 可用空间观测差值，不进入四个隔离数字。
- 代码：`cleantool/p323.py`（固定操作、cmdlet 探测、环境门禁、runas、状态/历史/日志、对账）、`ScanService.p323_*` 与 `capabilities.delivery_optimization`、CLI `p323-status`/`p323-preview`/`p323-clean`、GUI 第 11 页“DO 缓存”。
- 删除原语审计：p323.py 不含 `os.remove(`/`os.unlink(`/`shutil.rmtree(`/`DeleteFileW`/`RemoveDirectoryW`/`MoveFileExW`；只有一处 `subprocess.run`，用于只读 cmdlet 探测。
- 测试：`tests/test_p323.py` 19 个（固定 argv/无 pinned、拒绝矩阵、UAC 取消、非零退出、崩溃 unknown、状态目录不可写、elevated/UAC 策略、无删除原语、三个 schema、CLI、ScanService 槽释放、缺确认不占槽）；全量 344 tests OK (skipped=1)；GUI 16 页签构造通过。
- 本机限制：Windows 10.0.26200，cmdlet 存在，但 `HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System` 的 `ConsentPromptBehaviorAdmin=0`、`EnableLUA=1`，`p323-preview` 返回 `can_run=false`、`reason=UAC_PROMPT_DISABLED`。因此没有执行真实 DO 删除；真机验收需恢复默认 UAC 提示（5），不能由本工具修改策略。
- 文档：`docs/P3_2_3_SPEC.md`、`docs/P3_2_3_IMPLEMENTATION.md`；P3.2 规格状态已改 DO 已实现。
- 1.5.0 候选包：`release/CleanTool-1.5.0-p3.2.3-embed-win64.zip`，15,471,676 B，SHA256 `17987dab0868e3ba5eb34ab1311526b95550fe7a38bcf53f57a4b9cd61fc649f`，2026-11-29T16:04:52Z，1,390 条目，无 `.pyc`/`tools/`/`reports/`；包外 smoke 11/11，包内 GUI 16 页签，包内 `p323-status`/`p323-preview` 只读通过；1.4.0 已归档到 `release/archive/1.4.0/`。

## 15. P3.3 启动数据目录预检（1.5.2-p3.3 候选包，2026-11-29）

- 范围：只 gate 四个写索引的扫描入口（`start_candidate_scan`、`start_occupancy_scan`、`p2_scan`、`p321_scan`）；不 gate 隔离/恢复/释放/purge，这些入口继续按各自规则 fail-closed。
- 动机：真实 GUI 曾在 `%LOCALAPPDATA%\CleanTool\index` 不可写时报 `OperationalError: unable to open database file`；预检把英文异常提前变成带路径的中文提示。
- 实现：`cleantool/preflight.py` 检查 index/logs/quarantine；目标不存在但最近存在祖先可写时 `will_create=true`，不创建目录；探针用 `tempfile.NamedTemporaryFile(delete=True)`，不新增删除原语；单个检查 3 秒超时返回 `TIMEOUT`。
- TIMEOUT 粘性：`ScanService.data_dir_preflight` 缓存结果，含 TIMEOUT 时后续扫描不再新建阻塞线程；只有 `force=True` 才重试，修好权限后需重启或显式 force。
- GUI：失败时禁用 `btn_rescan`/`btn_occupancy`/`p2_scan_btn`/`p321_scan_btn`，横幅最高优先级显示具体路径；恢复后重新启用并刷新 P2/P3.2.1 策略，无需重启。
- 测试：`tests/test_preflight.py` 7 个、`tests/test_gui_preflight.py` 2 个；全量 355 tests OK (skipped=1)；selfcheck 基线 red=66 yellow=20 green=89 total=175 operations=6。
- 1.5.2 候选包：`release/CleanTool-1.5.2-p3.3-embed-win64.zip`，15,471,788 B，SHA256 `86c0776dee016b7d472b6cb34bbc4e2bc737f9bf55de2925bdfd7b43bd90eafb`，2026-11-29T18:05:48Z，1,391 条目，无 `.pyc`/`tools/`/`reports/`；包外 smoke 12/12；包内 Tk 8.6 与黄色释放/恢复行为验证通过；1.5.1 与 1.5.0 已归档到 `release/archive/1.5.1/`、`release/archive/1.5.0/`。
- 1.5.2 只修黄色语义：`purge.py` 对黄色条目不因原路径重新生成而拒绝，只释放隔离副本；`quarantine.py` 对黄色条目在原路径存在时直接 `RESTORE_TARGET_EXISTS`，不生成 `.restored-*`。绿色语义不变。

## 16. 1.5.3 发布声明、1.5.4 评审修正与 1.5.5 确认按钮（2026-11-30）

- 1.5.3 的发布文档曾写“已完成五模块代码评审”，但当时只有实现与测试，没有逐模块评审记录；该声明已作废。
- 本轮完成评审并修复三个问题：npm 子进程过滤 `NODE_OPTIONS`/`NODE_PATH`（`cleantool/p322.py:37`、`:172`）；pip 子进程过滤 `PYTHONPATH`/`PYTHONHOME`/`PYTHONSTARTUP`（`cleantool/p322_pip.py:40`、`:173`）；DO 可用空间盘符改用 `GetWindowsDirectoryW`（`cleantool/p3.py:72`，`cleantool/p323.py` 复用）。
- 评审全文见 `docs/P3_3_CODE_REVIEW.md`；1.5.3、1.5.4 均已归档，1.5.5 为当前内部候选包，仍需普通桌面、真实 UAC/DO、第二台机器和真实 npm/pip 缓存验证。
- 全量 361 tests OK (skipped=1)；1.5.5 包 `release/CleanTool-1.5.5-p3.3-embed-win64.zip`，15,473,013 B，SHA256 `d4940781432d3c61b89f27f7012aac9790166bea3b3f161425624a51fae435c5`，2026-11-30T06:34:49Z，1,391 条目；包外 smoke 12/12；包内 16 页签、P3.2.1 合成闭环、npm/pip fake cache、DO 只读 status/preview 通过；1.5.3 归档到 `release/archive/1.5.3/`，1.5.4 归档到 `release/archive/1.5.4/`。2026-11-30 06:29 又以最终 1.5.5 包重跑三项包内验收：P3.2.1 闭环 2 条候选隔离 3328 B 后全部恢复、Chrome `model.bin` SHA256 一致；npm fake cache `exit_code=0`/2765 ms；pip fake cache `exit_code=0`/391 ms/`Files removed: 1`；DO 仍 `UAC_PROMPT_DISABLED` fail-closed；GUI 按钮确认门控 `disabled→normal→disabled` 实测通过。
- 1.5.5 只修 npm/pip 确认交互：未勾选确认框时 `p322_run_btn` 与 `p322_pip_run_btn` 保持 disabled，勾选后由 `_p322_sync_run_state`/`_p322_pip_sync_run_state` 启用；没有改固定命令、缓存路径、超时、环境过滤、扫描/隔离/释放逻辑。
- 非提升可执行文件覆盖变量 `CLEANTOOL_NODE_EXE`、`CLEANTOOL_NPM_CLI`、`CLEANTOOL_PIP_PYTHON` 保留为诊断/测试用；它们只选择用户级可执行文件，不涉及提权，也不改变固定 argv。
- DO 的 PowerShell 路径由 `%SystemRoot%\System32` 派生，不读环境变量选择解释器；npm/pip 的 argv 固定、`shell=False`、非提权。

## 17. P4 容量水位与卸载安全（源码 1.6.0-p4，2026-11-30）

- 范围：只增加读数与记录，不增加删除/移动/子进程/提权入口；`deleted_anything` 恒 `false`，P4 数字不进入四个隔离数字。
- 模块：`cleantool/p4.py`（水位、快照 JSONL、卸载基线），`cleantool/service.py` 增加 `p4_state_dir`/`p4_space_reader` 注入与 5 个方法，`cleantool/cli.py` 增加 `p4-watermark`/`p4-snapshot`/`p4-snapshots`/`p4-uninstall-begin`/`p4-uninstall-end`，`cleantool/gui.py` 增加第 17 页签“容量水位（P4）”与状态栏常驻水位。
- 阈值：`low = max(5 GiB, total // 10)`、`critical = max(2 GiB, total // 20)`；总量盘符由 `cleantool/p3.py:system_drive_root()`（`GetWindowsDirectoryW`）派生，不信任 `%SystemDrive%`；读数失败返回 `unknown` 且 `free_bytes=None`，不伪造 0。
- 快照：`%LOCALAPPDATA%\CleanTool\p4\p4-snapshots.jsonl` 直接 append + flush + fsync；读取时跳过损坏行并给出 `skipped_lines`；`STATE_UNWRITABLE` 表示目录不可写，不静默丢数据。
- 卸载基线：`uninstall-begin` 写 `kind=uninstall-begin`、`label=uninstall:<名称>`；`uninstall-end` 写 `kind=uninstall-end` 并带 `opened_snapshot_id`，用 `free_delta` 表示观测差；未闭合基线再 begin 返回 `UNINSTALL_ALREADY_OPEN`，无基线 end 返回 `NO_OPEN_BASELINE`，空名称返回 `APP_REQUIRED`。
- GUI 只读：第 17 页签四个动作（刷新水位/记录快照/记录卸载前基线/卸载后对比）都没有路径输入、没有提权、没有外部命令；阈值缺失显示“未知（读数不完整）”，不拿 `None` 去格式化。
- 测试：`tests/test_p4.py` 19 条（阈值边界、读数失败、快照往返、损坏行计数、`STATE_UNWRITABLE`、基线开合/重复拒绝、空名称、读数失败时 delta 为 None、源码级无删除/子进程、CLI 命令存在、GUI 页签渲染与 unknown 显示）；全量 380 tests OK (skipped=1)。
- 包内烟雾：`build/gui_smoke_160.py` 构造 17 页签，确认“容量水位（P4）”存在、状态栏水位有文字、点“记录快照”能写出一条快照；`build/gui_smoke_155.py` 保留为 1.5.5 的 16 页签基线。
- 尚未做：P4 未进入任何发布包；版本号仍 `1.5.5-p3.3`，等 P3.4 与收尾完成后再统一切到 `1.6.0-p4` 并打包。

## 18. 1.6.0-p4 开发增量：P4 与 P3.4（2026-11-30）

- P4 只读容量水位与卸载对比：`cleantool/p4.py`（水位四态、阈值 `max(5 GiB,10%)`/`max(2 GiB,5%)`、JSONL 快照 append+fsync、`p4-uninstall-begin/end` 基线）；CLI 五个 `p4-*`；GUI 第 17 页签与状态栏水位。模块内无删除/移动/子进程/提权，`deleted_anything` 恒 false。
- P3.4：黄色可清理集 4→6 条（新增 `YELLOW-VSCODE-LOGS`、`YELLOW-VSCODE-CRASHPAD`，allowlist `p3-yellow-2`）；`cleantool/p324_store.py` 固定 scoop/yarn/pnpm 官方命令（`SCOOP_CACHE_CLEAN`/`YARN_CACHE_CLEAN`/`PNPM_STORE_PRUNE`），无 shell、无路径输入、默认预览、确认后执行、不重试、非提权；其余 14 条黄规则只读路线页。GUI 第 18 页签“开发缓存（P3.4）”。
- GUI 审计补口：`NpmCacheService(state_dir=default_data_dir()/"p322")` 与 `PipCacheService(.../"p322-pip")`，GUI 执行也会写 `p322.log`/`p322-pip.log`。
- 测试：全量 397 tests OK (skipped=1)；新增 `tests/test_p4.py` 19 条、`tests/test_p324.py` 16 条；`build/gui_smoke_160.py` 断言 18 页签与 P4/P3.4 控件状态。
- 版本号升到 `1.6.0-p4`，仅开发标记；1.5.5 候选包与其验收状态不变。发布包待重新构建。
- 2026-11-30 补：`cleantool/p324_store.py` 新增 `YELLOW_RULE_COVERAGE`/`COVERAGE_KINDS`/`coverage()`/`coverage_gaps()`，`p324-map` 结果带 `coverage`；`tests/test_p324.py::CoverageTests` 4 条断言 20 条黄规则无孤儿。此前 5 条包管理器规则（npm/pip/scoop/yarn/pnpm）虽由 p322/p324 执行但未登记，属于账本缺口。全量 401 tests OK。

## §19 完整报告导出（1.6.0-p4 收尾）

- `cleantool/full_report.py`：`build_report(service)` 只读汇总（规则版本计数、P4 水位、隔离区 summary、p2_due、P3.2.1 策略、P3.4 覆盖账本、最近 5 条快照、p322/p322-pip/p324/p3 审计日志尾巴 20 行），任一分节失败带 `error` 不中断；`render_markdown()` 输出六节；`write_report()` 仅在显式路径写 `.md`/`.json`，未知格式抛 `ValueError`。
- CLI：`report [--out PATH] [--json]`；无 `--out` 打印 Markdown（或 JSON），有 `--out` 写文件并提示“含本机路径，外发请用 diagnostics”。
- GUI：支持与诊断页新增“导出完整报告”按钮（`_export_full_report`），默认文件名 `CleanTool-report-YYYYmmdd-HHMMSS.md`。
- 测试：`tests/test_full_report.py` 6 条（结构、分节失败容错、Markdown 六节与边界、md/json 写盘、非法格式、日志尾巴）。
- 事故记录：实现时误把此模块写到已存在的 `cleantool/report.py`（扫描渲染助手），已从 1.6.0-p4 发布包内恢复原文件，新模块改名为 `full_report.py`；教训是新建模块前先 `glob` 确认同名文件。

## 20. 回归自动化与 P3.4 路线页性能（2026-11-30）

- 新增 `build/run_regression.sh`：单元测试 → GUI 18 页签烟雾 → P3.2.1 六条黄色闭环 → npm/pip 伪造缓存 E2E，最后打印 `REGRESSION=PASS/FAIL`；`--quick` 只跑单元测试。此前这些命令散落在文档里，靠人记忆执行。
- 修一个真实 UX 缺陷：GUI 第 18 页签刷新时同步调用 `service.p324_route_map()`（默认 `measure=True`），会逐目录 `measure_tree`，在 Windows Update 下载目录很大时可能卡住界面数秒。现在 `route_map()` 返回 `measured` 标记，GUI 传 `measure=False`（只列路径不统计），大小仍可用 CLI `p324-map` 获取；新增 `test_measure_false_skips_tree_walk` 锁定该行为。

## 21. 审计日志与日志轮转（2026-11-30）

- 问题：`p322.log`、`p322-pip.log`、`p324.log`、`p3.log` 此前只追加、从不轮转。长期使用（尤其 GUI 每次执行都写）会让 `%LOCALAPPDATA%\CleanTool` 无限增长。
- 新增 `cleantool/auditlog.py`：`append_json_line(path, data)` 与 `append_text_line(path, text)`，阈值 `AUDIT_MAX_BYTES = 512 KiB`，超过后把当前文件 `os.replace` 成 `<name>.1`（覆盖上一份备份）再追加。只用 `os.replace`，没有删除原语；轮转失败返回 False，不影响命令结果。
- 四个模块改为调用该助手：`cleantool/p322.py`、`cleantool/p322_pip.py`、`cleantool/p324_store.py`（JSON 行）与 `cleantool/p3.py` 的 `_append_log`（文本行）。`p3` 的 history 与 P4 快照是状态数据，不参与轮转，避免读回时丢基线/丢失记录。
- 新增 `tests/test_auditlog.py` 5 条：追加、超限轮转、只保留一份备份、文本行去尾换行、写失败返回 False 不抛异常。


## 22. P4 隔离策略：保留期、暂存上限与可选 EFS（2026-11-30）

- 新增 `cleantool/settings.py`：schema `cleantool.settings.v1`，字段 `retention_days`（0–365，默认 3）、`quota_bytes`（默认 5 GiB，0=不限）、`encrypt_quarantine`（默认 false）。读损坏文件回默认而不是让扫描失败；写盘用 `.tmp` + `os.replace`。
- 保留期来源改为“设置优先、CLI 参数覆盖”：9 个 `--retention-days` 参数默认值从 3 改成 None；GUI“隔离与回档”页顶部新增“隔离策略”面板（3/7/14/30 天、暂存上限下拉、EFS 复选框、应用）。
- 暂存上限在 `QuarantineService.quarantine_file` 内校验：`st_after` 确认后、创建条目之前，调用 `_check_quota(size)`；超限返回 `QUARANTINE_QUOTA_EXCEEDED`，文件留在原处。`usage_bytes()` 只累加非 restored/purged 条目，`set_policy()` 可运行时放宽。
- 可选 EFS：`cleantool/qcrypt.py`（`EncryptFileW`/`DecryptFileW` 来自 **advapi32**，不是 kernel32；第一版误用 kernel32 报 “function not found”，已修）。`QuarantineService` 增加 `encryptor`/`decryptor` 注入点与 `encryption.json` 批次 sidecar（不进 manifest，避免 manifest 校验受加密状态影响）；恢复前解密，失败拒绝 `DECRYPT_FAILED`；无解密器拒绝 `ENCRYPTION_UNAVAILABLE`；加密失败转 `needs_review`/`ENCRYPT_FAILED` 但副本可恢复。
- `quarantine_settings()` 增加 `encrypt_quarantine` 与 `encryption_probe`（在隔离根写探针文件实测，缓存结果）；CLI/GUI 都显示“本卷不可用”及原因，不把探测失败当成加密成功。
- 测试：`tests/test_settings.py` 15 条（新增 4 条加密：成功往返、加密失败仍可恢复、无解密器拒绝、解密失败拒绝）；全量 428 tests OK (skipped=1)。
- 未做：卸载“三选一”的语义仍待确认（路线图 P4 的一项），当前 P4 卸载能力仍是“前基线 → 后对比”。


## 23. P4 卸载“三选一”：跟踪模式（2026-11-30）

- 需求来自用户确认：卸载前可选“只记基线 / 记基线并对比 / 对比并自动导出报告”。
- `cleantool/settings.py` 增加 `uninstall_mode`（`baseline`/`compare`/`report`，默认 `compare`），非法值回 `compare`。
- `P4Service` 构造参数 `uninstall_mode`、`set_uninstall_mode()`、`uninstall_mode` 属性；`uninstall_begin()` 的消息按模式变化并在结果里带 `uninstall_mode`；`uninstall_end()` 结果增加 `uninstall_mode` 与 `report_suggested`（仅 report 模式为 true）。
- `ScanService.p4_mode()` / `set_p4_mode(mode)`：非法抛 `ValueError`，合法则写入设置文件并同步 P4 服务。
- CLI：新增 `p4-mode [--set baseline|compare|report] [--json]`；五个 `p4-*` 命令都支持 `--settings-path`；`p4-uninstall-end --report-out PATH` 写完整报告，report 模式下不给路径则写到 `<数据目录>/reports/uninstall-<snapshot_id>.md`。
- GUI：P4 页签新增单选框（只记基线 / 记基线并对比 / 对比并导出报告），切换即 `set_p4_mode` 持久化；`_refresh_p4` 回填当前模式；report 模式对比完成后 `_p4_write_report` 自动写报告并在页签显示路径（失败只提示，不中断）。
- 测试：`tests/test_settings.py` 新增 `UninstallModeTests` 3 条（非法值回退、P4Service 记录模式与报告建议、ScanService 持久化与 ValueError）；`tests/test_p4.py` 的 CLI 断言加入 `p4-mode`、GUI 断言加入 `p4_mode_var`。全量 **431 tests OK (skipped=1)**，`GUI_SMOKE=OK`。


## 24. P5 离线规则包（2026-11-30）

- 边界：离线包只允许改 `title`/`explain`/`why`（各 ≤4000 字），不能新增规则或改 `pattern`/`tier`/`auto_select`/`deletable`；防止外部文本扩大删除面。
- `cleantool/rulepack.py`：`payload_sha256` 按 `rule_id` 排序的规范 JSON 计算；`validate_pack` 错误码 `PACK_SCHEMA`/`PACK_EMPTY`/`PACK_BAD_FIELD`/`UNKNOWN_RULE`/`DUPLICATE_RULE`/`HASH_MISMATCH`；`load_pack` 另报 `PACK_NOT_FOUND`/`PACK_INVALID_JSON`；`save_overlay` 用 tmp + `os.replace`。
- `RuleService(overlay_path=...)` 在启动时合并 overlay（先记 `green_ids`，再用更新后的 rules 重建 green_rules）；`ScanService.rulepack_status()/apply_rulepack()/clear_rulepack()`。
- CLI `rulepack-inspect/apply/status/clear`；GUI 规则库页签新增“导入离线解释包…”“清除离线包”与状态标签。
- 测试：`tests/test_rulepack.py` 14 条（含 CLI 注册与 status 路径断言）；全量 **445 tests OK (skipped=1)**，GUI_SMOKE=OK。
- 回归语义修正：`build/p321_e2e_160.sh` 在计划因 `APP_RUNNING` 被拒时退出码 3 并打印 `E2E=SKIP`；`build/run_regression.sh` 把 3 记为 `SKIP`（不当作 PASS），其余失败仍为 FAIL。之前脚本在应用运行时会“绿着”走完空流程，是测试缺陷。
- 包重建：`9f4a2c6ecd8c71c0b2d1aa11c8966a4c2cc226050aa29925bd8267eb4022ae3e`，15,519,613 B，1,401 条目，built 2026-11-30T18:59:46Z；包内 rulepack-inspect/apply/status/clear 实测通过，VS Code 3 条黄色闭环 `LOG_SHA_MATCH=true`（Chrome 运行中，6 条闭环按设计跳过）。

## 25. P6 软件规则扩充（2026-11-30）

- 规则源确认：`cleantool/catalog.py` 是唯一真源（`build_red_rules/build_yellow_rules/build_green_rules`），`rules/*.json` 由 `tools/export_rules.py` 导出；先手工改 `rules/yellow.json` 后 selfcheck 仍是旧计数，说明导出会整体覆盖。
- 第一次尝试给 Teams/Slack/Discord/Edge/WER 各加一条黄色只读规则，撞上已有绿规则（`_ELECTRON_CACHE_SPECS`、`_BROWSER_CACHE_SPECS`、WER 段）：`test_every_rule_self_classifies` 报 `GREEN-SLACK-CACHE` 分类成 yellow——因为黄规则先匹配，会把本来可清理的绿缓存挡住。全部撤回，只保留 `YELLOW-SPOTIFY-STORAGE`（Spotify 离线音频，无绿规则）。
- 真正扩充走绿规则：`_ELECTRON_CACHE_SPECS` 增加 `Signal`（`%APPDATA%\Signal`）、`Element`（`%APPDATA%\Element`），各 4 条（Cache / Code Cache / GPUCache / Service Worker CacheStorage）。路径依据 Electron/Chromium 约定与 Signal 社区清理工具列出的 `%AppData%\Signal\{Cache,Code Cache,GPUCache}`。
- 导出：`python tools/export_rules.py --version p1.2-catalog-1` → 红 66 / 黄 21 / 绿 97 / operations 6，`rules_hash=sha256:edcfce6e185443560d9db4236631aab8e6ec1787f545f94e0553cdcd09968a7c`；`selfcheck` → red=66 yellow=21 green=97 total=184。
- 三份 allowlist：`release/p2_allowlist.json` 升 `p2-release-3`（仍 82 条；新绿规则不进可清理集，P2 计划记 `NOT_IN_ALLOWLIST`）；`release/p3_yellow_allowlist.json` 仍 `p3-yellow-3`、6 条，只更新 `rules_version`/`rules_hash`/`allowlist_hash=sha256:062ccd0286d3f78f6e1afa707befc4e93550fcdb5f808817611b84c266a04c1b`。
- 黄色覆盖账本：`YELLOW_RULE_COVERAGE` 增 `YELLOW-SPOTIFY-STORAGE`（read_only_route），`ROUTE_DEFINITIONS` 增第 5 组“常见应用缓存与错误报告（只读）”（本轮最后只保留 Spotify 一条；Teams/Slack/Discord/WER 条目随规则撤回）；`coverage()` total 21、`read_only_route` 9。
- 测试同步：`test_catalog`/`test_yellowmap` 黄 20→21；`test_rules_store` 66/21/97/184；`test_full_report` total 184、coverage 21；`test_p2_safety` `p2-release-3`；`test_env_temp_rules` 98/97 与 `p1.2-catalog-1`；`test_p324::CoverageTests` 改为按 `coverage()["total"]` 与规则包动态断言，不再硬编码 20。全量 **445 tests OK (skipped=1)**。

