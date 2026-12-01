# P3.2.1 实现说明：谨慎区应用缓存隔离

状态：**源码已实现并验收（2026-11-29），1.2.0-p3.2.1 发布候选包已构建（未对外分发）**。1.0.0 发布包继续保持 P0–P3.1 冻结，不包含本阶段，已归档到 `release/archive/1.0.0/` 供回滚。

## 1. 范围

P3.2.1 只允许 4 条黄色应用缓存进入独立的黄色清理策略：

| 规则 | 应用 | 关闭检测 |
|---|---|---|
| `YELLOW-CHROME-AI-1` | Google Chrome 端侧 AI | `chrome.exe` |
| `YELLOW-CHROME-AI-2` | Google Chrome 端侧 AI | `chrome.exe` |
| `YELLOW-CHROME-AI-3` | Google Chrome 端侧 AI | `chrome.exe` |
| `YELLOW-VSCODE-CACHEDDATA` | Visual Studio Code | `Code.exe` |

不包含 VS Code logs/Crashpad、包管理器缓存、Windows Update 缓存、Windows.old、旧版本残留和系统日志；这些仍是只读观察或后续单独评审。

P3.2.1 不改变：

- P0 四区；未知仍然 `deletable=false`；红区硬保护；
- P2 的 82 条绿色 allowlist 与绿色四数字；
- P3.1 固定 DISM；
- `cleantool/purge.py` 是唯一永久删除原语的约束。

## 2. 独立策略与 allowlist

新增 `release/p3_yellow_allowlist.json`：

- `schema=cleantool.p3.yellow_allowlist.v1`
- `version=p3-yellow-1`
- `policy_id=p3-yellow-cache`
- `policy_version=1`
- `rules_version=p1.1-catalog-1`
- `rules_hash=sha256:2f00c93a…dab3d1`
- 4 个 entry，每个带 `rule_id`、`action_class=yellow_app_cache`、`rule_fingerprint`、`requires_closed`、`note`
- 顶层 `allowlist_hash=sha256:a1a36833…25b4254`

`cleantool/yellow_cleanup.py` 的 `load_yellow_policy()` 负责校验。缺文件、坏 JSON、schema 不识别、版本漂移、规则指纹变化、条目缺失/重复、要求关闭的可执行文件为空，一律返回 `enabled=false` 的策略；只读地图仍可用，清理入口禁用，不回退到 20 条黄色规则或任意路径。

`YELLOW_RULE_IDS` 固定为上述 4 条；第 5 条黄色规则不能通过 allowlist 进入执行。

## 3. 独立黄色隔离区

- 默认根：`%LOCALAPPDATA%\CleanTool\quarantine-yellow`，可用 `--yellow-root` 或服务构造参数覆盖。
- 与绿色 `%LOCALAPPDATA%\CleanTool\quarantine` 完全分开，互不嵌套。
- manifest v1.2：`cleantool.quarantine.v1.2`，`tier=yellow`、`policy_id=p3-yellow-cache`；每条 entry 额外记录 `action_class` 与 `closed` 应用检测快照。
- `QuarantineService` 继续是唯一移动实现；P3.2.1 没有新增 `MoveFileExW` 调用点，也没有新增删除原语。
- v1.1 绿色服务拒绝 v1.2 批次；v1.2 黄色服务拒绝 v1.1 批次。1.0.0 旧包遇到 v1.2 会因未知 schema 拒绝整批，不列出、不恢复、不释放、不改写。

## 4. 应用关闭检测

`check_apps()` 用 Toolhelp32 只读进程快照，按 `chrome.exe` / `Code.exe` 做不区分大小写匹配：

- 发现进程：`closed=false`，计划/执行返回 `APP_RUNNING`；
- 快照失败或无法确认：`APP_STATE_UNKNOWN`，同样拒绝；
- 没有“仍然继续”按钮或参数；
- 计划阶段检测一次，执行前重新检测；执行中途检测到应用启动，停止后续条目，已成功条目保持 `quarantined`，结果 `partial`，不回滚、不删除。

不结束进程、不调用 `taskkill`、不写注册表。

## 5. 流程与 CLI

扫描只走 4 条 allowlist 的显式根，候选只收权威判定为黄色的普通文件；默认不勾选。计划只收 `record_id`，TTL 600 秒；执行时按索引重新解析、重新判定策略与应用状态，不信任计划里的路径。

CLI：

```bat
python main.py p321-scan
python main.py p321-candidates --scan-id <id>
python main.py p321-plan --scan-id <id> --record-id <n>
python main.py p321-clean --scan-id <id> --record-id <n> [--apply]
python main.py p321-restore --entry <entry_id> [--apply]
python main.py p321-release --entry <entry_id> --confirm 释放 [--apply]
python main.py p321-list [--status quarantined]
python main.py p321-status
```

- 默认 dry-run；`--apply` 才移动/恢复/释放。
- `p321-clean` 在同一进程内生成计划并立即执行，避免内存计划跨进程不衔接；仍只接受 `record_id`，没有路径、通配或目录入口。
- `p321-release` 必须输入固定确认词“释放”，且条目满 72 小时；`moved_at` 空/非法时“保障期未知”，可恢复、不可释放。
- `p321-list` 只读列出黄色隔离条目，不触发对账或修改。

真实 CLI 合成 E2E（2026-11-29，scan_id=`20261129-200257-2e6d806d`）：fake `LOCALAPPDATA`/`APPDATA`/`TEMP`，合成 `%APPDATA%\Code\CachedData\sample.bin` 2048 B，完整执行
`p321-scan → p321-candidates → p321-clean --apply → p321-list → p321-restore --apply`，
扫描 `complete/complete`、1 个候选、隔离 1 条、恢复 1 条且源文件内容与原始 2048 B 一致，全部退出码 0。E2E 发现并修复两个真实 CLI 缺陷：

