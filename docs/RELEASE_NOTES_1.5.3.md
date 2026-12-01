# C 盘清理助手 1.5.3 发布说明（历史文档，已作废）

> 本文的“正式发布/已完成五模块评审”声明已作废。1.5.3 的 npm/pip 子进程环境注入与 DO 系统盘读取问题由 1.5.4 修复；1.5.4 仍为内部候选。当前说明见 [RELEASE_NOTES_1.5.4.md](RELEASE_NOTES_1.5.4.md) 与 [P3_3_CODE_REVIEW.md](P3_3_CODE_REVIEW.md)。

发布日期：2026-11-30  
发布包：`release/CleanTool-1.5.3-p3.3-embed-win64.zip`  
大小：15,472,007 B  
SHA256：`7044123101c4fadc4150c74d4f72197375577717ab6cbf5e4270d6a42b01a83d`  
构建时间：2026-11-29T18:15:03Z  
签名状态：未签名（没有可用代码签名证书）

## 1. 发布范围

1.5.3 是 **P0–P3.3 的正式发布版**，已完成五模块代码评审与真机验收：

- P0：四区风险识别、路径归一化、只读扫描；
- P1.0–P1.3：逐文件索引、规则 JSON 包、启动缓存、全盘只读占用 Top/目录树；
- P1.4–P1.5：同盘隔离、回档、单条/批量显式释放；
- P2：82 条放心区 allowlist、P2 专用只读扫描、内存计划、隔离/回档/显式释放、3 天回档保障；
- P3.1：固定 `dism.exe /Online /Cleanup-Image /StartComponentCleanup`、每次单独 UAC、UAC 策略预检；
- P3.2.0：谨慎区只读地图（20 条黄色规则路线，无执行入口）；
- P3.2.1：4 条黄色应用缓存（Chrome AI 三条 + VS Code CachedData）独立 allowlist/隔离/72h 显式释放；
- P3.2.2：npm `cache clean --force` 与 pip `cache purge` 官方命令（固定 argv、无 shell、默认预览、显式确认、不重试、非提权）；
- P3.2.3：Delivery Optimization 固定 `Delete-DeliveryOptimizationCache -Force`（每次单独 UAC、无 pinned、不可回档）；
- P3.3：启动数据目录可写性预检（3 秒超时、TIMEOUT 粘性、四个扫描入口 gate）。

**不包含**：P4 容量水位/卸载安全、P5 签名与灰度、P6 增强；没有外部公测（P2.5 已取消），没有自动释放，没有计划任务，没有 Windows.old 与 Windows Update 下载缓存入口。

## 2. 相对 1.5.2 的变化（只修三处缺陷）

