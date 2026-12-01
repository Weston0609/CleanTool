# P3.4 规格：谨慎区剩余路线与开发缓存入口（1.6.0 目标）

状态：2026-11-30 开始。P3.2.1 已把黄色可清理集从 4 条扩到 6 条（新增 VS Code 日志与
Crashpad 转储），本阶段补齐"其余黄规则怎么处理"与"开发缓存还能清什么"。

## 1. 背景

`rules/yellow.json` 共 20 条黄色规则。P3.2.1 之后可执行入口 6 条：

| 规则 | 入口 |
| --- | --- |
| YELLOW-CHROME-AI-1/2/3 | P3.2.1 独立 allowlist + v1.2 隔离 + 72h 显式释放 |
| YELLOW-VSCODE-CACHEDDATA | 同上 |
| YELLOW-VSCODE-LOGS | 同上（P3.4 新增） |
| YELLOW-VSCODE-CRASHPAD | 同上（P3.4 新增） |

其余 14 条没有本项目验证过的官方清理入口，或删除后风险不可回档。P3.4 给它们
**只读路线页**（路径、大小、建议、官方入口文本），不提供任何隔离/删除按钮。

## 2. 可执行增量：开发包管理器缓存（P3.4）

三类包管理器各有一条官方缓存命令。全部遵守 P3.2.2 的边界：

- 不经过 shell、不接受用户输入拼接参数；固定 argv。
- 默认只预览；`--apply --confirm <TOKEN>` 才执行；不重试。
- 拒绝管理员进程（无需提权）；固定超时 300 秒；stdout/stderr 只保留末尾 4000 字符。
- `deleted_anything` 恒为 false；结果用 `external_command=true` 标注第三方命令。
- 审计日志写入 `%LOCALAPPDATA%\CleanTool\p324\p324.log`（jsonl，GUI 也写）。
- 找不到可执行文件/脚本时返回 `unavailable`，不猜路径、不写注册表。

| manager | 确认 token | 命令 |
| --- | --- | --- |
| scoop | `SCOOP_CACHE_CLEAN` | `powershell.exe -NoLogo -NoProfile -NonInteractive -Command & '<scoop.ps1>' cache rm '*'` |
| yarn | `YARN_CACHE_CLEAN` | `node.exe <yarn.js> cache clean` |
| pnpm | `PNPM_STORE_PRUNE` | `node.exe <pnpm.cjs> store prune` |

解析顺序：

- scoop：`%SCOOP%\apps\scoop\current\bin\scoop.ps1` → `%USERPROFILE%\scoop\apps\scoop\current\bin\scoop.ps1`；
  缓存目录 `%SCOOP%\cache` 或 `%USERPROFILE%\scoop\cache`（只读数）。
- yarn：`%LOCALAPPDATA%\Yarn\bin\yarn.js` → `%APPDATA%\npm\node_modules\yarn\bin\yarn.js` →
  `%ProgramFiles%\nodejs\node_modules\yarn\bin\yarn.js`；缓存目录 `%LOCALAPPDATA%\Yarn\Cache`
  （或 `YARN_CACHE_FOLDER`）。
- pnpm：`<pnpm.cmd 同目录>\node_modules\pnpm\bin\pnpm.cjs` → `%LOCALAPPDATA%\pnpm\pnpm.cjs`；
  缓存目录 `%LOCALAPPDATA%\pnpm\store`（或 `PNPM_HOME` 下的 store，仅推断展示）。

子进程环境剔除 `NODE_OPTIONS`、`NODE_PATH`、`PSModulePath`（避免继承注入）。

## 3. 只读路线页（14 条）

按类别给出：路径、当前大小、为什么不能由本工具执行、官方/推荐做法文本（可复制）。
不进入四数字、不进入 yellow manifest、`deleted_anything=false`。

| 类别 | 规则 | 处理 |
| --- | --- | --- |
| Windows 更新 | WU-DOWNLOAD、DELIVERY-OPT-NET | 设置 → 存储 → 临时文件；DO 由 P3.2.3 覆盖 |
| 系统日志 | WU-LOG、CBS-LOG、DISM-LOG | 只展示大小与 `cleanmgr` 建议；不自动删 |
| Windows.old | WINDOWS-OLD | 设置 → 系统 → 存储 → 清理建议（10 天窗口） |
| 旧应用数据 | OLD-APP-LOCAL、OLD-APP-ROAMING | 只展示；卸载残留需用户自行确认 |
| 其他包管理器 | SCOOP/YARN/PNPM 规则 | 由 P3.4 官方命令页覆盖 |

