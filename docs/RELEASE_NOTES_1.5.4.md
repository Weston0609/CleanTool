# C 盘清理助手 1.5.4 发布说明（历史，已由 1.5.5 取代）

构建日期：2026-11-30  
发布包：`release/CleanTool-1.5.4-p3.3-embed-win64.zip`  
大小：15,472,698 B  
SHA256：`08e29d97d2a470a70e878103be2601e3cccaffd67d52645d3abc3d32b5437b10`  
构建时间：2026-11-29T18:27:31Z  
签名状态：未签名（没有可用代码签名证书）

## 1. 范围与状态

1.5.4 是 **P0–P3.3 的内部候选包**，不是对外正式发布。五模块代码评审已完成，报告见 [P3_3_CODE_REVIEW.md](P3_3_CODE_REVIEW.md)；评审发现并修复 3 个问题，但真实 DO 删除、真实 npm/pip 缓存清理和第二台机器普通桌面验收仍未完成。

能力范围与 1.5.3 相同：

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

## 2. 相对 1.5.3 的变化（只做五模块评审修正）

1. **npm 子进程环境注入**（[cleantool/p322.py:37](../cleantool/p322.py#L37)）：`_runner_env` 不再继承 `NODE_OPTIONS`/`NODE_PATH`（大小写不敏感过滤），避免调用方环境在 `npm-cli.js` 之前加载任意 JS；`_node_candidates` 改用传入环境的 `PATH` 解析 `node.exe`。
2. **pip 子进程环境注入**（[cleantool/p322_pip.py:40](../cleantool/p322_pip.py#L40)）：`_runner_env` 不再继承 `PYTHONPATH`/`PYTHONHOME`/`PYTHONSTARTUP`，保留 `PIP_CACHE_DIR` 等缓存配置。
3. **DO 系统盘读取环境变量**（[cleantool/p3.py:72](../cleantool/p3.py#L72)）：`system_drive_root()` 改为由 `GetWindowsDirectoryW` 派生盘符，失败回退 `C:\\`；不再信任可被用户改写的 `%SystemDrive%`。DO 的 PowerShell 路径仍由 `%SystemRoot%\System32` 派生。

1.5.3 的三处修复（黄色对账保留 `quarantined`、P2 执行按钮 `p2_apply_btn`、P2 翻页无扫描时降级）继续保留。版本号 `1.5.3-p3.3` → `1.5.4-p3.3`。规则包、82 条 allowlist、隔离/释放语义、DISM/DO 固定参数均未改。

## 3. 验证

- 全量测试：`python -m unittest discover -s tests` -> **361 tests OK (skipped=1)**；新增 3 条回归测试锁定环境过滤与系统盘读取。
- selfcheck：OK；红 66 / 黄 20 / 绿 89 / 总 175 / operations=6；`rules_hash=sha256:2f00c93a…dab3d1`。
- 包外 smoke：12/12 通过（含 `release_no_test_tools`、`p2_policy_enabled`、`p2_policy_rules_hash`、`p2_policy_entries`）；P2 策略 `enabled=true`、82 条、rules_hash 未变。
- 包内验证：`--version` = `cleantool 1.5.4-p3.3`；16 页签 GUI；P3.2.1 合成闭环（扫描→候选→隔离→列出→恢复，2304 B 一致）；npm/pip fake cache 外部命令 exit 0、`external_command=true`、`deleted_anything=false`；DO status/preview 只读，本机 `UAC_PROMPT_DISABLED` 时 `can_run=false`。
- zip 检查：1,391 条目，`testzip=None`；无 `__pycache__`/`.pyc`、无 `tools/`/`reports/`、无测试 bat/`test_helper.py`；`.zip.sha256` 与 `.embed-build.json` 同 hash；`SHA256SUMS.txt` 全量校验通过；包内 `README.txt`/`SUPPORT.md` 为内部候选措辞。
- 1.5.3 包、zip、sidecar、build 元数据已移到 `release/archive/1.5.3/`，仅作历史与回滚。

## 4. 已知限制

1. 未做外部公测；1.5.4 只经过内部自动化、合成文件、真实 C 盘只读扫描与真实 GUI 启动验证。
2. 真实 DO 删除未执行：构建机 `ConsentPromptBehaviorAdmin=0`，只验证 fail-closed；需恢复默认 UAC 提示（5）后由用户显式触发。
3. 未在真实 npm/pip 缓存上执行清理；只验证状态、伪造缓存 E2E 与外部命令返回码。
4. 未在第二台机器的普通桌面环境完成验收；打包与路径解析只在构建机验证。
5. P3.2.1 的移动验证使用合成缓存目录，未在真实 Chrome/VS Code 缓存上移动文件；应用进程检测是瞬时快照。
6. DISM 的 3010/1641 重启路径、非零失败退出码、运行中关闭窗口守卫未在真机覆盖；DISM 真实成功与 UAC 取消证据来自 1.0.0 冻结前（`20261129-091207-f2a945fb`、`20261129-091211-aee58543`）。
7. P3.3 预检超时（TIMEOUT）在同一进程内是粘性的；修好权限后需要重启工具。
8. 未签名；没有证书、时间戳或 SmartScreen 信誉；验证机器数量有限。

## 5. 安装与校验

1. 校验 zip 的 SHA256，与 `.zip.sha256` 一致后再解压。
2. 解压到普通目录，不要放在 `C:\Windows`、`Program Files` 或受保护目录。
3. 双击 `启动.bat` 启动 GUI；命令行使用 `CleanTool.bat`。
4. 确认版本：`CleanTool.bat --version` 应为 `cleantool 1.5.4-p3.3`。
5. 运行 `CleanTool.bat selfcheck`，应输出 `selfcheck: OK`。

## 6. 安全边界（不得绕过）

- 唯一不可逆操作是显式永久释放：必须 `status=quarantined`、文件存在、满 72 小时、选中条目并输入“释放”；不会自动删除。
- 删除原语只在 `cleantool/purge.py`；移动原语只在 `cleantool/quarantine.py`；删除前逐条校验 size/mtime/sha256。
- 红区/黄区/未知区没有清理入口；未知永远保护。
- P3.1/P3.2.3 只运行 Microsoft 签名的 `dism.exe`/`powershell.exe` 与固定参数；不提供自定义命令、路径输入或通配符。
- 不要手动删除 `%LOCALAPPDATA%\CleanTool\quarantine`、`quarantine-yellow`、`index`、`cache`、`logs`；不要用 `--retention-days 0` 处理真实文件。
