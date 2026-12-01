# 1.6.0-p4 开发增量说明（未对外分发）

状态：**开发构建**。1.5.5 的内部候选身份与五道真机验收结论不变；本版本只把 P4 与
P3.4 的开发增量合并进来，用于继续验收和回归，不作为公开发布。

## 1. 相对 1.5.5 的变化

### P4 容量水位与卸载安全（只读）

- 新增 `cleantool/p4.py`：水位四态 `healthy` / `low` / `critical` / `unknown`，
  阈值 `low = max(5 GiB, 10% 总量)`、`critical = max(2 GiB, 5% 总量)`，盘符由
  `GetWindowsDirectoryW` 派生。
- 快照：`%LOCALAPPDATA%\CleanTool\p4\p4-snapshots.jsonl` 追加写入并 `fsync`；
  损坏行跳过计数。
- 卸载对比：`p4-uninstall-begin --app` 记录基线，`p4-uninstall-end` 输出前后
  可用空间差；重复 begin 返回 `UNINSTALL_ALREADY_OPEN`，无基线 end 返回
  `NO_OPEN_BASELINE`。
- CLI：`p4-watermark`、`p4-snapshot`、`p4-snapshots`、`p4-uninstall-begin`、
  `p4-uninstall-end`，均支持 `--json`。
- GUI：第 17 页签“容量水位（P4）”与状态栏常驻水位。
- 边界：无删除/移动/子进程/提权 API，`deleted_anything` 恒 `false`。

### P3.4 开发缓存与剩余黄规则路线

- 黄色可清理集从 4 条扩到 6 条：新增 `YELLOW-VSCODE-LOGS`、
  `YELLOW-VSCODE-CRASHPAD`；allowlist 版本 `p3-yellow-2`，旧 4 条文件会被
  `YELLOW_POLICY_DISABLED` 拒绝。
- 新增 `cleantool/p324_store.py`：固定 `scoop cache rm *`、`yarn cache clean`、
  `pnpm store prune`；无 shell、无路径输入、默认预览、`--apply --confirm` 才执行、
  不重试、非提权；`deleted_anything` 恒 `false`，结果标 `external_command`。
- CLI：`p324-status`、`p324-clean --manager`、`p324-map`。
- GUI：第 18 页签“开发缓存（P3.4）”，含管理器选择、状态、预览/确认/执行与只读路线。
- 其余 14 条黄规则（Windows Update 下载/日志、CBS/DISM 日志、Windows.old、
  旧应用数据等）只提供只读路线与系统入口说明。

### P4 隔离策略（保留期 / 暂存上限 / 可选 EFS）

- 新增 `cleantool/settings.py`：`%LOCALAPPDATA%\CleanTool\settings.json`
  （schema `cleantool.settings.v1`），字段 `retention_days`、`quota_bytes`、
  `encrypt_quarantine`；缺失或损坏回默认（3 天、5 GB、不加密），越界值回退。
- 保留期不再写死 3 天：CLI `--retention-days` 不写时读设置，GUI“隔离策略”面板可选
  3 / 7 / 14 / 30 天；保留期只决定何时允许释放，没有定时器、不会自动删除。
- 暂存上限：移动前按“现有占用 + 本次大小”校验，超限拒绝并保留原文件（错误码
  `QUARANTINE_QUOTA_EXCEEDED`），错误信息提示先回档/释放或调大上限；`0` 表示不限。
  已 restored/purged 的条目不占额度。
- 可选 EFS 加密（默认关）：隔离成功后用 `EncryptFileW` 设置 EFS 属性，回档前
  `DecryptFileW` 解密；`encryption.json` 记在批次目录，不放进 manifest。
  加密失败不谎报：条目转 `needs_review` + `ENCRYPT_FAILED`，副本仍可恢复。
  卷/账户不支持 EFS 时 GUI 与 CLI 都会显示探测原因。
- CLI：`quarantine-settings [--retention-days N] [--quota-gb G] [--encrypt on|off]`。
- GUI：“隔离与回档”页顶部“隔离策略”面板（保留天数、暂存上限、EFS 复选框、应用）。
- 测试：新增 15 条（设置文件读写/越界/坏 JSON、配额拒绝与动态放宽、加密成功/失败/
  解密失败/无解密器）；加离线规则包 14 条后全量 445 tests OK (skipped=1)。

### P5 离线规则包（本地导入）

- 新模块 `cleantool/rulepack.py`：`schema = cleantool.rulepack.v1`，`entries[]` 只允许
  `title`/`explain`/`why` 三个文字字段（每个最长 4000 字），按 `rule_id` 排序后带
  `payload_sha256` 校验。离线包**不能新增规则、不能改 pattern/tier/auto_select/deletable**——
  下载来的文本不允许扩大删除面。
- 覆盖文件 `%LOCALAPPDATA%\CleanTool\rulepack\overlay.json`（tmp + `os.replace`），
  下次启动由 `RuleService` 合并；`rulepack-clear` 可随时撤销。
