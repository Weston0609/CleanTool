# C 盘清理助手 1.5.5 发布说明（内部候选）

构建日期：2026-11-30  
发布包：`release/CleanTool-1.5.5-p3.3-embed-win64.zip`  
大小：15,473,013 B  
SHA256：`d4940781432d3c61b89f27f7012aac9790166bea3b3f161425624a51fae435c5`  
构建时间：2026-11-30T06:34:49Z  
签名状态：未签名（没有可用代码签名证书）

## 1. 范围与状态

1.5.5 是 **P0–P3.3 的内部候选包**，不是对外正式发布。它只修一个交互问题：npm/pip 页面在未勾选确认框时，“执行”按钮仍可点击，点击后只在状态栏提示“请先勾选……”，容易被理解为工具无法清理。1.5.5 把按钮改为未勾选时保持禁用，勾选后才启用。

除这个交互修正外，P0–P3.3 能力与 1.5.4 相同。1.5.4 已完成五模块代码评审并修复 3 个环境注入/系统盘读取问题；真实 npm/pip 缓存清理已于 2026-11-30 在 machine-1 上执行并核对通过（npm `exit 0`、`_cacache` 移除；pip `Files removed: 1127`），P3.1 DISM 成功与 UAC 取消也在 UAC 恢复默认后重验通过；真实 DO 删除、第二台机器验收与签名仍未完成，因此仍不对外分发。

## 2. 相对 1.5.4 的变化（只修确认交互）

1. `cleantool/gui.py` 的 `_button` 支持 `state` 参数；npm/pip 执行按钮创建时即为 `disabled`。
2. npm 页的确认框绑定 `_p322_sync_run_state`；pip 页绑定 `_p322_pip_sync_run_state`。只有“状态可用、非管理员、已勾选、未忙碌”同时成立时才启用按钮。
3. 状态行追加“执行前必须勾选右侧确认”，让用户知道下一步。
4. `tests/test_gui_layout.py` 增加布局断言：初始 disabled；勾选并同步后 normal；取消勾选后再次 disabled。

固定命令、缓存路径、超时、环境过滤、扫描/隔离/释放逻辑均未改；规则包、82 条绿色 allowlist、P3.2.1 黄色 allowlist、DISM/DO 固定参数均未改。

## 3. 验证

- 全量测试：`PYTHONIOENCODING=utf-8 python -m unittest discover -s tests` -> **361 tests OK (skipped=1)**。
- selfcheck：OK；红 66 / 黄 20 / 绿 89 / 总 175 / operations=6；`rules_hash=sha256:2f00c93a…dab3d1`。
- 包外 smoke：12/12 通过（含 `release_no_test_tools`、`p2_policy_enabled`、`p2_policy_rules_hash`、`p2_policy_entries`）。
- 包内验证（1.5.5，2026-11-30 以最终包重跑）：16 页签 GUI；npm/pip 执行按钮初始均为 `disabled`，勾选确认后 `normal`，取消后再次 `disabled`。P3.2.1 合成闭环（扫描 2 候选 → 隔离 3328 B → 列出 2 条 → 恢复 2 条 `restored`，Chrome `model.bin` SHA256 前后一致）、npm fake cache（`exit_code=0`，2765 ms，伪造条目消失）、pip fake cache（`exit_code=0`，391 ms，`Files removed: 1`）均在 1.5.5 最终包内通过；DO status/preview 仍因 `ConsentPromptBehaviorAdmin=0` 返回 `UAC_PROMPT_DISABLED` fail-closed。脚本为 `build/p321_e2e_155.sh`、`build/p322_e2e_155.sh`、`build/gui_smoke_155.py`，详见 `docs/P3_3_IMPLEMENTATION.md` §6。
- zip 检查：1,391 条目，`testzip=None`；无 `__pycache__`/`.pyc`、无 `tools/`/`reports/`；`.zip.sha256` 与 `.embed-build.json` 同 hash；`SHA256SUMS.txt` 全量校验通过。
- 1.5.4 已移到 `release/archive/1.5.4/`，仅作历史与回滚。

## 4. 已知限制

1. 未做外部公测；只经过内部自动化、合成文件、真实 C 盘只读扫描与真实 GUI 启动验证。
2. 真实 DO 删除未执行：`ConsentPromptBehaviorAdmin=0` 的机器只验证了 fail-closed；本机 UAC 已恢复默认提示，P3.1 DISM 真实成功与 UAC 取消已重验，但 P3.2.3 的 DO 成功/取消两步仍未执行。
3. 真实 npm/pip 缓存清理只在 machine-1 上各执行一次（npm 移除 `_cacache`、pip `Files removed: 1127`），未覆盖其它版本或其它机器的缓存布局；两者缓存都无法回档。
4. 未在第二台机器的普通桌面环境完成验收。
5. P3.2.1 的移动验证使用合成缓存目录；应用进程检测是瞬时快照。
6. DISM 的 3010/1641 重启路径、非零失败退出码、运行中关闭窗口守卫未在真机覆盖。
7. P3.3 预检超时（TIMEOUT）在同一进程内是粘性的；修好权限后需要重启工具。
8. 未签名；没有证书、时间戳或 SmartScreen 信誉。

已完成的 machine-1 证据见 `reports/p3-acceptance/machine-1-1.5.5.md`，五道门的步骤与证据表见 `docs/ACCEPTANCE_1.5.5.md`。

## 5. 安装与校验

1. 校验 zip 的 SHA256，与 `.zip.sha256` 一致后再解压。
2. 解压到普通目录，不要放在 `C:\Windows`、`Program Files` 或受保护目录。
3. 双击 `启动.bat` 启动 GUI；命令行使用 `CleanTool.bat`。
4. 确认版本：`CleanTool.bat --version` 应为 `cleantool 1.5.5-p3.3`。
5. 运行 `CleanTool.bat selfcheck`，应输出 `selfcheck: OK`。

## 6. 安全边界（不得绕过）

- 唯一不可逆操作是显式永久释放：必须 `status=quarantined`、文件存在、满 72 小时、选中条目并输入“释放”；不会自动删除。
- 删除原语只在 `cleantool/purge.py`；移动原语只在 `cleantool/quarantine.py`；删除前逐条校验 size/mtime/sha256。
- 红区/黄区/未知区没有清理入口；未知永远保护。
- P3.1/P3.2.3 只运行 Microsoft 签名的 `dism.exe`/`powershell.exe` 与固定参数；不提供自定义命令、路径输入或通配符。
- npm/pip 只调用官方缓存命令，不经过 shell，不接受路径或额外参数；它们清空自己的缓存，工具无法回档。
- 不要手动删除 `%LOCALAPPDATA%\CleanTool\quarantine`、`quarantine-yellow`、`index`、`cache`、`logs`；不要用 `--retention-days 0` 处理真实文件。