- `cleantool/cli.py` 的 `_p321_service` 把 argparse 的 `Path` 直接传给 `ScanService(quarantine_yellow_root=...)`，触发 `TypeError: path must be a string`；现统一转 `str`。
- `cleantool/yellow_cleanup.py` 的 `_resolve_scan(scan_id)` 只返回报告，不把显式 scan 设为当前扫描；同进程 `p321-clean` 先 `plan` 再 `apply` 时，`apply` 读 `_current_report` 仍为空，误报 `SCAN_CHANGED`。现解析成功后原子写入 `_current_report/_current_index_path`，并加回归断言：新服务用显式 scan_id 生成计划后，dry-run 执行必须是 `planned`，不能是 `SCAN_CHANGED`。

## 6. GUI

新增第 13 个页签“谨慎区清理（P3.2.1）”，内嵌两页：

1. “候选与隔离”：策略状态、黄色只读扫描、候选表（大小/应用/规则/路径/record_id）、本页全选/清空/翻页、生成计划、确认勾选、执行计划、撤销本次隔离。
2. “黄色隔离区（回档/释放）”：状态/大小/可释放时间/路径/entry_id、刷新、恢复所选、永久释放所选、输入“释放”确认。

边界：

- 没有路径输入、强制继续、强制删除或高级模式；
- 应用运行中或无法确认时按钮不可用，不能绕过；
- 释放按钮仅在选中项 `can_purge` 且确认词正确时启用；
- 所有动作走后台线程 + 200ms 轮询，不阻塞 Tk 主循环；
- 黄色四个数字独立显示，不进入绿色四数字。

## 7. 测试与验证

- `tests/test_p321.py` 覆盖 allowlist 校验、4 条规则边界、应用运行/未知拒绝、v1.2 manifest 往返、绿色/黄色 schema 隔离、计划只收 record_id、索引变化拒绝、移动失败、恢复 hash、72h 释放、dry-run、批量结果、黄色摘要，以及 1.5.2 的两条回归：应用重新生成缓存后仍可释放隔离副本、黄色原路径存在时拒绝恢复且不产生 `.restored-*`。
- `tests/test_gui_layout.py` 覆盖第 13 页签存在、两页标题、候选/entry 树列、恢复/释放初始禁用、只有一个确认输入框且无路径输入。
- `tests/test_p321.py::YellowCleanupRoundTripTests::test_scan_plan_apply_restore_release_roundtrip` 在 fake LOCALAPPDATA/TEMP + 合成缓存目录完成扫描→计划→隔离→恢复→再扫描→计划→隔离→72h（retention_days=0）→显式释放闭环。
- 真实 CLI 合成 E2E：扫描→候选→计划+隔离→列出→恢复完整通过；同时覆盖 `Path` 转 `str` 与显式 scan 挂载两个回归。
- 全量：`python -m unittest discover -s tests` → **293 tests OK (skipped=1)**。
- `python main.py selfcheck`：red=66 yellow=20 green=89 total=175 operations=6，基线不变。
- `python main.py --version`：`cleantool 1.2.0-p3.2.1`。

## 8. 构建与发布状态

- `tools/build_embeddable.py` 已加入 `release/p3_yellow_allowlist.json` 的复制，并把该文件写进 `packaged.json.resources`；否则包内策略会安全地 `enabled=false`，但功能不可用。
- 1.2.0-p3.2.1 候选包已构建：`release/CleanTool-1.2.0-p3.2.1-embed-win64.zip`，15,440,671 B，SHA256 `baf20813d93897f9cd4c30eb7bd878ee2d78720ab38ace01e39e071ca212cc49`；包内策略 `enabled=true`、4 条黄色规则、包外 smoke 11/11、包内 P3.2.1 合成 E2E（扫描→候选→隔离→列出→恢复）与 GUI 13 页签构造均通过。1.0.0 已归档。候选包尚未对外分发，也不代表外部公测。
- 1.0.0 降级测试已做：用 1.0.0 包内 `python.exe main.py quarantine-list --root <v1.2 黄色根>` 读取伪造 v1.2 manifest，返回 `BAD_MANIFEST: manifest schema 不是 cleantool.quarantine.v1 或 cleantool.quarantine.v1.1`，`entries=[]`、`errors` 可见、`deleted_anything=false`，未列出/恢复/释放/改写。
- 1.0.0 包保持冻结，不包含 P3.2.0/P3.2.1；它仅作为本阶段之前的归档回滚目标，已移到 `release/archive/1.0.0/`。

## 9. 已知限制

- 没有应用级 UI 自动化；真实机器只做预览、计划拒绝和应用运行中拒绝验证，首轮不在真实 Chrome/VS Code 缓存上移动。
- 进程快照是瞬时判断，执行前会复检，但应用可在两次检查之间启动；因此采用 partial + 不回滚语义。
- 黄色条目仍可能被应用重新生成。1.5.2 起：原路径重新生成**不阻塞**黄色释放，释放只删除隔离副本、不触碰新缓存；原路径存在时**拒绝**黄色恢复，避免在缓存目录留下 `.restored-*`。绿色条目仍保持“原路径重现即拒绝释放”和改名恢复。UI 与文档必须持续写“隔离不等于释放空间；72 小时后可手动释放，不会自动删除”。
- 换机/重装后黄色隔离区无法回档；隔离文件必须保留在同一台电脑。
- 未签名；无安装器、无服务、无驱动、无计划任务。