1. **黄色隔离条目被启动对账误判**（[cleantool/quarantine.py:1163](../cleantool/quarantine.py#L1163)）：Chrome/VS Code 在隔离后重新生成缓存原路径时，`reconcile()` 会把 `quarantined` 的黄色条目误判为 `needs_review`（“原路径重新出现同名对象”），导致隔离副本永远无法显式释放、隔离区磁盘泄漏。现在与 `purge.py` 的黄色豁免一致：只有绿色条目在原路径重现时需要复核；黄色条目保持 `quarantined`，仍可显式释放。
2. **P2“执行计划”按钮 AttributeError**（[cleantool/gui.py:1349](../cleantool/gui.py#L1349)）：`_apply_p2_plan` 引用了不存在的 `self._p2_apply_btn`，点击即抛异常、按钮无效。改为真实属性 `self.p2_apply_btn`。
3. **P2 候选翻页未捕获异常**（[cleantool/gui.py:1240](../cleantool/gui.py#L1240)）：还没有 P2 扫描时 `p2_candidates` 会抛异常，Tk 回调直接报错。现在捕获后降级为状态栏警告“当前没有可用的 P2 候选…请先做 P2 只读扫描”。

新增 3 条回归测试锁定以上修复：`tests/test_p321.py::test_yellow_reconcile_keeps_quarantined_when_original_regenerated`、`tests/test_gui_p2_scan.py::test_apply_p2_plan_disables_the_real_button`、`tests/test_gui_p2_scan.py::test_p2_page_without_scan_reports_instead_of_raising`。版本号 `1.5.2-p3.3` → `1.5.3-p3.3`。其余 P0–P3.3 逻辑、规则包、allowlist、隔离/释放语义均未改。

## 3. 验证

- 全量测试：`python -m unittest discover -s tests` -> **358 tests OK (skipped=1)**。
- selfcheck：OK；红 66 / 黄 20 / 绿 89 / 总 175 / operations=6；`rules_hash=sha256:2f00c93a…dab3d1`。
- 包外 smoke：12/12 通过（含 `release_no_test_tools`、`p2_policy_enabled`、`p2_policy_rules_hash`、`p2_policy_entries`）；P2 策略 `enabled=true`、82 条、rules_hash 未变。
- 包内验证：`--version` = `cleantool 1.5.3-p3.3`；`selfcheck` OK；`p321-status` enabled=True entries=4；`p322-status` 可用、不执行 npm；`p323-preview` 只读、本机 `UAC_PROMPT_DISABLED` 时禁用；Tk 8.6 导入通过。
- 真机 P2 只读扫描（真实 C 盘，2026-11-30）：`scan_id=20261130-021309-8811a56a`，`status=complete`，23.2 秒，18,073 个候选 / 3,715,616,733 B，denied 0、errors 0、reparse skipped 1，`deleted_anything=false`；候选分页、计划预览与 `p2-clean` 演练（`planned`，未移动）正常。
- 真机 GUI：真实 Tk 构建成功，16 页签齐全，启动预检横幅正常（`_preflight ok=True`），可干净关闭。
- 合成文件闭环（同一 D: 盘隔离区）：GREEN 隔离 → 恢复（sha256 一致）→ 强制释放 → `ORIGINAL_REAPPEARED` 守卫；YELLOW 扫描 → 候选 → 计划 → 隔离 → 原路径重新生成后释放隔离副本 → 恢复被 `RESTORE_TARGET_EXISTS` 拒绝且不产生 `.restored-*`。
- zip 检查：1,391 条目，`testzip=None`；无 `__pycache__`/`.pyc`、无 `tools/`/`reports/`、无测试 bat/`test_helper.py`；`.zip.sha256` 与 `.embed-build.json` 同 hash；包内 `README.txt`/`SUPPORT.md` 为正式发布措辞。
- 1.5.2 包、zip、sidecar、build 元数据已移到 `release/archive/1.5.2/`，仅作历史与回滚。

## 4. 已知限制

1. 未做外部公测；1.5.3 只经过内部自动化、合成文件、真实 C 盘只读扫描与真实 GUI 启动验证。
2. P3.2.1 的移动验证使用合成缓存目录，未在真实 Chrome/VS Code 缓存上移动文件；应用进程检测是瞬时快照，执行前会复检，但应用仍可能在两次检查之间启动。
3. P3.2.2 只做 npm 与 pip；两者缓存都无法回档且执行时可能联网，未在真实 npm/pip 缓存上执行清理（只验证状态与伪造缓存 E2E）。
4. P3.2.3 只做 Delivery Optimization；Windows Update 下载缓存与 Windows.old 仍无入口。构建机 `ConsentPromptBehaviorAdmin=0` 只验证了 fail-closed，没有执行真实 DO 删除，真机验收需恢复默认 UAC 提示后由用户显式触发。
5. DISM 的 3010/1641 重启路径、非零失败退出码、运行中关闭窗口守卫未在真机覆盖；DISM 真实成功与 UAC 取消证据来自 1.0.0 冻结前（`20261129-091207-f2a945fb`、`20261129-091211-aee58543`）。
6. P3.3 预检超时（TIMEOUT）在同一进程内是粘性的；修好权限后需要重启工具。
7. 未签名；没有证书、时间戳或 SmartScreen 信誉；验证机器数量有限。

## 5. 安装与校验

1. 校验 zip 的 SHA256，与 `.zip.sha256` 一致后再解压。
2. 解压到普通目录，不要放在 `C:\Windows`、`Program Files` 或受保护目录。
3. 双击 `启动.bat` 启动 GUI；命令行使用 `CleanTool.bat`。
4. 确认版本：`CleanTool.bat --version` 应为 `cleantool 1.5.3-p3.3`。
5. 运行 `CleanTool.bat selfcheck`，应输出 `selfcheck: OK`。

## 6. 安全边界（不得绕过）

- 唯一不可逆操作是显式永久释放：必须 `status=quarantined`、文件存在、满 72 小时、选中条目并输入“释放”；不会自动删除。
- 删除原语只在 `cleantool/purge.py`；移动原语只在 `cleantool/quarantine.py`；删除前逐条校验 size/mtime/sha256。
- 红区/黄区/未知区没有清理入口；未知永远保护。
- P3.1/P3.2.3 只运行 Microsoft 签名的 `dism.exe`/`powershell.exe` 与固定参数；不提供自定义命令、路径输入或通配符。
- 不要手动删除 `%LOCALAPPDATA%\CleanTool\quarantine`、`quarantine-yellow`、`index`、`cache`、`logs`；不要用 `--retention-days 0` 处理真实文件。