## 4. CLI 与 GUI

- CLI：`p324-map`（只读路线页 + 三类缓存状态）、`p324-clean --manager {scoop,yarn,pnpm}`
  （默认预览，`--apply --confirm` 执行）。
- GUI：第 18 页签"开发缓存（P3.4）"：三行状态（管理器 / 版本或脚本 / 缓存目录 / 估算大小），
  每行预览命令 + 确认勾选后执行；下方只读路线列表；全部无路径输入框。

## 5. 验收

- 六个黄色规则合成扫描→隔离→恢复闭环（build/p321_e2e_160.sh 已通过）。
- 旧 4 条 allowlist 被拒绝（测试 `test_allowlist_missing_new_rules_is_rejected`）。
- p324：解析失败返回 unavailable；非 apply 只预览；confirm 不匹配拒绝且不启动进程；
  管理员进程拒绝；超时/非零退出如实记录；审计日志 jsonl 可读；源码级断言无 shell=True、
  无 os.remove/unlink/rmtree。
- GUI 第 18 页签只读构造；npm/pip/scoop/yarn/pnpm 执行按钮均需勾选确认。

## 8. 实现状态（2026-11-30）

- 已实现：黄色可清理集 `p3-yellow-2`（6 条，新增 VS Code 日志/Crashpad）；`cleantool/p324_store.py`（三管理器 + 只读路线页）；`cleantool/service.py` 的 `p324_status/p324_clean/p324_route_map`；CLI `p324-status`/`p324-clean`/`p324-map`；GUI 第 18 页签“开发缓存（P3.4）”；`tests/test_p324.py` 21 条；18 页签 GUI 烟雾见 `build/gui_smoke_160.py`。
- 与规格差异：`pnpm` 的 store 路径无法从固定位置可靠推导，状态里只给 `cache_note`，不猜；`scoop` 未安装时统一 `STORE_NOT_AVAILABLE`；`yarn` 只认 `yarn.js`/`yarn.cjs` 显式脚本，不调用 `.cmd`。
- 真实执行：pnpm 已用隔离 store 实跑一次（`npm_config_store_dir=build/p324-real/store`，`p324-clean --manager pnpm --apply --confirm PNPM_STORE_PRUNE`，exit 0、265 ms、`deleted_anything=false`、`p324.log` 已写）；没有碰用户真实 store。scoop/yarn 本机未安装，只能验证 STORE_NOT_AVAILABLE 分支。
- 未完成：签名与第二台机器验收仍属于 1.5.5 门槛，不因 1.6.0 开发增量而关闭。

## 9. 黄色规则覆盖账本（2026-11-30 补齐）

此前 5 条包管理器规则（NPM/PIP/SCOOP/YARN/PNPM）实际由 p322/p324 执行，但没登记在任何
“可执行集/路线”里，属于账本缺口。现在 `cleantool/p324_store.py` 用
`YELLOW_RULE_COVERAGE` 给出 20 条规则的唯一归属，`coverage()` 输出计数，
`coverage_gaps()` 报缺口；`p324-map` 结果附带 `coverage` 字段。

| 归属 | 数量 | 入口 |
|---|---|---|
| p321_quarantine | 6 | Chrome AI×3、VS Code CachedData/日志/Crashpad，可隔离/回档 |
| p322_command | 2 | npm cache clean、pip cache purge |
| p324_command | 3 | scoop cache rm、yarn cache clean、pnpm store prune |
| p3_cmdlet | 1 | Delete-DeliveryOptimizationCache |
| read_only_route | 8 | WU 下载、WU 日志、CBS、DISM、Windows.old、DO P2P、旧应用 Local/Roaming |

测试 `tests/test_p324.py::CoverageTests` 断言：规则包 20 条与账本完全一致（无孤儿、无多余）、
quarantine 集与 `YELLOW_RULE_IDS` 相同、缺一条或写错 id 都会被 `coverage_gaps` 报出。