- CLI：`rulepack-inspect`（只读校验）、`rulepack-apply`、`rulepack-status`、`rulepack-clear`，
  错误码 `PACK_SCHEMA`/`PACK_EMPTY`/`PACK_BAD_FIELD`/`UNKNOWN_RULE`/`DUPLICATE_RULE`/
  `HASH_MISMATCH`/`PACK_NOT_FOUND`/`PACK_INVALID_JSON`。
- GUI：规则库页签“导入离线解释包…”与“清除离线包”，标签显示包名/条数/重启后生效。
- 测试：`tests/test_rulepack.py` 14 条（校验、hash、未知/重复规则、overlay 往返、只改文字不改匹配、CLI 注册与 status 路径）。

### P6 软件规则扩充

- 规则源是 `cleantool/catalog.py`；`tools/export_rules.py --version p1.2-catalog-1` 重新导出
  `rules/*.json`、manifest 与 hash。手工改 JSON 会被重算覆盖，不作为规则源。
- 新增只读黄色规则 `YELLOW-SPOTIFY-STORAGE`（Spotify 离线与音频缓存，只观察，不提供入口）。
- `_ELECTRON_CACHE_SPECS` 新增 Signal、Element；各生成 Cache / Code Cache / GPUCache /
  Service Worker CacheStorage 4 条绿规则。Teams/Slack/Discord/Edge/WER 已有绿规则，
  不再叠加黄色规则（黄优先会挡住可清理的绿缓存）。
- 新绿规则不在 `release/p2_allowlist.json`（`p2-release-3`，仍 82 条）里，P2 计划标记
  `NOT_IN_ALLOWLIST`：能看到、不会被清理；要放开必须另行修订 allowlist 并重签指纹。
- 计数变为红 66 / 黄 21 / 绿 97 / total 184；`rules_hash=sha256:edcfce6e185443560d9db4236631aab8e6ec1787f545f94e0553cdcd09968a7c`；
  P3 黄色可清理集仍 6 条（`p3-yellow-3`，allowlist hash 随规则包更新）。
- 测试：`test_catalog` / `test_yellowmap` 计数改 21，`test_p324::CoverageTests` 改为按规则包
  动态计数；全量 445 tests OK。

### 其它修正

- GUI 的 npm/pip 服务传入 `state_dir`，GUI 执行也会写 `p322.log` / `p322-pip.log`
  审计日志（此前只有 CLI 传 `--state-dir` 时才有）。

## 2. 验证

- `python -m unittest discover -s tests` → **445 tests OK (skipped=1)**。
- `python main.py --version` → `cleantool 1.6.0-p4`。
- `build/gui_smoke_160.py` → `GUI_SMOKE=OK`：18 页签、P4 水位/快照、P3.4 状态与
  路线页、npm/pip 确认按钮门控。
- 6 条黄色 allowlist 端到端（合成目录）：6 条候选 → 计划 → 隔离 → 列出 → 恢复，
  日志 SHA256 前后一致，全部 `restored`。

## 3. 包

- `release/CleanTool-1.6.0-p4-embed-win64.zip`，15,520,887 B，SHA256
  `a7bb04b0f35d0743566f401ceb86990b67bc7cf26beecf5d634018fd5be0296e`，
  1,401 个条目，built 2026-11-30T19:34:03Z，release 模式构建（无 `tools/`、`reports/`、`__pycache__`），未签名。
- 新增：隔离策略（保留期 3/7/14/30 天、暂存上限默认 5 GB、可选 EFS 加密）与 `quarantine-settings` 命令。
- 包内验证：18 页签 GUI 烟雾 `GUI_SMOKE=OK`；`rulepack-inspect/apply/status/clear` 实测（demo 包 2 条，覆盖路径正确、清除成功）；6 条黄色合成 E2E 全部 `restored`
  且日志 SHA256 一致；`p321-status` entries=6；`p4-watermark` 四态与阈值正常；
  `p324-status --manager pnpm` 解析成功；`p324-map --json` 的 `coverage` 覆盖 20 条黄色规则。

## 3.1 真机验收

- 清单：[docs/ACCEPTANCE_1.6.0.md](ACCEPTANCE_1.6.0.md)
- 只读证据脚本：`build/acceptance_1_6_0.cmd`（复制到包根目录双击）；收集 SHA256SUMS 全量校验、version、selfcheck、p321-status（entries=6）、p324-status、p324-map coverage（total=20）、p4-watermark、report 导出、diagnostics、C 盘空间与 UAC 配置，写入 `acceptance-<计算机名>.txt`。
- 本机已在包内跑通：`files=1396 bad=0`、`coverage_total=20`、`free_bytes=4344369152`、UAC `ConsentPromptBehaviorAdmin=5`。

## 4. 已知限制

1. 未对外分发；pnpm 已用隔离 store 实跑一次 `store prune`（scoop/yarn 本机未安装）；1.5.5 的 DO 真实删除、第二台机器、签名三道门仍未完成。
2. scoop/yarn/pnpm 只有单元测试；本机仅 pnpm 可解析，尚未对真实缓存执行。
3. pnpm store 路径随项目变化，工具不推断，只显示探测结果。
4. P4 只读；卸载前后差值只是观测值，不代表本工具删除量。
5. Windows Update 下载缓存与 Windows.old 仍无官方入口，只给只读路线。
6. 未签名；SmartScreen 可能提示“未知发布者”。
