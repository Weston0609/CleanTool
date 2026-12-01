# C 盘清理助手 1.0.0 发布说明

发布日期：2026-11-29  
发布包：`release/CleanTool-1.0.0-embed-win64.zip`  
大小：15,382,477 B  
SHA256：`e9fe52d31239a8d1d40f449e7737cba807dfee6ad9652e7db3b26818e71cb6ff`  
构建时间：2026-11-29T07:46:01Z  
签名状态：未签名（没有可用代码签名证书）

## 1. 发布范围

1.0.0 冻结 **P0–P3.1**：

- P0：四区风险识别、路径归一化、只读扫描；
- P1.0–P1.3：逐文件索引、规则 JSON 包、启动缓存、全盘只读占用 Top/目录树；
- P1.4–P1.5：同盘隔离、回档、单条/批量显式释放；
- P2：82 条放心区 allowlist、P2 专用只读扫描、内存计划、隔离/回档/显式释放、3 天回档保障；
- P3.1：固定 `dism.exe /Online /Cleanup-Image /StartComponentCleanup`、每次单独 UAC、UAC 策略预检、结果独立展示。

**不包含**：P3.2 谨慎区扩展、P4 容量水位/卸载安全、P5 签名与灰度、P6 增强；没有外部公测，没有自动释放，没有计划任务。

## 2. 发布包变化

- 发布包不再包含演练/测试工具：`run-drill.bat`、`verify-drills.bat`、`DRILL.md`、`生成演练报告.bat`、`生成测试文件.bat`、`定位演练文件.bat`、`定位并隔离演练文件.bat`、`cleantool/test_helper.py`、`tools/`、`reports/`。
- 源码仓库保留这些工具用于回归测试；发布包由 `tools/build_embeddable.py --release` 构建。
- DISM 时长文案统一为“通常几分钟，最长可到 30 分钟”，不再写死 10–30。
- 修复 `p2-scan --out` 把 dict 传给 `write_json()` 导致的 `AttributeError: 'dict' object has no attribute 'to_dict'`；新增 `write_json_data()`。
- UAC 策略预检沿用 0.10.4：UAC 禁用、管理员提权不提示或策略读取失败时，官方维护禁用（fail-closed）。

## 3. 验证

- 全量测试：`PYTHONIOENCODING=utf-8 python -m unittest discover -s tests` -> **260 tests OK (skipped=1)**。
- selfcheck：OK；红 66 / 黄 20 / 绿 89 / 总 175 / operations=6；`rules_hash=sha256:2f00c93a…dab3d1`。
- 包外 smoke：11/11 通过，包括 `release_no_test_tools`、`p2_policy_enabled`、`p2_policy_rules_hash`、`p2_policy_entries`；P2 策略 `enabled=true`、82 条、rules_hash 未变。
- 自定义 `%TEMP%`：包内 selfcheck OK，绿色规则 90、总数 176（动态 `GREEN-USER-TEMP-ENV` 生效）。
- 合成 P2 闭环：包内完成“扫描 → 隔离 → 回档（内容/SHA256）→ 再隔离 → 显式释放”；释放 23 B，`deleted_anything=true`；未触碰真实缓存。
- UAC fail-closed：本机 `ConsentPromptBehaviorAdmin=0` 时，`p3-dism --apply` 在 1.0.0 上返回 `rejected` / `ENVIRONMENT_UNSUPPORTED` / `UAC_PROMPT_DISABLED`，`deleted_anything=false`，未启动 DISM。
- 1.0.0 真机 DISM：2026-11-29 17:12 成功运行 `run_id=20261129-091207-f2a945fb`（`completed`、exit 0、`reboot_required=false`），随后 UAC 取消 `run_id=20261129-091211-aee58543`（`cancelled`、exit `null`）；DISM 日志只新增成功会话，取消未启动 `dism.exe`。两次 `deleted_anything=false`。
- zip 检查：1,375 条目，`testzip=None`；无 `__pycache__`/`.pyc`、无 `tools/`/`reports/`、无测试 bat/`test_helper.py`；`.zip.sha256` 与 `.embed-build.json` 同 hash。

## 4. 已知限制

1. 未做外部公测；1.0.0 只经过内部自动化、合成文件和少量真机验证。
2. 1.0.0 已完成真实 DISM 成功与 UAC 取消各一次；DISM 的 3010/1641 重启路径、非零失败退出码、运行中关闭窗口守卫未在真机覆盖。
3. 未签名；没有证书、时间戳或 SmartScreen 信誉。
4. 验证机器数量有限；不把内部验证写成公测。

## 5. 安装与校验

1. 校验 zip 的 SHA256，与 `.zip.sha256` 一致后再解压。
2. 解压到普通目录，不要放在 `C:\Windows`、`Program Files` 或受保护目录。
3. 双击 `启动.bat` 启动 GUI；命令行使用 `CleanTool.bat`。
4. 确认版本：`CleanTool.bat --version` 应为 `cleantool 1.0.0`。
5. 运行 `CleanTool.bat selfcheck`，应输出 `selfcheck: OK`。

## 6. 安全边界（不得绕过）

- 唯一不可逆操作是显式永久释放：必须 `status=quarantined`、文件存在、满 72 小时、选中条目并输入“释放”；不会自动删除。
- 删除原语只在 `cleantool/purge.py`；删除前逐条校验 size/mtime/sha256。
- 红区/黄区/未知区没有清理入口；未知永远保护。
- P3.1 只运行 Microsoft 签名的 `dism.exe`，固定参数；不提供 `/ResetBase`、Windows.old、取消或自动重试。
- 不要手动删除 `%LOCALAPPDATA%\CleanTool\quarantine`、`index`、`cache`、`logs`；不要用 `--retention-days 0` 处理真实文件。
