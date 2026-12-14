> [!IMPORTANT]
> **CleanTool 1.6.1 安全修复完成公告｜已恢复正式下载**
>
> 各位用户：
>
> 我们在近期主动安全审计中发现的 CleanTool `1.6.0-p4` 全部 11 项已知安全与恢复问题已完成逐项修复，并通过了原 32 项审计回归测试、新增自动化安全回归测试、全量 506 项单元测试以及独立便携包干净环境验证。
>
> **请前往最新版发布页下载使用：[CleanTool 1.6.1 安全修复版（release-1.6.1）](https://github.com/Weston0609/CleanTool/releases/tag/release-1.6.1)**
>
> - 旧版 `1.6.0-p4` 安装包已永久撤下，不再提供下载；如仍在使用旧版，请直接更换为 `1.6.1`。
> - 如果您在旧版暂存箱中还保留有文件，升级到 `1.6.1` **不会**自动删除或覆盖旧数据；旧版暂存文件在界面中会明确标出「旧版记录（无原始校验值）」，需要您人工核对后再决定还原或删除。
> - 任何本地文件清理工具都无法承诺“绝对安全”——清理前请务必确认目标，重要资料建议做好额外备份。
>
> 感谢大家的理解与支持！CleanTool 将继续保持免费开源。

---

# C 盘清理助手（CleanTool）

[English README](README.en.md) | [MIT License](LICENSE) | [代码签名政策 (Code Signing)](CODE_SIGNING.md) | [安全政策 (Security)](SECURITY.md) | [隐私说明 (Privacy)](docs/PRIVACY.md)

> 免费开源、纯本地离线、面向普通用户的 Windows C 盘清理工具：**未知 ≠ 可删；未知 = 保护。**

## 快速上手（3 步用起来）

1. 前往 **[CleanTool 1.6.1 正式发布页](https://github.com/Weston0609/CleanTool/releases/tag/release-1.6.1)** 下载便携压缩包 `CleanTool-1.6.1-embed-win64.zip`（建议同步核对 `.sha256` 校验值），然后**完整解压**到普通文件夹（如 `D:\CleanTool`）。
2. 直接双击文件夹里的 **`CleanTool.exe`** 即可打开软件（免安装 Python、无黑框窗口）。
3. 想要像正式安装的软件一样使用：打开后进入 **「设置与说明 → 常规设置」**，点击 **「创建桌面快捷方式」** 或 **「添加到开始菜单」** 即可。

### 四个核心功能区

- **空间总览**：一键扫描 C 盘剩余空间、大文件排行与文件夹占用（只读，不修改任何文件）。
- **清理文件**：仅展示经安全白名单核验的缓存与临时文件；删除前清晰说明 **这是什么 / 删了会怎样 / 能不能删**；支持 **「放入暂存箱（可找回，1/3/7 天可选）」** 与风险确认后的 **「永久删除」**。
- **恢复区**：类似回收站的统一暂存箱，随时一键还原或确认后永久删除；超期文件自动在顶部提醒一键清理，绝不后台静默删文件。
- **设置与说明**：配置暂存箱保留期限（最长 7 天）、创建快捷方式、查看带大白话说明的高级工具（Windows 官方维护 / 开发缓存），以及 **「版本与更新」** 一键完整性自检与手动检查更新。

---

## 常见问题：Windows 安全提示怎么处理？

本项目是**完全免费开源**的个人/社区工具，默认未购买付费商业代码签名证书。不同电脑下载或打开时，Windows 可能会弹出以下正常的安全提醒：

### 1. 弹出「Windows 安全中心：打开这些文件可能会对你的计算机有害」
- **常见原因 A（从网上下载的压缩包带“来自互联网”标记）**：浏览器、QQ、微信下载的 `.zip` 会被 Windows 自动附加 `Zone.Identifier` 标记，直接用系统自带解压会把标记传给里面的 `CleanTool.exe`。
  - **解决办法**：解压前先 **右键 `.zip` 压缩包 → 点击「属性」→ 勾选底部的「解除锁定」→ 确定**，然后再解压运行；或者在 PowerShell 中执行 `Unblock-File .\CleanTool-*.zip` 后再解压。
- **常见原因 B（从聊天软件/网页链接直接点开本地目录）**：直接点击 `file:///` 路径链接时，Windows 会弹出 Internet 区域确认框。
  - **解决办法**：点 **「确定」**，或通过桌面「此电脑」手动进入解压目录双击 `CleanTool.exe`。

### 2. 首次运行弹出蓝色 SmartScreen 提示「Windows 已保护你的电脑」
- **原因**：未购买付费 EV/OV 商业证书的新版开源 `.exe` 在首次运行时，Windows Defender SmartScreen 都会提示“未知发布者”。
- **解决办法**：
  1. 点击提示框中的 **「更多信息」→「仍要运行」** 即可正常打开；
  2. 打开软件后进入 **「设置与说明 → 版本与更新」**，点击 **「校验安装包完整性与签名」**，即可一键核对程序目录下全部 1,400+ 个文件的 `SHA256SUMS.txt` 哈希值，确认是从官方开源渠道获取的原版、未被二次打包或篡改。

### 3. 给开源维护者：零成本发布、更新与免费签名方案
- **自动打包与持续更新**：仓库已内置 [.github/workflows/release.yml](.github/workflows/release.yml)（MIT 开源许可）。推送正式发布标签（例如 `git tag release-1.6.2 && git push origin release-1.6.2`）或手动触发 `workflow_dispatch` 即可在 GitHub-hosted `windows-latest` 上自动运行全部单元测试与规则自检、编译 `CleanTool.exe` 便携包、生成 `SHA256SUMS.txt`、`.zip.sha256` 和 `latest.json`，并执行干净环境验包。
- **用户手动检查更新**：用户在软件 **「设置与说明 → 版本与更新」** 填入 GitHub Releases 的 `latest.json`（`https://...`）即可手动检查更新并做 SHA-256 校验下载，默认绝不后台联网。
- **免费开源代码签名（零私钥托管）**：项目已按 [SignPath Foundation](https://signpath.org/) 规范准备了 [CODE_SIGNING.md](CODE_SIGNING.md) 与云端 HSM 对接流程，严格限制仅签发自有原生产物 `CleanTool.exe`，绝不保存 `.pfx` 私钥，也不重签任何上游第三方二进制；详尽说明见 [CODE_SIGNING.md](CODE_SIGNING.md) 与 [docs/OPEN_SOURCE_RELEASE.md](docs/OPEN_SOURCE_RELEASE.md)。

---

<details>
<summary>点击展开：完整开发迭代记录（P0–P6 技术架构与验收档案）</summary>

# C 盘清理工具 1.6.0-p4（开发中：P0–P5 增量，含离线规则包，未打包）

一个 Windows C 盘清理工具：P0 做四区风险识别与只读扫描，P1.0 增加逐文件 SQLite 索引、分页读取和单槽扫描协调，P1.1 把规则迁到带 hash 与锚点保护的 JSON 包，P1.2 把 Tkinter 前端改成只消费 ScanService/索引并增加启动 last-good 缓存，P1.3 增加目录聚合、全盘只读占用 Top、目录树和旧索引保留策略，P1.4a 增加同盘隔离区、intent-first manifest、对账和恢复，P1.4b 增加 manifest v1.1、`aborted` 状态和单条显式永久释放，P1.5 增加显式批量隔离/恢复/释放（最多 100 项，逐条预检、逐条结果），P2 增加**公测清理产品化**：82 条发行可清理集、环境门禁、P2 专用扫描、内存计划（10 分钟 TTL、单次 ≤2000、100/批）、GUI 清理页、3 天回档保障与显式永久释放。**永久释放仍只经 `purge.py` 逐条校验；没有计划任务、没有到期自动删除，也没有绕过 allowlist 的路径/通配/目录入口。** P3.1 另外增加一个**完全独立**的官方维护入口：只有一次 UAC、固定 `dism.exe`、固定 `/Online /Cleanup-Image /StartComponentCleanup`、不可回档、不可取消、结果不进入四数字。P3.2.0 增加**谨慎区只读地图**：20 条黄色规则的路线、阻塞原因、coverage 与跨规则去重合计；没有清理/隔离/释放入口，不进入四数字，也不包含在 1.0.0 发布包内。P3.2.1 增加**谨慎区应用缓存隔离**：只允许 Chrome AI 三条与 VS Code CachedData 四条，独立黄色 allowlist、独立 `quarantine-yellow`、manifest v1.2、应用关闭检测、72h 后同一 `purge.py` 显式释放；黄色数字与绿色四数字分开。P3.2.2 增加**npm 与 pip 官方缓存命令**：npm 固定 `node.exe` + `npm-cli.js` + `cache clean --force`；pip 固定 `py.exe -3` 或 `python.exe` + `-m pip … cache purge`。两者都无 shell、无路径输入、默认只预览、执行需显式确认、不重试、不请求管理员权限；`deleted_anything` 仍为 false，结果用 `external_command` 标注，npm/pip 自己的缓存无法回档。P3.2.3 增加**Delivery Optimization 官方缓存清理**：固定 `Delete-DeliveryOptimizationCache -Force`，每次单独 UAC，不使用 `-IncludePinnedFiles`，不可回档、不能取消，结果不进入四数字。P3.3 增加**启动数据目录可写性预检**：启动时检查 `index`、`logs`、`quarantine` 三个目录，不可写则禁用扫描按钮并显示具体路径；单个检查 3 秒超时，超时结果同进程粘性，避免安全软件/过滤驱动把 GUI 卡死。`1.5.5-p3.3` 是内部候选包：1.5.4 的五模块评审修复保留，并修正 npm/pip 页面在未勾选确认时按钮仍可点击的问题。五模块代码评审已完成并修复 3 个环境注入/系统盘读取问题（npm 的 `NODE_OPTIONS`/`NODE_PATH`、pip 的 `PYTHONPATH`/`PYTHONHOME`/`PYTHONSTARTUP`、DO 的 `%SystemDrive%` 观测盘），但尚未在恢复默认 UAC 的机器上执行真实 DO 删除、未对真实 npm/pip 缓存执行清理，也没有第二台机器的普通桌面验收；不对外分发。1.5.4、1.5.3、1.5.2、1.5.1、1.5.0、1.4.0、1.3.0、1.2.0 与 1.0.0 已归档，仅作历史与回滚。

`1.6.0-p4` 开发增量（**未打包、未对外分发**）：**P4 容量水位与卸载安全**——只读水位四态、JSONL 快照、卸载前后对比基线，`p4-*` 五个命令与 GUI 第 17 页签，无删除/移动/子进程/提权；**P3.4 开发缓存与剩余黄规则路线**——黄色可清理集从 4 条扩到 6 条（新增 VS Code 日志与 Crashpad）、scoop/yarn/pnpm 官方缓存命令（`p324-*`，固定 argv、确认后执行、不重试）、其余 14 条无官方入口的黄规则改为只读路线页，GUI 第 18 页签。版本号 `1.6.0-p4` 只是开发标记，不改变 1.5.5 发布候选的验收状态。

> 核心原则：**未知 ≠ 可删；未知 = 保护。** 红灯硬保护优先于一切放行规则。

## 当前阶段

| 阶段 | 状态 | 内容 |
|---|---|---|
| P0 | 已完成 | 四区规则、路径归一化、只读扫描、审计报告、Tkinter 低保真界面 |
| P1.0 | 已完成 | scan v2、逐文件状态/原因、SQLite 索引、files 分页、单槽协调、规则热更新拒绝 |
| P1.1 | 已完成 | 规则 JSON 包、schema、hash、last-known-good、红/黄/绿锚点保护 |
| P1.2 | 已完成 | headless ScanService、Tkinter 只消费 service/索引、启动缓存、错误可见 |
| P1.3 | 已完成 | DirRecord 目录聚合、全盘只读占用 Top、目录树懒加载、旧索引保留、全盘页签 |
| P1.4a | 已完成 | 同盘隔离区、intent-first manifest、启动/手动对账、恢复 |
| P1.4b | 已完成 | manifest v1.1（规则/工具版本）、`aborted` 确认、单条显式 purge、保留期派生；无自动释放 |
| P1.5 | 已完成 | 显式批量隔离/恢复/释放（≤100，逐条结果）、`batch.result.v1`、隔离仪表盘 |
| P2 | 已完成 | 82 条发行 allowlist、环境门禁、P2 专用扫描、内存计划/分批应用、GUI 清理与回档、3 天保障期、显式永久释放 |
| P2.4 | 已归档 | 方案 B 便携包、滚动日志/脱敏诊断、支持文档；0.9.7 测试包 gate 1/3，随 P2.5 取消归档，不再作为发布候选 |
| P2.5 | 已取消 | 20 人/21 天公测计划取消；不招募、不分发，材料只作历史。见 [P2_5_CANCELLED.md](docs/P2_5_CANCELLED.md) |
| P3.1 | 已冻结进 1.0.0 | 官方维护：固定 DISM StartComponentCleanup、单独 UAC、独立结果页、UAC 策略预检、`unknown` 对账；1.0.0 已完成真实 DISM 成功与 UAC 取消各一次，历史证据保留自 0.10.0/0.10.1；发布包已移除测试工具 |
| P3.2.0 | 已包含在 1.3.0 候选 | 谨慎区只读地图：20 条黄规则路线、阻塞原因、coverage、跨规则去重合计、独立 GUI 页签；无执行/删除入口；不进入 1.0.0 包 |
| P3.2.1 | 1.5.5 候选；1.6.0 扩到 6 条 | 黄色应用缓存独立 allowlist：Chrome AI 三条 + VS Code CachedData，1.6.0 增加 VS Code 日志 / Crashpad 共 6 条；应用关闭检测、v1.2 隔离与 72h 显式释放；不进入 1.0.0 包 |
| P3.2.2 | 已包含在 1.5.5 内部候选包 | 调用 npm 官方 `cache clean --force` 与 pip 官方 `cache purge`：固定可执行文件解析、无 shell、无路径输入、默认预览、确认后执行、超时、不重试、非提权；P3.2.3 起共 16 页签 |
| P3.2.3 | 已包含在 1.5.5 内部候选包 | Delivery Optimization 官方 cmdlet：固定 `Delete-DeliveryOptimizationCache -Force`、每次 UAC、无 pinned、不可回档/取消、结果不入四数字；16 页签 |
| P3.3 | 已包含在 1.5.5 内部候选包 | 启动数据目录预检：`index`/`logs`/`quarantine` 可写性、3 秒超时、TIMEOUT 粘性、四个扫描入口 `DATA_DIR_UNWRITABLE` gate、GUI 横幅与按钮禁用/恢复；不 gate 隔离/释放，不自动修 ACL、不提权 |
| P3.4 | 开发中（1.6.0 目标） | 开发缓存与剩余黄规则路线：scoop/yarn/pnpm 官方缓存命令（`p324-*`，固定 argv、无 shell、无路径输入、确认后执行、不重试、非提权）、14 条无官方入口黄规则的只读路线页、GUI 第 18 页签；黄色可清理集 4→6 条 |
| P4 | 开发中（1.6.0 目标） | 容量水位与卸载安全：只读水位（healthy/low/critical/unknown）、快照 JSONL、卸载前后对比基线；无删除/移动/子进程/提权，`deleted_anything` 恒 false；`p4-*` 五个命令与 GUI 第 17 页签 |

实现说明：[P0](docs/P0_IMPLEMENTATION.md)、[P1.0](docs/P1_IMPLEMENTATION.md)、[P1.1](docs/P1_1_IMPLEMENTATION.md)、[P1.2](docs/P1_2_IMPLEMENTATION.md)、[P1.3](docs/P1_3_IMPLEMENTATION.md)、[P1.4a/P1.4b](docs/P1_4_IMPLEMENTATION.md)、[P1.5](docs/P1_5_IMPLEMENTATION.md)、[P2](docs/P2_IMPLEMENTATION.md)；P2 规格见 [P2_SPEC.md](docs/P2_SPEC.md)，P2.5 已取消（材料只作历史，见 [P2_5_CANCELLED.md](docs/P2_5_CANCELLED.md)），P3 实现见 [P3_IMPLEMENTATION.md](docs/P3_IMPLEMENTATION.md)，P3 边界/决策见 [P3_PRIVILEGE_POLICY_NOTES.md](docs/P3_PRIVILEGE_POLICY_NOTES.md)，P3.2.0 实现见 [P3_2_IMPLEMENTATION.md](docs/P3_2_IMPLEMENTATION.md)、规格见 [P3_2_SPEC.md](docs/P3_2_SPEC.md)、P3.2.1 实现见 [P3_2_1_IMPLEMENTATION.md](docs/P3_2_1_IMPLEMENTATION.md)、规格见 [P3_2_1_SPEC.md](docs/P3_2_1_SPEC.md)，P3.2.2 实现见 [P3_2_2_IMPLEMENTATION.md](docs/P3_2_2_IMPLEMENTATION.md)，P3.2.3 规格见 [P3_2_3_SPEC.md](docs/P3_2_3_SPEC.md)、实现见 [P3_2_3_IMPLEMENTATION.md](docs/P3_2_3_IMPLEMENTATION.md)，P3.3 规格见 [P3_3_PREFLIGHT_SPEC.md](docs/P3_3_PREFLIGHT_SPEC.md)、实现见 [P3_3_IMPLEMENTATION.md](docs/P3_3_IMPLEMENTATION.md)，P3.4 规格见 [P3_4_SPEC.md](docs/P3_4_SPEC.md)，P4 规格见 [P4_SPEC.md](docs/P4_SPEC.md)，1.6.0 开发增量见 [RELEASE_NOTES_1.6.0.md](docs/RELEASE_NOTES_1.6.0.md)，设计约束见 [P1_ARCHITECTURE.md](docs/P1_ARCHITECTURE.md)。

## 审计日志轮转

`p322.log`、`p322-pip.log`、`p324.log`、`p3.log` 由 `cleantool/auditlog.py` 写入，超过 512 KiB 自动轮转为 `<name>.1`（只保留一份备份），长期使用不会让 `%LOCALAPPDATA%\CleanTool` 无限增长。轮转失败只返回 False，不改变命令结果。P4 快照与 P3 历史属于状态数据，不做轮转。

## 回归自动化

一条命令跑完源码侧回归（单元测试 + 18 页签 GUI 烟雾 + P3.2.1 六条黄色闭环 + npm/pip 伪造缓存 E2E）：

```
bash build/run_regression.sh          # 全量，约 40 秒
bash build/run_regression.sh --quick  # 只跑单元测试
```

任一步失败都会打印 `REGRESSION=FAIL` 并返回非零；全部通过打印 `REGRESSION=PASS`。P3.2.1 六条黄色闭环要求 Chrome 与 VS Code 都已关闭；若应用在运行，计划按设计返回 `APP_RUNNING`，该步标记 `SKIP` 而不是假装通过（关闭应用后重跑即为 PASS）。包内真机证据另用根目录 `acceptance_1_6_0.cmd`。

## 1.6.0-p4 开发包

隐私说明见 [docs/PRIVACY.md](docs/PRIVACY.md)（本地不联网、无遥测、可一键删数据）。真机验收步骤见 [docs/ACCEPTANCE_1.6.0.md](docs/ACCEPTANCE_1.6.0.md)，一键只读证据收集用 `build/acceptance_1_6_0.cmd`（复制到包根目录双击，产出 `acceptance-<计算机名>.txt` + 完整报告 + 脱敏诊断 JSON）。（未对外分发）

- 包：`release/CleanTool-1.6.0-p4-embed-win64.zip`，15,520,887 B，SHA256 `a7bb04b0f35d0743566f401ceb86990b67bc7cf26beecf5d634018fd5be0296e`，构建 2026-11-30T19:34:03+00:00，1,401 个条目；release 模式构建，无 `__pycache__`/`.pyc`、无 `tools/`、无 `reports/`；未签名。
- 内容：P0–P5 增量 + P3.4 + P6 规则扩充。18 页签（新增“容量水位（P4）”与“开发缓存（P3.4）”）；黄色可清理集 6 条（`p3-yellow-3`）；规则包 `p1.2-catalog-1`（红 66 / 黄 21 / 绿 97）；`p4-*` 六个命令（含 `p4-mode`）；`p324-status/p324-clean/p324-map`；`rulepack-inspect/apply/status/clear`；GUI 的 npm/pip 执行现在也写 `p322.log`/`p322-pip.log`；隔离策略（保留期 3/7/14/30 天、暂存上限、可选 EFS 加密）；包内 `PRIVACY.md`。
- 验证：源码全量 **445 tests OK (skipped=1)**；`build/gui_smoke_160.py`（用包内 python.exe 运行）`GUI_SMOKE=OK`，18 页签、P4 水位/快照、P3.4 状态与 19 行只读路线、npm/pip 确认按钮 `disabled→normal→disabled`；包内 6 条黄色合成 E2E（需 Chrome/VS Code 都已关闭，否则计划按设计 `APP_RUNNING` 拒绝）：6 条候选 → 计划 → 隔离 → 列出 6 条 quarantined → 恢复，日志 SHA256 前后一致，全部 `restored`；本次打包时 Chrome 在运行，包内另以 `build/p321_e2e_pkg_vscode.sh` 验证 VS Code 3 条（3 隔离 → 3 恢复，`LOG_SHA_MATCH=true`）；包内 `p321-status` 为 `entries=6`、`p4-watermark` 输出四态与阈值、``p324-status --manager pnpm` 解析到 `pnpm.mjs`、`p324-clean --manager pnpm` 预览 `planned`、`p324-map --json` 的 `coverage` 为 21 条（6+2+3+1+9）。
- 真实验证：pnpm 已用隔离 store 实跑 `store prune`（exit 0、265 ms、未触碰用户真实 store，审计写 `p324.log`）；scoop/yarn 本机未安装，只覆盖了 `STORE_NOT_AVAILABLE` 分支；1.5.5 的 DO 真实删除、真实 npm/pip（已在 machine-1 各执行一次）之外的第二台机器、签名三道门仍未关闭。本包是开发构建，不能替代 1.5.5 的验收结论。
- 说明见 [docs/RELEASE_NOTES_1.6.0.md](docs/RELEASE_NOTES_1.6.0.md)、[docs/P3_4_SPEC.md](docs/P3_4_SPEC.md)、[docs/P4_SPEC.md](docs/P4_SPEC.md)。

## 1.5.5-p3.3 内部候选包（确认交互修正，真机验收待补）

- 包：[release/CleanTool-1.5.5-p3.3-embed-win64.zip](release/CleanTool-1.5.5-p3.3-embed-win64.zip)，15,473,013 B，SHA256 `d4940781432d3c61b89f27f7012aac9790166bea3b3f161425624a51fae435c5`，构建时间 2026-11-30T06:34:49Z；1,391 个条目，`testzip=None`，无 `__pycache__`/`.pyc`、无 `tools/`/`reports/`、无演练/测试工具。评审结论见 [docs/P3_3_CODE_REVIEW.md](docs/P3_3_CODE_REVIEW.md)。
- 相对 1.5.3 的评审修正（其余 P0–P3.3 逻辑未改）：① npm 子进程不再继承 `NODE_OPTIONS`/`NODE_PATH`，`node.exe` 解析改用传入环境的 PATH；② pip 子进程不再继承 `PYTHONPATH`/`PYTHONHOME`/`PYTHONSTARTUP`；③ DO 可用空间观测盘由 `GetWindowsDirectoryW` 派生，不再信任可被用户改写的 `%SystemDrive%`；④ npm/pip 页面在未勾选确认框时执行按钮保持禁用，勾选后才启用。1.5.3 的另三处修复（黄色对账、P2 按钮、P2 翻页）仍在。
- 内容：P0–P3.3；82 条绿色 allowlist；同盘隔离/回档/显式释放；固定 DISM 官方维护；P3.2.0 谨慎区只读地图；P3.2.1 四条黄色应用缓存独立 allowlist/隔离/72h 显式释放；P3.2.2 npm 与 pip 官方缓存命令；P3.2.3 Delivery Optimization 官方缓存清理；P3.3 启动数据目录预检。GUI 16 页签。
- 发布包不包含演练/测试工具：无 `run-drill.bat`、`verify-drills.bat`、`DRILL.md`、`生成演练报告.bat`、`生成测试文件.bat`、`定位演练文件.bat`、`定位并隔离演练文件.bat`、`cleantool/test_helper.py`、`tools/`、`reports/`。源码仓库保留这些工具用于回归。
- 验证：**361 tests OK（skipped=1）**，新增 3 条回归测试锁定环境注入与系统盘读取，并补 npm/pip 未勾选时按钮禁用的布局断言；selfcheck 红 66 / 黄 20 / 绿 89 / 总 175 / operations=6，`rules_hash=sha256:2f00c93a…dab3d1`；包外 smoke 12/12；包内 16 页签 GUI、P3.2.1 合成闭环（扫描→候选→隔离→列出→恢复，2304 B 一致）、npm/pip fake cache 外部命令、DO 只读 status/preview 通过；2026-11-30 又以最终 1.5.5 包重跑三项包内验收：P3.2.1 两条候选隔离 3328 B 后全部恢复且 Chrome `model.bin` SHA256 一致、npm `exit_code=0`（2765 ms）、pip `exit_code=0`（391 ms，`Files removed: 1`），DO 仍 `UAC_PROMPT_DISABLED` fail-closed，GUI 按钮确认门控实测 `disabled→normal→disabled`；`SHA256SUMS.txt` 全量校验通过，包内 README/SUPPORT 与源码文档字节一致。
- 真机验收（本机，2026-11-30，UAC 已恢复默认提示）：P3.1 DISM 真实成功 `20261130-145735-e7a10048`（completed、exit 0、无需重启、`deleted_anything=false`、约 2 秒——组件此前已清，属"无可清理组件"的成功返回）与 UAC 取消 `20261130-145747-8b075015`（cancelled、DISM 未启动）；npm 真实缓存 `npm cache clean --force` 成功（exit 0、702 ms，`_cacache` 已移除，`_npx` 27 MB 为 npm 自身不清的独立缓存）；pip 真实缓存 `pip cache purge` 成功（exit 0、530 ms，`Files removed: 1127`，之后 HTTP 缓存 0 B）；三页均显示"当前不是管理员进程"。证据见 `reports/p3-acceptance/machine-1-1.5.5.md`。
- 真机验收（本机，2026-11-30）：真实 C 盘 P2 只读扫描 `20261130-021309-8811a56a`——`complete`、23.2 秒、18,073 个候选、3,715,616,733 B、denied 0 / errors 0 / reparse 1、`deleted_anything=false`；候选分页与计划/演练预览正常。真实 GUI 启动：16 页签、启动预检横幅正常、可干净退出。合成文件闭环（GREEN：隔离→恢复 sha 一致→强制释放→`ORIGINAL_REAPPEARED` 守卫；YELLOW：扫描→候选→计划→隔离→原路径重新生成后释放隔离副本→恢复被 `RESTORE_TARGET_EXISTS` 拒绝且无 `.restored-*`）全部通过。
- 已知限制：未做外部公测；P3.2.1 的移动验证使用合成缓存目录，未在真实 Chrome/VS Code 缓存上移动文件；P3.2.2 只做 npm 与 pip，两者缓存都无法回档且可能联网（真实缓存的清理已在 machine-1 上分别执行一次并核对：npm 清空了 `_cacache`，pip 清掉 1127 个文件）；P3.2.3 只做 Delivery Optimization，Windows Update 下载缓存与 Windows.old 仍无入口，`ConsentPromptBehaviorAdmin=0` 时只验证了 fail-closed；本机 UAC 恢复后 P3.1 DISM 已真实成功，但 DO 仍未执行真实删除；应用进程检测是瞬时快照；DISM 3010/1641、非零退出码、运行中关窗守卫未真机覆盖；未签名；验证机器数量有限。DISM 真实成功与 UAC 取消证据来自 1.0.0 冻结前（`20261129-091207-f2a945fb`、`20261129-091211-aee58543`）。
- 1.5.5 发布说明见 [docs/RELEASE_NOTES_1.5.5.md](docs/RELEASE_NOTES_1.5.5.md)。包内说明为 `README.txt` / `SUPPORT.md`（内部候选措辞，明确未完成真实 DO/npm/pip 与第二台机器验收）；实现说明见 [docs/P3_2_2_IMPLEMENTATION.md](docs/P3_2_2_IMPLEMENTATION.md)、[docs/P3_2_3_IMPLEMENTATION.md](docs/P3_2_3_IMPLEMENTATION.md) 与 [docs/P3_3_IMPLEMENTATION.md](docs/P3_3_IMPLEMENTATION.md)。发布前剩余五道真机门槛（普通桌面 GUI、DO 成功与 UAC 取消、真实 npm/pip、第二台机器、签名）的操作步骤与证据表见 [docs/ACCEPTANCE_1.5.5.md](docs/ACCEPTANCE_1.5.5.md)。
- 1.5.4、1.5.3、1.5.2、1.5.1、1.5.0、1.4.0、1.3.0、1.2.0 与 1.0.0 已移到 `release/archive/`，仅作历史与回滚；1.5.4 的 npm/pip 按钮未勾选仍可点击，容易误解为清理不可用；1.5.3 的“已完成评审/正式发布”声明作废（npm/pip 环境注入与 DO 系统盘读取未修）；1.0.0 包不识别 v1.2 黄色 manifest，遇到时会 fail-closed 拒绝整批；1.2.0 不认识 npm/pip 页面与 `p322-*` 命令；1.3.0 不认识 pip 页面与 `p322-pip-*` 命令；1.4.0 不认识 DO 页面与 `p323-*` 命令；1.5.0 没有启动数据目录预检；1.5.1 的黄色释放/恢复仍是旧的绿色语义；1.5.2 有黄色对账误判与 P2 按钮/翻页缺陷。

## P4 容量水位与卸载安全（开发中，1.6.0 目标）

P4 是只读的容量面板，不是清理入口。它只回答两个问题：现在还剩多少、卸载某个软件前后可用空间变了多少。

- 水位：`healthy` / `low` / `critical` / `unknown` 四态；阈值 `low = max(5 GiB, 10% 总量)`、`critical = max(2 GiB, 5% 总量)`，总量取 Windows 目录所在盘（`GetWindowsDirectoryW` 派生），不信任可被改写的 `%SystemDrive%`。读数失败显示 `unknown`，不伪造 0。
- 快照：`%LOCALAPPDATA%\CleanTool\p4\p4-snapshots.jsonl` 追加写入（flush + fsync），损坏行跳过并计数；`p4-snapshots --limit` 只看最近 N 条。
- 卸载三选一（跟踪模式）：`p4-mode --set baseline|compare|report`，也可在 P4 页签单选框切换并持久化到设置文件。`baseline` 只记基线不对比；`compare`（默认）记基线并在卸载后对比可用空间；`report` 对比后自动写一份完整报告（`p4-uninstall-end --report-out` 可指定路径）。
- 卸载对比：`p4-uninstall-begin --app <名称>` 记录基线 → 你自己在系统设置里卸载 → `p4-uninstall-end` 生成前后可用空间差、水位变化与间隔。基线未闭合时再次 begin 会被 `UNINSTALL_ALREADY_OPEN` 拒绝；没有基线时 end 返回 `NO_OPEN_BASELINE`。差值只是观测值，不是本工具删除量。
- 命令：`p4-watermark`、`p4-snapshot --label`、`p4-snapshots --limit`、`p4-uninstall-begin --app`、`p4-uninstall-end [--report-out]`、`p4-mode [--set]`，均支持 `--json` 与测试用 `--state-dir`。
- GUI：第 17 页签“容量水位（P4）”，状态栏常驻水位与颜色；页签内只有“刷新水位 / 记录快照 / 记录卸载前基线 / 卸载后对比”，没有删除、移动、提权或外部命令。
- 边界：模块内无 `os.remove`/`unlink`/`rmdir`/`rename`/`replace`、无 `shutil.rmtree`/`move`、无 `subprocess`、无 Win32 删除 API；`deleted_anything` 恒 `false`，P4 数字不进入四个隔离数字。
- 测试：`tests/test_p4.py` 19 条，覆盖阈值边界、读数失败、快照往返、损坏行计数、`STATE_UNWRITABLE`、基线开合与重复拒绝、源码级无删除/子进程、GUI 页签渲染。

## P5 离线规则包与隐私说明（1.6.0 目标）

离线规则包是“解释文本更新”，不是规则源。它只能改既有规则的 `title`/`explain`/`why`，不能新增规则、不能改 `pattern`/`tier`/`auto_select`/`deletable`——下载来的文本文件不允许扩大删除面；新规则、新层级只能随签名发布包走。

- 包格式：`schema = "cleantool.rulepack.v1"`，字段 `name`/`version`/`entries[]`/`payload_sha256`；每条 `{"rule_id": "...", "title"?: "...", "explain"?: "...", "why"?: "..."}`，单字段最长 4000 字，按 `rule_id` 排序后计算 `payload_sha256`。
- 校验：`rulepack-inspect` 只读校验（schema、非空、字段类型、未知规则、重复规则、hash）；`rulepack-apply` 通过后写入 `%LOCALAPPDATA%\CleanTool\rulepack\overlay.json`（tmp + `os.replace`），下次启动生效；`rulepack-clear` 删除覆盖。
- 错误码：`PACK_SCHEMA`、`PACK_EMPTY`、`PACK_BAD_FIELD`、`UNKNOWN_RULE`、`DUPLICATE_RULE`、`HASH_MISMATCH`、`PACK_NOT_FOUND`、`PACK_INVALID_JSON`。
- GUI：规则库页签“导入离线解释包…”与“清除离线包”，标签显示当前包名、条数与“重启后生效”。
- 隐私说明：`docs/PRIVACY.md`（包内根目录 `PRIVACY.md`），说明本机写什么、不写什么、外部命令与网络边界、删除数据方式、EFS 丢密钥风险。
- 测试：`tests/test_rulepack.py` 14 条；离线包不触碰文件系统删除原语，`deleted_anything` 恒 `false`。

## P6 软件规则扩充（1.6.0 目标）

规则源是 `cleantool/catalog.py`（不是 `rules/*.json`），`tools/export_rules.py` 重新导出 JSON 包、manifest 与 `rules_hash`；手工改 JSON 会在 `selfcheck` 前被整体重算覆盖。

本次扩充（`p1.2-catalog-1`）：

- 新增 1 条只读黄色规则 `YELLOW-SPOTIFY-STORAGE`（`%LOCALAPPDATA%\Spotify\Storage`，Spotify 离线歌曲分片与音频缓存，关闭 Spotify 后也**不**提供隔离入口，只观察）。
- 新增 2 个 Electron 应用缓存规格 `_ELECTRON_CACHE_SPECS`：`Signal`（`%APPDATA%\Signal`）与 `Element`（`%APPDATA%\Element`），各生成 Cache / Code Cache / GPUCache / Service Worker CacheStorage 4 条绿规则。
- 为什么只加这些：Teams/Slack/Discord/Edge/WER 早有绿规则（见 `_ELECTRON_CACHE_SPECS`、`_BROWSER_CACHE_SPECS`、WER 段），再叠黄色规则会因“黄优先”把可清理的绿缓存挡住；本项目宁可少一条规则，也不制造互相遮挡的规则。
- 安全边界：新绿规则**不在** `release/p2_allowlist.json` 的 82 条里，P2 计划会记 `NOT_IN_ALLOWLIST`，扫描能看到、清理不会碰；要允许清理必须显式修订 allowlist（重新签 `rule_fingerprint`）。
- 计数：红 66 / 黄 21 / 绿 97 / total 184 / operations 6；`rules_hash=sha256:edcfce6e185443560d9db4236631aab8e6ec1787f545f94e0553cdcd09968a7c`；P3 黄色可清理集仍为 6 条（`p3-yellow-3`，hash 随规则包更新）。
- 覆盖账本：`YELLOW_RULE_COVERAGE` 21 条无孤儿（`p321_quarantine 6 + p322_command 2 + p324_command 3 + p3_cmdlet 1 + read_only_route 9`）。
- 测试：`tests/test_catalog.py` 计数与自分类；`tests/test_yellowmap.py` 21 条都有路线；`tests/test_p324.py::CoverageTests` 改为按规则包动态计数（不再硬编码 20）。

## P3.4 开发缓存与剩余黄规则路线（开发中，1.6.0 目标）

P3.4 把黄色区从“只观察”推进到“可解释、可执行、可拒绝”，但只对已经有官方命令的东西开口。

- 可清理集扩到 6 条：`YELLOW-CHROME-AI-1/2/3`、`YELLOW-VSCODE-CACHEDDATA`、`YELLOW-VSCODE-LOGS`、`YELLOW-VSCODE-CRASHPAD`；独立 `release/p3_yellow_allowlist.json`（`p3-yellow-2`），旧 4 条 allowlist 会被拒绝（`YELLOW_POLICY_DISABLED`），缺一条或多一条都会被拒绝。
- scoop / yarn / pnpm 走各自官方命令：`scoop cache rm *`（固定 `powershell.exe -NoProfile -NonInteractive -Command "& '<scoop.ps1>' cache rm '*'"`）、`yarn cache clean`、`pnpm store prune`；argv 固定、无 shell、无路径输入、默认只预览、`--apply --confirm <TOKEN>` 才执行、不重试、非提权；`deleted_anything` 仍为 `false`，结果标 `external_command`。
- 三者的 token 分别是 `SCOOP_CACHE_CLEAN` / `YARN_CACHE_CLEAN` / `PNPM_STORE_PRUNE`；node 脚本路径只在已知位置探测，探测不到就返回 `STORE_NOT_AVAILABLE`，不猜。
- 其余 14 条黄规则（Windows Update 下载/日志、CBS/DISM 日志、Windows.old、DO 网络流量、旧应用 Local/Roaming 数据）没有经本项目验证的官方入口：只给“为什么不可删 + 系统自带入口”的只读路线，最多统计大小，不提供删除。`%LOCALAPPDATA%` / `%APPDATA%` 这类范围过大的根只显示存在性，不遍历统计。
- 命令：`p324-status [--manager]`、`p324-clean --manager <scoop|yarn|pnpm>`（默认预览）、`p324-map`，均支持 `--json` 与测试用 `--state-dir`。
- GUI：第 18 页签“开发缓存（P3.4）”，选管理器 → 刷新状态 → 预览 → 勾选确认 → 执行；路线页只读展示。
- 测试：`tests/test_p324.py` 21 条，覆盖解析失败不猜、固定 argv、scoop 的 PowerShell 引号形式、提权拒绝、预览不执行、未确认不启动、审计日志、非零退出、超时只一次、启动失败、路线展开/只读/不统计过宽根、源码无删除原语。

## P3.2.0/P3.2.1/P3.2.2/P3.2.3/P3.3（已包含在 1.5.5 内部候选包）

内部候选版本 `1.5.5-p3.3` 在 1.5.4 基础上只修交互：npm/pip 未勾选确认时按钮保持禁用；1.5.4 在 1.5.3 基础上做五模块评审修正，包括 npm/pip 子进程环境过滤与 DO 系统盘派生；1.5.3 在 1.5.2 基础上只修黄色对账误判与 P2 按钮/翻页三处缺陷；1.5.2 在 1.5.1 基础上只修黄色释放/恢复语义；1.5.1 在 1.5.0 基础上只增加启动数据目录预检。绿色 82 条 allowlist、P2 隔离/purge、DISM/DO 官方维护、P3.2.0 只读地图、npm/pip 命令入口均未改。1.5.3、1.5.2、1.5.1、1.5.0、1.4.0、1.3.0、1.2.0 与 1.0.0 已归档，仍可用于回滚。

- 只读扫描 20 条黄色规则，按显式路线表分为 `app_cache`（Chrome AI 三条 + VS Code CachedData）、`official_system`、`package_manager`、`observe`；未登记的新黄色规则默认 `observe` + “未分类”。
- 每个被访问路径用完整规则集重新判定；只有权威判定为黄色且归属当前规则才计入该行；合计按规范化路径跨规则去重，单行大小不能相加当总量。
- 缺失根显示 `missing`，不伪造 0；权限拒绝/reparse/错误/超时/取消/文件上限保留已测得下限并标 `partial`。
- GUI 第 12 个页签“谨慎区（只读）”只有一个扫描按钮；没有清理、隔离、释放或删除入口；不写 P2 缓存、不更新四数字。
- CLI：`p32-scan` 默认只输出，`--out` 才写脱敏报告，`--include-paths` 才保留完整路径；`p32-list --in <report>` 读取报告，不自动读“上次结果”。
- 本轮真实只读扫描（machine-1）：20 条规则、878,603,292 B、1,506 文件、2,091 目录、`reparse_skipped=1`、`denied=0`、`errors=0`、`deleted_anything=false`；`coverage=partial`。
- 已知限制：P3.2.0 只覆盖黄色规则根，不是全盘黄色占用；不检测应用是否运行；页面本身无任何执行入口。P3.2.1 是独立页签与独立策略，不改变这张只读地图。
- 复核修正：页面不再写死“20 条”，改为“当前规则包中黄色规则”；状态非 complete/coverage=partial 时摘要显示状态说明与生成时间；读不了的根按 denied 计 partial，不报“不存在”也不填 0；p32-list 不再暗示会自动读取上次结果。
- P3.2.1 已实现：[docs/P3_2_1_SPEC.md](docs/P3_2_1_SPEC.md)、[docs/P3_2_1_IMPLEMENTATION.md](docs/P3_2_1_IMPLEMENTATION.md)。只做 Chrome AI 三条 + VS Code CachedData；独立 `release/p3_yellow_allowlist.json` 与 `%LOCALAPPDATA%\CleanTool\quarantine-yellow`；manifest v1.2；Toolhelp32 关闭检测，运行中/无法确认一律拒绝；72h 后同一 `purge.py` 显式释放；黄色数字与绿色四数字分开；GUI 第 13 页签。源码验收时 293 tests；1.3.0 全量 307 tests OK (skipped=1)，真实 CLI 合成 E2E 与包内 E2E（扫描→候选→隔离→列出→恢复）均已通过；已随 1.2.0 归档，并继续包含在 1.3.0/1.4.0/1.5.0 候选包。

## 保证

- 扫描不删除、不移动、不重命名用户文件；不清空回收站。
- 唯一不可逆操作是 purge：`quarantine-purge --entry <id> --apply` 或显式 `quarantine-purge-batch --apply`。只对 `quarantined`、保留期届满、entry 级校验通过的文件执行；默认 dry-run；批量最多 100 项，逐条预检、逐条结果，单条失败不影响其他条目。
- 隔离/恢复仍是同盘移动；扫描、索引、规则加载、启动缓存不删除用户文件。
- 隔离只接受“规则判定为绿色、规则可操作、位于授权扫描根、普通文件、同卷”的单个文件；目录、reparse、红/黄/未知、跨卷一律拒绝。
- 不结束进程；扫描、隔离、恢复、永久释放全程不请求管理员权限。P3.2.2 的 npm 与 pip 是仅有的第三方命令入口，只从各自独立页签或 `p322-clean` / `p322-pip-clean` 触发，默认预览，必须显式确认；不经过 shell，不接受路径或自定义参数。
- P3.2.2 npm：固定 `node.exe` + `npm-cli.js` + `cache clean --force`；找不到 node/npm、当前进程已提升、未确认时一律拒绝；300 秒超时、失败不重试；`deleted_anything=false`，结果用 `external_command=true` 标注。npm 可能删除它自己的缓存，且**无法回档**。
- P3.2.2 pip：只接受 `CLEANTOOL_PIP_PYTHON`、`%SystemRoot%\py.exe`、PATH 上的 py/python/python3；`py.exe` 固定 `-3`，固定 `-m pip --disable-pip-version-check --no-input cache purge`；不覆盖 `PIP_CACHE_DIR`；探测 15 秒、执行 300 秒、失败不重试、非提权；`deleted_anything=false`，结果用 `external_command=true` 标注。pip 可能删除它自己的缓存，且**无法回档**。
- P3.2.3 DO：固定 `powershell.exe -NoLogo -NoProfile -NonInteractive -Command "$ErrorActionPreference='Stop'; Delete-DeliveryOptimizationCache -Force"`；不使用 `-IncludePinnedFiles`，固定文件保留；每次单独 UAC，不可回档、不能取消；结果不进入四数字，`deleted_anything=false`。UAC 被禁用、管理员免提示、当前进程已提升或 cmdlet 不存在时禁用。
- P3.2.0 谨慎区地图只读：不删除、不移动、不结束进程、不调用 subprocess、不请求管理员权限；输出 `deleted_anything=false`，每个条目 `deletable=false`、`auto_select=false`；不进入四数字，不影响 P2 allowlist。
- P3 只有两个提权入口：P3.1 的 DISM 与 P3.2.3 的 DO。DISM 只能从“官方维护”页或 `p3-dism --apply --confirm ...` 触发；DO 只能从“DO 缓存”页或 `p323-clean --apply --confirm ...` 触发。两者都每次单独 UAC、固定 Microsoft 签名工具与固定参数；DISM 不直接删 WinSxS、不提供 `/ResetBase`/Windows.old；DO 不使用 `-IncludePinnedFiles`；两者都不允许取消，结果都不进入四数字。
- P3 提权进程是 Microsoft 签名的 `dism.exe` / `powershell.exe`，不是本工具代码；本工具没有自写提权 helper，`cleantool/p3.py` 与 `cleantool/p323.py` 都不含删除/移动原语。
- P0 只从显式白名单根目录只读扫描；遇到 junction/symlink 跳过并计数。
- P1.0 只写工具自己的 SQLite 索引；索引不是用户数据。
- P1.1 只读取 `rules/` 规则包；包损坏或锚点被改时拒绝加载，保留 last-known-good。
- P1.2 只写工具自己的缓存摘要和 SQLite 索引；缓存只存四区汇总，不存逐文件路径。
- P1.2 前端只消费 ScanService；service 不 import tkinter。P2 GUI 的清理、回档、永久释放按钮全部调用 ScanService/P2CleanupService，不直接移动/删除；永久释放仍需输入“释放”并二次确认。
- P1.3 的全盘索引只写目录聚合和有界 Top，不写逐文件表；红色目录可以观察，永远不可删。
- P1.4b 先写 `pending` manifest，再 `MoveFileExW`，再校验；失败/崩溃/孤儿只标 `needs_review` 或 `aborted`，不自动删除。
- purge 只有 `cleantool/purge.py` 含删除原语；API 只收 `entry_id`，不收路径；删除前两次硬断言 + size/mtime/sha256 校验。`cleantool/batch.py` 不含任何删除原语，只委托单条服务。
- P1.5 批量只接受显式路径/entry_id 清单；没有 `--all`、按状态筛选、目录遍历或通配。空清单、超过 100 项在任何移动/删除前整批拒绝。
- P2 清理只接受 `mode=p2_cleanup` 的已发布索引和 `record_id`；P1 candidate/occupancy 索引、路径、目录、通配一律拒绝。单次计划最多 2000 项，计划 10 分钟过期，执行时重新按索引解析并逐条复检。
- P2 发行可清理集固定为 82 条绿规则（A 类 10 条、B 类 72 条），排除 Windows Temp/SystemTemp、Minidump/MEMORY.DMP、ProgramData WER 两目录、LiveKernelReports。缺文件、schema 不识别、rules_version/hash 不匹配、任一规则指纹变化都 fail-closed，清理禁用，不回退到 89 条或全部绿区。
- P2 默认不勾选；B 类必须显式确认相关应用已关闭；红/黄/未知没有清理入口。3 天是回档保障窗口，不是定时器：到期不自动删除，仍需显式永久释放。
- manifest v1.1 记录隔离时的 `rules_version` / `rules_hash` / `tool_version`；旧 v1 批次可读，缺失时标 `rules_unknown`，不伪造。
- P1.3 的旧索引保留只删工具自有、名称合法、位于索引目录内的 `<scan_id>.sqlite` 与 `<scan_id>.occupancy.sqlite`。
- 规则包不能删除或重定向内置红/黄/绿锚点；未知仍然永远保护。
- 权限拒绝单独计 denied，不显示为 0 字节，也不计成工具 error。
- 未命中规则的路径一律 unknown，deletable=false、auto_select=false。
- 所有 P1.0/P1.3 记录行的 deletable/auto_select 固定为 false；隔离条目也不可删。
- 扫描、隔离、恢复、批量隔离/恢复、隔离清单/汇总/对账固定 `deleted_anything=false`；只有 purge 成功才允许 `true`，批量结果也只在 `kind=purge` 时可能为 `true`。
- 保留期只是显示/策略门槛，不是定时器：到期不会自动删除，仍需显式 `quarantine-purge --apply` 或批量 `quarantine-purge-batch --apply`。

## 快速开始

环境：Windows 10/11，Python 3.11+（本机验证为 Python 3.12.6，Tkinter 随 Python 安装）。

~~~bat
python main.py selfcheck
python main.py scan --max-seconds 30
python main.py classify "C:/Windows/Temp/a.tmp"
python main.py rules --tier red
python main.py gui
~~~

P0 只读扫描可以使用较短的时限先看效果：

~~~bat
python main.py scan --max-seconds 20 --max-files 20000 --quiet
~~~

报告默认是文本；需要机器可读结果时：

~~~bat
python main.py scan --json --out reports/scan.json
~~~

P1.0 逐文件索引扫描：

~~~bat
python main.py scan --v2 --max-seconds 30
python main.py scan --v2 --max-seconds 30 --json --out reports/scan-v2.json
~~~

分页读取索引：

~~~bat
python main.py files --index %LOCALAPPDATA%\CleanTool\index\<scan_id>.sqlite --limit 50
python main.py files --index <index> --tier green --status candidate --order size_desc --reason
python main.py files --index <index> --include-dirs --status skipped_denied
~~~

P1.3 全盘只读占用索引与目录树：

~~~bat
python main.py occupancy --root C:\ --max-seconds 420 --top 20
python main.py occupancy --root C:\ --json --out reports/occupancy.json
python main.py tree --index %LOCALAPPDATA%\CleanTool\index\<scan_id>.occupancy.sqlite --parent ""
python main.py index-prune --dir %LOCALAPPDATA%\CleanTool\index --keep 3 --dry-run
~~~

P1.4b 同盘隔离、恢复与永久释放（全部默认只演练；`--apply` 才执行）：

~~~bat
python main.py quarantine --path "C:\Users\me\AppData\Local\Temp\a.tmp"
python main.py quarantine --path "C:\Users\me\AppData\Local\Temp\a.tmp" --apply
python main.py quarantine-list
python main.py quarantine-restore --entry <entry_id>
python main.py quarantine-restore --entry <entry_id> --apply
python main.py quarantine-reconcile
python main.py quarantine-abort --entry <entry_id> --apply
python main.py quarantine-purge --entry <entry_id>
python main.py quarantine-purge --entry <entry_id> --apply
~~~

P1.5 显式批量（仍默认只演练；每批最多 100 项，清单一行一个路径/entry_id）：

~~~bat
python main.py quarantine-batch --path "C:\Users\me\AppData\Local\Temp\a.tmp" --path "C:\Users\me\AppData\Local\Temp\b.tmp"
python main.py quarantine-batch --from-file paths.txt --apply
python main.py quarantine-restore-batch --from-file entries.txt --apply
python main.py quarantine-purge-batch --from-file entries.txt
python main.py quarantine-purge-batch --from-file entries.txt --apply
~~~

P4 隔离策略（保留期 / 暂存上限 / 可选 EFS 加密；默认值写入 `%LOCALAPPDATA%\CleanTool\settings.json`）：

~~~bat
python main.py quarantine-settings
python main.py quarantine-settings --retention-days 7
python main.py quarantine-settings --quota-gb 2
python main.py quarantine-settings --encrypt on
python main.py quarantine-settings --encrypt off
python main.py quarantine-settings --json
~~~

P5 离线规则包（只改解释文字，不改匹配与层级）：

~~~bat
python main.py rulepack-inspect build/rulepack-demo.json
python main.py rulepack-apply build/rulepack-demo.json
python main.py rulepack-status
python main.py rulepack-clear
~~~

- 校验失败会给出错误码（如 `HASH_MISMATCH`、`UNKNOWN_RULE`），不会写入任何覆盖。

- 保留期可选 3 / 7 / 14 / 30 天，也可写 0–365 的整数；它只决定“何时允许释放”，**没有定时器，永远不会自动删除**，仍需显式 `quarantine-purge --apply`。
- 暂存上限默认 5 GB（`--quota-gb 0` 为不限制）。移动前按现有占用 + 本次大小校验，超限直接拒绝并把文件留在原处，错误码 `QUARANTINE_QUOTA_EXCEEDED`；已 restored/purged 的条目不计入占用。
- EFS 加密默认关闭。开启后隔离副本用 Windows EFS 加密（OS 原生、同用户透明可读），回档前自动解密；卷/账户不支持 EFS 时不做假成功——条目写 `needs_review` + `ENCRYPT_FAILED`，副本仍可正常恢复。GUI 的“隔离策略”面板与 CLI 都会显示探测结果。

P2 公测清理（全部默认只演练；`p2-clean --apply` 才隔离，`p2-release --apply` 才永久删除）：

~~~bat
python main.py p2-scan --max-seconds 60
python main.py p2-candidates --scan-id <scan_id> --limit 50
python main.py p2-plan --scan-id <scan_id> --record-id 123 --record-id 456
python main.py p2-clean --scan-id <scan_id> --record-id 123 --apps-closed
python main.py p2-clean --scan-id <scan_id> --record-id 123 --apps-closed --apply
python main.py p2-restore --entry <entry_id> --apply
python main.py p2-due
python main.py p2-release --entry <entry_id> --confirm 释放 --apply
~~~

P2 的 `p2-plan` 是只读预览（独立进程不保留计划）；真正执行用 `p2-clean`，它会在同一进程内生成计划并立即应用。GUI 可从“清理”页完成同样的计划/预览/执行，并从“隔离与回档”页撤销本次隔离或恢复选中条目。

P3.1 官方维护（默认只预览；`--apply` 才请求 UAC，必须精确确认操作 ID）：

~~~bat
python main.py p3-status
python main.py p3-preview
python main.py p3-dism
python main.py p3-dism --apply --confirm DISM_START_COMPONENT_CLEANUP
~~~

P3 是**不可回档**的独立区块：不进入四数字，不产生隔离 manifest，不走 `purge.py`；DISM 运行中不提供取消，关闭 GUI 也不会终止它。

P3.2.0 谨慎区只读地图（不会移动或删除任何文件）：

~~~bat
python main.py p32-scan
python main.py p32-scan --out build/yellow.json --json
python main.py p32-scan --out build/yellow-full.json --include-paths
python main.py p32-list --in build/yellow.json --route app_cache --limit 50 --json
~~~

`p32-scan` 默认不落盘；`--out` 默认脱敏（`%USERPROFILE%` / `<path>`），`--include-paths` 才保留完整路径。报告只覆盖黄色规则根，不是全盘黄色占用。

P3.2.1 黄色应用缓存（默认 dry-run；只有 `--apply` 才移动/恢复/释放）：

~~~bat
python main.py p321-status
python main.py p321-scan
python main.py p321-candidates --scan-id <scan_id>
python main.py p321-plan --scan-id <scan_id> --record-id 123
python main.py p321-clean --scan-id <scan_id> --record-id 123 --apply
python main.py p321-list --status quarantined
python main.py p321-restore --entry <entry_id> --apply
python main.py p321-release --entry <entry_id> --confirm 释放 --apply
~~~

`p321-clean` 没有 `--plan` 时会在同一进程内生成计划并立即执行；仍只接受 `record_id`，没有路径、通配或目录入口。应用运行中或无法确认时整单拒绝，不提供“仍然继续”。

P3.2.2 npm 官方缓存（默认只预览；只有显式确认并 --apply 才运行第三方命令）：

~~~bat
python main.py p322-status
python main.py p322-clean
python main.py p322-clean --apply --confirm NPM_CACHE_CLEAN
~~~

p322-clean 固定执行 node.exe <npm-cli.js> cache clean --force；没有路径、通配或自定义参数。找不到 node/npm、当前进程已提升、未确认时一律拒绝。命令失败不重试；npm 可能删除自己的缓存，无法回档，deleted_anything 仍为 false，结果用 external_command=true 标注。审计日志仅在传入 --state-dir 时写入 p322.log（JSONL）。

P3.2.2 pip 官方缓存（默认只预览；只有显式确认并 --apply 才运行第三方命令）：

~~~bat
python main.py p322-pip-status
python main.py p322-pip-clean
python main.py p322-pip-clean --apply --confirm PIP_CACHE_PURGE
~~~

p322-pip-clean 固定执行 py.exe -3 -m pip --disable-pip-version-check --no-input cache purge（或 python.exe 的同类命令）；只接受 CLEANTOOL_PIP_PYTHON、%SystemRoot%\py.exe、PATH 上的解释器；不覆盖 PIP_CACHE_DIR。找不到解释器/pip、当前进程已提升、未确认时一律拒绝。探测 15 秒、执行 300 秒；失败不重试；pip 可能删除自己的缓存，无法回档，deleted_anything 仍为 false，结果用 external_command=true 标注。审计日志仅在传入 --state-dir 时写入 p322-pip.log（JSONL）。

P3.2.3 Delivery Optimization 官方缓存（默认只预览；`--apply` 才请求 UAC）：

~~~bat
python main.py p323-status
python main.py p323-preview
python main.py p323-clean
python main.py p323-clean --apply --confirm DELIVERY_OPTIMIZATION_CACHE --wait
~~~

固定执行 `powershell.exe -NoLogo -NoProfile -NonInteractive -Command "$ErrorActionPreference='Stop'; Delete-DeliveryOptimizationCache -Force"`；不使用 `-IncludePinnedFiles`，固定（pinned）文件保留。每次操作单独 UAC；UAC 被禁用、管理员免提示、当前进程已提升或 cmdlet 不存在时禁用。不可回档、不能取消；结果不进入四个隔离数字，`deleted_anything` 仍为 false。

## 命令

| 命令 | 作用 |
|---|---|
| python main.py selfcheck | 校验规则库、四区优先级和未知保护 |
| python main.py scan | P0 只读类别级扫描（加 --include-yellow 也测量黄色） |
| python main.py scan --v2 | P1.0 只读逐文件索引扫描（仅绿色白名单范围） |
| python main.py files --index PATH | 分页读取 P1.0 索引 |
| python main.py occupancy | P1.3 全盘只读占用索引（目录聚合 + 有界 Top） |
| python main.py tree --index PATH | 读取全盘占用索引的单层目录聚合 |
| python main.py index-prune | 清理工具自有旧索引，默认保留最近 3 份 |
| python main.py classify PATH... | 判定任意路径属于红/黄/绿/未知 |
| python main.py rules --tier red/yellow/green/all | 列出规则 |
| python main.py quarantine | 显式隔离一个绿色文件（默认 dry-run） |
| python main.py quarantine-list | 列出隔离清单（不移动、不删除） |
| python main.py quarantine-restore | 恢复隔离文件（默认 dry-run） |
| python main.py quarantine-reconcile | 对账隔离清单与磁盘文件（不删除） |
| python main.py quarantine-abort | 确认一次 `aborted` 移动确实未发生（默认 dry-run） |
| python main.py quarantine-purge | 永久释放一个已隔离条目（默认 dry-run，不可恢复） |
| python main.py quarantine-batch | 批量隔离显式路径清单（默认 dry-run，≤100） |
| python main.py quarantine-restore-batch | 批量恢复显式 entry_id 清单（默认 dry-run，≤100） |
| python main.py quarantine-purge-batch | 批量永久释放显式 entry_id 清单（默认 dry-run，≤100） |
| python main.py quarantine-settings | 查看/修改隔离保留期、暂存上限与可选 EFS 加密 |
| python main.py rulepack-inspect <包.json> | 只读校验离线规则包（schema/字段/规则/hash） |
| python main.py rulepack-apply <包.json> | 校验并写入离线解释覆盖（下次启动生效） |
| python main.py rulepack-clear | 清除离线解释覆盖 |
| python main.py p2-scan | P2 只读清理范围扫描（仅 82 条 allowlist 根，发布 mode=p2_cleanup 索引） |
| python main.py p2-candidates | 分页查看某次 P2 扫描的候选（只读） |
| python main.py p2-plan | 用 record_id 生成 P2 内存计划预览（默认不移动） |
| python main.py p2-clean | 同进程生成计划并应用；默认 dry-run，`--apply` 才隔离 |
| python main.py p2-restore | 恢复显式 entry_id 清单（默认 dry-run） |
| python main.py p2-due | 列出保障期届满、可显式释放的条目（不删除） |
| python main.py p2-release | 永久释放到期条目；`--confirm 释放 --apply` 才执行 |
| python main.py p3-status | 查看 P3 官方维护状态（不启动 DISM） |
| python main.py p3-preview | 预览固定 DISM 操作、环境与 C: 可用空间（不请求 UAC） |
| python main.py p3-dism | 默认 dry-run；`--apply --confirm DISM_START_COMPONENT_CLEANUP` 才请求 UAC |
| python main.py p32-scan | P3.2.0 谨慎区只读地图（不移动、不删除、不执行命令） |
| python main.py p32-list --in PATH | 读取 `p32-scan --out` 报告并按路线过滤（不自动读上次结果） |
| python main.py p321-scan | P3.2.1 黄色应用缓存只读扫描（4 条 allowlist） |
| python main.py p321-candidates | 分页查看 P3.2.1 候选（只读，默认不勾选） |
| python main.py p321-plan | 用 record_id 生成黄色内存计划（不移动） |
| python main.py p321-clean | 同进程生成计划并应用；默认 dry-run，`--apply` 才隔离 |
| python main.py p321-list | 列出黄色隔离条目（只读，不修改） |
| python main.py p321-restore | 恢复显式 entry_id 清单（默认 dry-run） |
| python main.py p321-release | 满 72h 后显式永久释放；`--confirm 释放 --apply` 才执行 |
| python main.py p324-status | 查看 scoop/yarn/pnpm 官方缓存命令与只读路线（不执行） |
| python main.py p324-clean --manager pnpm | 默认预览；`--apply --confirm PNPM_STORE_PRUNE` 才执行官方命令 |
| python main.py p4-watermark | 只读容量水位（healthy/low/critical/unknown） |
| python main.py p4-snapshot --label 名称 | 追加一条只读容量快照 |
| python main.py p4-uninstall-begin --app 名称 | 记录卸载前可用空间基线 |
| python main.py p4-uninstall-end | 记录卸载后对比（只观测，不清理） |
| python main.py p4-mode --set report | 卸载跟踪模式：baseline/compare/report |
| python main.py p321-status | 查看黄色策略、应用检测与隔离摘要（只读） |
| python main.py p322-status | 查看 npm 解析结果、缓存路径与提升状态（不执行命令） |
| python main.py p322-clean | 默认预览固定 npm 命令；`--apply --confirm NPM_CACHE_CLEAN` 才执行，失败不重试 |
| python main.py p322-pip-status | 查看 pip 解释器、版本、缓存目录与提升状态（不执行命令） |
| python main.py p322-pip-clean | 默认预览固定 pip 命令；`--apply --confirm PIP_CACHE_PURGE` 才执行，失败不重试 |
| python main.py p323-status | 查看 DO 清理状态（不执行 PowerShell） |
| python main.py p323-preview | 预览固定 DO 命令、UAC 环境与 cmdlet 可用性（不执行删除） |
| python main.py p323-clean | 默认预览固定 DO 命令；`--apply --confirm DELIVERY_OPTIMIZATION_CACHE` 才请求 UAC |
| python main.py gui | 启动 Tkinter 界面（17 页签；谨慎区只读 + 黄色应用缓存清理 + npm/pip 缓存 + DO 官方清理；官方维护仅固定 DISM/DO） |

### P0 scan 参数

- --include-yellow：同时只读测量谨慎区，默认关闭。
- --max-seconds：本次扫描时间上限，默认 180 秒。
- --max-files：每个类别最多统计文件数，默认 200000。
- --samples：每个类别保留的样本数。
- --top：文本报告展示的最大文件数。
- --json / --out：输出 JSON 或写入文件。

### P1.0 scan --v2 参数

- --max-seconds：本次扫描墙钟上限，默认 180 秒。
- --max-files：全局文件行上限，默认 200000。
- --index-dir：索引目录，默认 %LOCALAPPDATA%\CleanTool\index。
- --index-path：指定索引文件（测试/调试；直接写该文件，不走发布）。
- --no-publish：保留 staging 供检查，不发布。
- --json / --out / --quiet：同 P0。

### P1.3 occupancy 参数

- --root：扫描根，默认 C:\；只读，不修改文件。
- --max-seconds：墙钟上限，默认 600 秒。
- --max-files：全局文件元数据上限，默认 2000000。
- --top-limit：SQLite 中保留的全局 Top 上限，默认 1000。
- --index-dir / --index-path：索引目录或直接指定 staging 文件。
- --no-publish：保留 staging 供诊断，不发布。
- --scan-id：测试/复现用 scan_id。
- --top：文本报告显示前 N 条，默认 20。
- --json / --out / --quiet：输出 JSON 或写入文件。

### P1.1 规则包

默认 `RuleService()` 优先读取 `rules/manifest.json`；manifest 不存在才回退内置 catalog，存在但无效会直接报错，不会静默回退。

~~~bat
python main.py rules --json
python main.py rules --tier red --json
python tools/export_rules.py
~~~

当前包：`version=p1.2-catalog-1`，`red=66 yellow=21 green=97 operations=6`（total 184），`rules_hash=sha256:edcfce6e185443560d9db4236631aab8e6ec1787f545f94e0553cdcd09968a7c`。`rules_hash` 覆盖红/黄/绿规则，不覆盖 operations。

P1.1 的完整校验顺序、锚点规则和验证记录见 [docs/P1_1_IMPLEMENTATION.md](docs/P1_1_IMPLEMENTATION.md)。

### P1.2 前端与启动缓存

~~~bat
python main.py gui
~~~

P1.2 的 GUI 不直接扫描，也不 import scanner/catalog/engine：

- 启动先读 last-good 缓存立即显示四区摘要；没有缓存时显示“首次扫描中”，不显示 0 B / 0 文件。
- 后台自动启动 candidate 扫描；2 秒是 UI 等待预算，不是扫描正确性预算，超过 2 秒继续显示上次完整结果并标“正在更新”。
- 文件列表、Top、规则库、路径检查全部走 ScanService；标签过滤只查索引，不重新扫描。
- 扫描中重新加载规则会被拒绝，并在状态栏显示“规则更新已拒绝：扫描进行中，仍在使用版本 X”。
- 缓存默认在 `%LOCALAPPDATA%\CleanTool\cache\candidate-last-good.json`，只存摘要；没有 SQLite 索引时逐文件分页明确报 NO_INDEX。

完整实现与验证见 [docs/P1_2_IMPLEMENTATION.md](docs/P1_2_IMPLEMENTATION.md)。

### P1.3 全盘占用与保留策略

全盘占用索引不是自动启动的：只有点击“全盘占用索引”或运行 `occupancy` 命令才会开始，文案明确“只读统计，不修改任何文件，不请求管理员权限”。

- 只写 DirRecord 目录聚合与有界 TopFile（默认 1000，UI 取 50），不写 FileRecord，不保留逐文件明细。
- 内存只保留当前目录栈和 Top 堆；每 500 个 DirRecord 批量提交。
- 任一子目录/文件 denied、truncated、reparse、error 会让整条祖先链 `complete=false`；UI 大小显示 `≥`。
- coverage=partial 时标题固定“已索引占用 Top”，不写“全盘完整占用”。
- 红色目录（例如微信 20G）可以出现在树和 Top 里，但必须带“禁碰区/不可删除”，且 `deletable=false`。
- 目录树只按 parent 查单层，展开时再加载；不承诺任意目录展开文件明细。
- 工具自己的索引目录/目标索引/staging 会从统计中排除，避免 SQLite 统计自己。
- 启动时 `ScanService` 调用 `prune_index_dir`，候选索引与占用索引各保留最近 3 份；只删工具自有、名称合法、位于索引目录内的文件，当前缓存对应的 scan_id 受保护。

### P1.4b 隔离、恢复与永久释放

隔离区是“可逆的中间状态”，不是删除：文件只是被同盘移动，仍然占用磁盘。P1.4b 增加单条显式 purge；P1.5 在此基础上增加显式批量入口，但仍没有压缩、计划任务或“到期自动释放”。

- 默认根 `%LOCALAPPDATA%\CleanTool\quarantine`；隔离 D: 文件必须显式传同卷 `--root`。
- 单条命令一次只接受用户显式指定的一个普通文件；P1.5 的批量命令也只能接收显式清单，不做目录遍历、不做状态筛选或通配勾选。
- 先写 `pending` manifest（tmp + fsync + os.replace），再 `MoveFileExW(..., flags=0)`，再校验目标 size/mtime/sha256 并写 `quarantined`；manifest 为 v1.1。
- 不使用 `MOVEFILE_COPY_ALLOWED`，绝不“复制后删除”；跨卷直接拒绝。
- 源必须是绿色、`deletable`、规则 `p0_actionable`、位于 `scan_root_for(rule)` 下；隔离区根必须是 `unknown`，不能落在红/黄/绿规则下。
- 恢复前重新校验 size/mtime/sha256；恢复不覆盖同名文件：原路径被占用时改为 `<原名>.restored-YYYYMMDD-HHMMSS`（冲突再加 `-2`…）。
- `pending + 源在 + 隔离文件不在` 对账为 `aborted`，需 `quarantine-abort --apply` 显式确认；双存在/双缺失/校验失败仍为 `needs_review`。
- purge 只接受 `entry_id`，不接受路径；目标必须位于隔离区批次内、状态为 `quarantined`、是普通文件且非 reparse，原路径不得重新出现。
- purge 默认 dry-run；`--apply` 前再次硬断言并校验 size/mtime/sha256，单条失败保留 `quarantined`，不递归删除批次目录。
- `purged` 与 `restored` 是终态；`bytes_released` 只统计 `purged` 记录的 manifest size。
- 保留期默认 3 天，由 `moved_at + retention_days` 派生；未到期显示不可释放，到期也不会自动删除。
- 在 P1.4b 阶段，GUI 不提供隔离/删除按钮，隔离/恢复/purge 只在 CLI 且默认 dry-run；P2 起 GUI 才通过 service 提供清理/回档，仍不提供任意路径删除。

完整状态机、校验矩阵、测试与限制见 [docs/P1_4_IMPLEMENTATION.md](docs/P1_4_IMPLEMENTATION.md)。

### P1.5 显式批量与只读仪表盘

P1.5 只增加“把显式清单交给单条服务”的批量层，不新增删除路径，也不放宽任何单条校验。

- 三个命令：`quarantine-batch`、`quarantine-restore-batch`、`quarantine-purge-batch`；默认 dry-run，只有 `--apply` 才移动/恢复/删除。
- 输入只接受重复的 `--path` / `--entry` 或 `--from-file`（UTF-8，一行一个，上限 1 MiB）；不接受 `--all`、按状态筛选、目录遍历或通配。
- 每批最多 100 项；空清单和超限清单在**任何**移动/删除前整批拒绝。
- 输入去重保序；结果保留 `requested / unique / duplicates_removed`，不会悄悄丢掉重复输入。
- 逐条调用现有单条服务，逐条预检、逐条结果；单条异常被捕获为该条 `error`，不影响其他条目。
- 每条结果保留底层 `cleantool.quarantine.result.v1` / `cleantool.purge.result.v1`，并附加 `item_index` 与 `input`，便于审计。
- 批次状态：dry-run 全计划为 `planned`；apply 全成功为 `completed`；全部拒绝/失败为 `rejected`/`failed`；混合为 `partial`；扫描进行中整批 `busy`，不执行任何条目。
- 批量 purge 不绕过保留期、`quarantined` 状态、批次内路径、普通文件/非 reparse、size/mtime/sha256 任一校验；`deleted_anything=true` 只可能出现在 `kind=purge`。
- P1.5 当时 GUI 新增只读“隔离仪表盘”：可清理候选 / 已隔离未释放 / 隔离区实际占用 / 已真正释放四个数字，加上 summary 与只读 entry 表；P1.5 阶段没有隔离、恢复或释放按钮（P2 起通过 service 增加）。
- 仍没有计划任务/调度器或“到期自动释放”；保留期只是可释放门槛。

完整实现、测试与限制见 [docs/P1_5_IMPLEMENTATION.md](docs/P1_5_IMPLEMENTATION.md)。

### P2 公测清理：82 条 allowlist、计划与 3 天回档

P2 是第一次把“隔离”交给外部用户，但风险模型没有变：P0 四区仍是唯一分类依据，P2 只增加“哪些绿色规则允许在公测中操作”的产品层。

- 发行可清理集：`release/p2_allowlist.json`，`schema=cleantool.p2.allowlist.v1`、`version=p2-release-3`，固定 **82/97** 条绿规则；A 类 10 条可推荐选择，B 类 72 条逐项确认；其余 15 条绿规则（含 P6 新增的 Signal/Element 缓存）只识别、标记 `NOT_IN_ALLOWLIST`，不进入可清理集。排除 7 条系统级绿规则（Windows Temp/SystemTemp、Minidump、MEMORY.DMP、ProgramData WER 两个目录、LiveKernelReports）。
- allowlist 每条记录 `rule_id / action_class / rule_fingerprint / note`。任一规则指纹变化、rules_version/hash 不匹配、缺条目、未知 schema 都使清理整体禁用；不会自动补条、不会回退到全部绿区。只读扫描/列表仍可用。
- 环境门禁：Windows 10 22H2（build ≥19045）或 Windows 11 22H2（build ≥22621）、x64、C: 为固定 NTFS、LOCALAPPDATA 在 C:、非域/Azure AD、单活动会话、非提升令牌。BIOS 明确标记的虚拟机/沙盒直接禁用清理；未检测到标记不能反推物理机。其他不满足项同样 fail-closed。
- P2 扫描只从 allowlist 的 82 条规则根出发，索引和报告写 `mode=p2_cleanup`；它不扫 Windows/Program Files/ProgramData/个人目录/聊天/凭据/回收站/reparse/UNC/网络盘/可移动盘。P2 计划和执行只接受这种索引；把 P1 candidate 或 occupancy 的 scan_id 传进来会直接 `NOT_P2_SCOPE`。
- 计划在内存中生成，TTL 600 秒，只存 `record_id`；单次最多 2000 项，100 项一批。生成时逐条校验：索引 scan_id、candidate 状态、green、allowlist、规则指纹、规则根、普通文件、非 reparse、非隔离区/索引目录、当前 size/mtime_ns 与索引一致、B 类已确认应用关闭。任一条失败整份计划拒绝，不在“部分有效”时偷偷执行。
- 执行时按 `record_id` 重新从索引解析并重新 lstat/分类/策略校验，不信任计划里的路径；无效条目逐条拒绝，合法条目按 100/批调用 P1.5 `BatchService.quarantine_paths`。出现 `needs_review` 或内部错误即停止后续批次，取消只在批次边界生效。
- 隔离/恢复的 run 固定 `deleted_anything=false`；只有显式 `p2-release` 且底层 purge 成功才可能 `true`，`bytes_released` 只统计真正删除的条目。
- 3 天 = 72 小时回档保障窗口：`moved_at + retention_days` 只是可释放门槛。没有计划任务、没有 Timer、没有后台 purge；到期不会自动删除，隔离文件仍占磁盘，直到用户显式永久释放。`moved_at` 空/非法时保持 `quarantined`，显示“保障期未知”，可恢复但不可释放，不迁 `needs_review`。
- 永久释放只列出 `quarantined/can_purge` 且已满 72 小时的条目；必须先输入“释放”并确认，逐条走 `PurgeService` 的批次/路径/状态/普通文件/size/mtime/sha256 校验。部分成功不回滚，结果会标 `partial`。
- GUI 有“清理”和“隔离与回档”两个操作页，但没有路径输入、强制删除或高级模式；候选来自 P2 索引，勾选后先生成计划再确认执行。“撤销本次隔离”只恢复本次 run 中成功隔离且仍为 `quarantined` 的 entry，不是“撤销最近批次”或整个隔离区。
- 0.9.3 起“隔离与回档”页显示“可释放时间（本地）”：到期条目显示“已可释放”，未到期显示本地日期；`moved_at` 空/非法/无时区显示“保障期未知，可恢复，不可释放”，不显示日期也不推算。汇总在存在未知条目时不给出“全部可释放”日期，文案固定“不会自动删除”。

P2 的完整实现、验证与限制见 [docs/P2_IMPLEMENTATION.md](docs/P2_IMPLEMENTATION.md)；规格见 [docs/P2_SPEC.md](docs/P2_SPEC.md)。

### P2.4 便携包、日志/诊断与三机演练

P2.4 是公测前最后一层“可交付性”，不改清理规则：

- 便携包采用**方案 B**：官方 CPython 3.12.6 embed-amd64 + 本工具可读源码 + `.bat` 启动器，解压即用，**不需要安装 Python**。0.9.7 由 `build/p2.4-096/repack.py` 在已验包基础上重建（内置测试工具与定位器）；P3 预览包由 `python tools/build_embeddable.py` 构建。两者都输出目录、zip、`.zip.sha256`、`SHA256SUMS.txt`、`.embed-build.json`；包内 `packaged.json` 记录 Python 版本与资源清单。
- 当前包同时带 Tk 8.6（`gui_included=true`）：双击 `启动.bat` 打开 GUI，`CleanTool.bat --version` / `selfcheck` / `diagnostics` 走 CLI。官方 embeddable 本身不带 Tk；没有 Tk 的构建会明确标成 CLI-only，不能冒充完整 GUI 包。
- 资源 fail-closed：包根存在 `packaged.json` 时，`rules/manifest.json` 缺失或损坏会直接拒绝启动/清理，**不会回退到内置规则或别的目录**。`tools/smoke_embeddable.py` 会临时改坏 manifest，确认非 0 退出且无 `selfcheck: OK`，再逐字节恢复。
- 日志：`%LOCALAPPDATA%\CleanTool\logs\cleantool.log`，滚动 5 个文件 × 2 MiB；初始化失败不阻塞启动。
- 诊断：`python main.py diagnostics --log-lines 100` 只打印预览；`--out diag.json` 才落盘。
- 完整报告：`python main.py report --out report.md`（或 `.json`）把规则版本、P4 水位、隔离区数量、P3.2.1 策略、P3.4 覆盖账本、最近快照和 p322/p322-pip/p324/p3 审计日志尾巴汇总成一个文件；只读、不删除、含本机路径（外发请仍用脱敏诊断 JSON）。GUI 在“支持与诊断”页有“导出完整报告”按钮。默认把盘符路径替换为 `<path>`，把用户名/计算机名/账户域替换为 `%USERNAME%` / `<redacted>`；不包含文件内容、不联网。
- GUI“支持与诊断”页（P3 在“隔离与回档”后增加“官方维护”页，P3.2.0 在“全盘占用”后插入“谨慎区（只读）”，P3.2.1 再增加“谨慎区清理”页）：预览/导出诊断、打开数据/日志目录；没有删除入口。
  - 三机演练：解压后直接双击包根 `生成演练报告.bat`；脚本用 `machine-<哈希>` 稳定标签（不含计算机名），在 `%LOCALAPPDATA%\Temp\CleanTool-Drill\<run_id>` 创建合成文件，走“扫描→计划→隔离→回档（SHA256）→再隔离→模拟到期→显式释放”，报告写到 `reports\drills\machine-<哈希>.json`。收齐三份后 `verify-drills.bat --dir reports\drills --require 3 --expected-version 0.9.7-p2.4` 要求 3 份不同 `machine_label` 与 `host_fingerprint`、且 `tool_version` 完全一致的报告。包根还内置 `生成测试文件.bat`、`定位演练文件.bat`、`定位并隔离演练文件.bat` 与 `测试工具说明.txt`。
- 报告在写出前自动脱敏：包根→`<package>`、用户临时目录→`%LOCALAPPDATA%`、用户目录→`%USERPROFILE%`、账户名路径组件→`%USERNAME%`；`policy.path` 不落原始路径，避免 `xwechat_files\wxid_...` 进入证据。`verify_drills.py --expected-version` 默认当前构建版本，旧 0.9.1 报告不能混入 0.9.2 gate。
- 历史 P2.4 验证包（已归档，不是当前交付）：`release/archive/0.9.7-p2.4/CleanTool-0.9.7-p2.4-embed-win64.zip`，15,407,730 B，SHA256 `807dc952e41c03dc6b427029e6c71ccbac6453068a770a1e0cf3ec0ea88e55ee`，构建于 2026-11-26T13:02:57Z；与 `.zip.sha256`、`.embed-build.json` 三者一致。0.9.6 只作测试工具基线，已归档；0.9.4/0.9.5 的包因 GUI 回调缺陷或测试工具未内置已归档，不得分发。
- 风险摘要诚实性：candidate/P2 扫描的 summary 声明 `mode` 与 `scope_tiers`（只含 `green`）。红/黄/未知卡显示“未扫描 / 本次扫描不覆盖此区”，不显示 0 B；摘要缺少 scope 时显示“范围未知”；只有扫描覆盖的区才允许显示 0 B，`coverage=partial` 的区保留 `≥` 与“已测得下限”。
- 三机 gate：**0.9.7-p2.4 当前仍为 1/3（只有 machine-1）；machine-4/machine-5 必须用同一 0.9.7 包重跑**。0.9.4 的 3/3 因 `_p2_confirm_var` GUI 回调缺陷作废，0.9.2 的 3/3 只作历史审计，都不能顶替 0.9.7。证据与停止条件见 [docs/P2_4_DRILL.md](docs/P2_4_DRILL.md)，实现见 [docs/P2_4_IMPLEMENTATION.md](docs/P2_4_IMPLEMENTATION.md)，用户说明见 [docs/P2_4_SUPPORT.md](docs/P2_4_SUPPORT.md)。

### P3 官方维护：固定 DISM、独立结果、不可回档

P3.1 只做一个操作：`DISM_START_COMPONENT_CLEANUP`。它不是文件清理，不进入四区候选，不产生隔离 manifest，不走 `purge.py`，也不直接删除 WinSxS。

- 固定命令：`dism.exe /Online /Cleanup-Image /StartComponentCleanup`；`dism.exe` 通过 `GetSystemDirectoryW` 解析，**不使用可被用户改写的 `%SystemRoot%`** 选择要提权启动的 exe。
- 每次单独 UAC：用 `ShellExecuteExW(runas)` 启动 Microsoft 签名的系统 DISM；主 GUI、扫描、分类、隔离、恢复、purge 永远非提升。当前进程已经提升时拒绝运行 P3，要求用普通权限重开。
- 提权面只接受操作 ID：没有路径、通配符、命令行、脚本或环境变量拼接；`--operation` 的 choices 只有一个值，`--apply` 必须同时 `--confirm DISM_START_COMPONENT_CLEANUP`。
- 状态：`starting → running → completed / failed / cancelled / unknown`。intent 先落盘；UAC 取消记 `cancelled`；退出码 0 成功，3010/1641 成功但需重启，其他失败。崩溃/断电后下次启动只标 `unknown`，不自动重试。
- 不支持取消：非提升进程无权终止提升子进程；DISM 运行中关闭窗口会被阻止，不提供取消按钮。通常几分钟、最长可到 30 分钟，可能重启。
- 独立结果：`free_before / free_after / free_delta` 只是 C: 可用空间观察值，不称“已真正释放”；DISM 结果**永不进入**四个隔离区数字。`deleted_anything` 在 P3 模块中恒为 `false`（它只描述本工具的文件删除入口）。
- 安全测试：`cleantool/p3.py` 的 AST 扫描无删除/移动原语、无 `subprocess`/`shell=True`；`SystemRoot` 被改指向 `C:\Users\Public\evil` 时仍解析到系统目录。
- UAC 策略预检（0.10.4）：只读 `EnableLUA` 与 `ConsentPromptBehaviorAdmin`；UAC 禁用、管理员提权不提示或策略读取失败时 `can_run=false`，官方维护按钮禁用，不会静默通过 `runas` 启动提升的 `dism.exe`。
- GUI 第 8 页“官方维护”：红色警示、固定命令、环境、C: 可用空间；必须勾选“我明白此操作不可回档，且可能需要重启”才启用按钮；没有任意路径输入、没有 `/ResetBase`、没有 Windows.old。
- GUI“DO 缓存（P3.2.3）”页：固定命令、环境、cmdlet 可用性、C: 可用空间与只读结果；必须勾选“我明白此操作不可回档，且可能重新下载更新”才启用按钮；没有路径、FileId、`-IncludePinnedFiles` 或取消按钮。

历史 0.10.4-p3 预览包（已归档，不是当前交付）：`release/archive/0.10.4-p3/CleanTool-0.10.4-p3-embed-win64.zip`，15,420,658 B，SHA256 `49fb8c0ca953e4b3940b378d645b5524075adb9813467b8b1a03efaf11cbecdb`，构建于 2026-11-27T12:58:37Z。打包烟测 8/8；包根已内置 `生成测试文件.bat` / `生成演练报告.bat` / `定位演练文件.bat` / `定位并隔离演练文件.bat` / `测试工具说明.txt`；包内 `p3-preview` schema 校验通过。0.10.4 只增加 UAC 策略预检，DISM/隔离/purge/allowlist 逻辑未改；本机当前 `EnableLUA=1`、`ConsentPromptBehaviorAdmin=0`，因此包内 `p3-preview` 返回 `can_run=false`、`UAC_PROMPT_DISABLED`，这是预期的 fail-closed 行为，不是 DISM 失败；恢复默认 UAC 提示后重新打开“官方维护”页即可。**真实 DISM 主路径来自 0.10.0-p3：2026-11-26 在 machine-1 运行 9 次 completed/exit 0**（7 次主表：前两次实际清理 109 秒/31 秒，后五次为已清理后的 1–2 秒快速返回；另 2 次为 UAC 不提示期间的静默快速返回）；**0.10.1-p3 于 18:08 完成 1 次真实成功运行**（`20261126-100823-07025f3f`，`completed`、exit 0、`reboot_required=false`，DISM 日志新增 18:08:24 会话），运行完成后状态栏显示完成文案，不再残留“已请求 UAC”；**真实 UAC 取消也已在 0.10.0 上通过**（`20261126-090142-c056ba19`，`cancelled`、`exit_code=null`，DISM 日志无新增会话）。它是 P3 预览，不是 P2.5 公测包。0.10.0–0.10.3 包已移到 `release/archive/0.10.0-p3/`、`release/archive/0.10.1-p3/`、`release/archive/0.10.2-p3/`、`release/archive/0.10.3-p3/`。

实现与验证见 [docs/P3_IMPLEMENTATION.md](docs/P3_IMPLEMENTATION.md)，边界与已拍板决策见 [docs/P3_PRIVILEGE_POLICY_NOTES.md](docs/P3_PRIVILEGE_POLICY_NOTES.md)。

### P1.0 files 参数

- --index：必填，scan --v2 生成的 SQLite。
- --tier：red / yellow / green / unknown。
- --status：candidate / protected_red / protected_yellow / unknown / skipped_denied / skipped_reparse / skipped_truncated / error。
- --rule / --root：按规则 ID 或扫描根 ID 过滤。
- --offset / --limit：分页，limit 为 1..1000，默认 100。
- --order：size_desc / size_asc / path_asc。
- --include-dirs：包含目录行。
- --reason：显示 reason_code / reason_text。
- --json：输出分页 JSON。

## 四区

| 区 | 颜色 | 当前行为 | 删除 |
|---|---|---|---|
| 禁碰区 | 红 | 只识别、只报告；全盘占用可观察 | 不提供直接删除入口；只能走 Windows 官方接口 |
| 放心区 | 绿 | 只读扫描、逐文件索引、候选统计；P2 只对 82 条 allowlist 开放隔离 | P2 GUI/CLI 显式隔离；永久释放需保障期届满 + 输入“释放” + 逐条校验 + `--apply` |
| 谨慎区 | 黄 | 只定义、只报告 | 逐项确认；优先官方命令/接口 |
| 未知区 | 灰 | 默认保护 | 不提供删除入口；隔离区根也必须是未知区 |

判定优先级：RED > YELLOW > GREEN > UNKNOWN。

当前规则规模：

~~~text
red=66 yellow=21 green=97 total=184 operations=6
~~~

- 红区：Windows 核心、系统根对象、Program Files、安装器缓存、用户个人目录、聊天记录、密钥/凭据、安全软件/OEM。
- 绿区：临时目录、Chrome/Edge/Brave/Vivaldi/Opera/Firefox 缓存、Electron 缓存、崩溃转储、缩略图、着色器缓存。
- 黄区：Chrome 端侧 AI 模型、VS Code CachedData、Windows Update/Windows.old、包管理器缓存、Windows 日志、旧版本残留；另有 DISM/cleanmgr/npm/pip/scoop 六个官方操作说明。
- 未知区：未命中规则、路径异常、非 C 盘/UNC、重解析点、权限拒绝等，一律保护。

完整规则与冲突决定见 [docs/P0_IMPLEMENTATION.md](docs/P0_IMPLEMENTATION.md)。历史设计草案见 [docs/P0_RULE_SPEC.md](docs/P0_RULE_SPEC.md)。

## 扫描范围与完整性

P1.0 的 scan --v2 是 **candidate 范围**，不是全盘扫描：

- 只从 GREEN_RULES 推导扫描根；支持 exact、subtree、glob、glob_subtree。
- 每个路径仍用完整规则分类，红 > 黄 > 绿 > 未知；红/黄/未知目录只记录，不递归。
- 真实候选扫描的 red/yellow/unknown 通常为 0，因为根只来自绿区；判断任意单一路径请用 classify。
- status 表示扫描生命周期（complete/cancelled/timeout/partial/error）；coverage 表示数据完整性（denied/reparse/截断/error 时为 partial）。
- status=complete 才发布索引；coverage=partial 仍发布，但 index.complete=false，不能当完整总量。
- denied 目录会写成 skipped_denied 行，不静默归零。
- cancelled/timeout/partial/error 丢弃 staging，不发布半份索引。

P1.3 的 occupancy 是 **观察范围**，不是清理候选：

- 全盘扫描只统计目录聚合与全局 Top；红色/黄色/未知目录也参与聚合，但全部不可删。
- 目录聚合不完整时，大小只是下限，UI 显示 `≥`；不能当精确占用。
- 全盘索引不生成逐文件表，不能像候选索引那样分页查看任意目录内的文件。
- 系统卷信息、回收站结构、pagefile/hiberfil、权限拒绝目录会表现为 denied 或受保护记录，不是 error 堆栈，也不是 0 字节。

## 测试

~~~bat
python -m unittest discover -s tests -v
~~~

当前 **325 个测试通过，1 个 symlink 用例在 Windows 无权限环境跳过**。覆盖：

- 路径组件边界、短名、尾点/尾空格、ADS、通配符、..、重解析点跳过。
- 红 > 黄 > 绿 > 未知的优先级。
- 每条规则对自身探针路径的判定（防止规则永不生效或被红区覆盖）。
- P0 scanner 的 exact/subtree/glob/glob_subtree、权限拒绝、零删除。
- P1.0 索引扫描的 exact/glob/glob_subtree、red/yellow 优先、未知保护、denied、reparse、取消、max_files。
- P1.0 SQLite 分页、facets、by_tier、rule_stats。
- ScanCoordinator 单槽 BUSY、扫描中规则热更新拒绝、last-known-good、异常清理。
- P1.1 规则包：schema、hash、counts、缺/改红黄绿锚点、绿区越界、坏包保留 LKG、扫描元数据。
- P1.2 缓存：roundtrip、原子写、missing 不伪造 0、规则/hash/扫描根漂移 warning、20 类非法缓存拒绝、只有 complete candidate 可缓存。
- P1.2 ScanService：扫描后 summary.source=scan、分页/Top/未知保护、重启 source=cache 且分页抛 NO_INDEX、空服务不显示假 0、service 不 import tkinter。
- P1.3 目录聚合：嵌套 denied、文件 denied、reparse 三类夹具的祖先链传播；Top 有界排序；工具索引不统计自己；取消不发布。
- P1.3 索引保留：每类保留 keep 份、protect、dry-run、非匹配文件/staging/目录不动。
- P1.3 ScanService：占用 roundtrip、summary/top/tree、重启后从已发布索引读。
- P1.4a/P1.4b 隔离：`_validate_source` 只取一次规则快照、dry-run 不创建根/不移动、apply 后源消失/目标存在/manifest=quarantined、v1.1 jsonschema、恢复原字节且先校验 hash、同名冲突改名、红/黄/未知/目录/reparse/跨卷拒绝、隔离区内再隔离拒绝、pending 正证据升级/坏 hash 保留 needs_review、源在隔离文件不在判 aborted 并可确认、孤儿只报告、summary/list、ScanService capabilities。
- P1.4b purge：只收 entry_id、默认 dry-run 不删、apply 后 manifest=purged/deleted_anything=true、未知 entry/非 quarantined/文件缺失/保留期未到/哈希或大小不一致/原路径重现/批次外路径全部拒绝且 mock 证明未调用删除、删除失败保留 quarantined、清单写失败返回 needs_review 且不重复删、旧 v1 升级兼容、`bytes_released` 与 `bytes_on_disk`、busy 拒绝、CLI dry-run/apply。
- scan v2、occupancy v1、quarantine v1/v1.1 与 purge result v1 JSON Schema 校验，以及 deleted_anything=true / deletable=true 的非法组合会被拒绝。
- P1.5 批量：显式清单/--from-file、空批与超 100 整批拒绝、去重保序、dry-run 不创建隔离根、apply 逐条结果、单条失败不影响其他、批量 purge 只释放合法条目、busy 整批拒绝、batch.result.v1 schema、真实 CLI 工厂回归（不再把规则列表当 RuleService）。
- P2：82 条 allowlist 冻结、规则/allowlist 漂移 fail-closed、环境门禁（含虚拟机标记禁用）、P2 专用 mode、计划 TTL/2000 项上限、record_id 重新解析、B 类 apps_closed、重复路径整单拒绝、应用/撤销/恢复/释放、schema；MoveFileEx AST 正向+反向守卫与 p2 无删除原语。
- P1.5 当时 GUI：8 个页签、隔离仪表盘四个数字与只读 entry 表；P2 为 9 个页签并增加清理/回档操作；P2.4 增加“支持与诊断”；P3 增加第 7 页“官方维护”，共 11 页；P3.2.0 增加“谨慎区（只读）”，共 12 页；P3.2.1 增加“谨慎区清理”，共 13 页；P3.2.2 增加“npm 缓存”，共 14 页；pip 增量增加“pip 缓存”，共 15 页；P3.2.3 增加“DO 缓存”，共 16 页；P4 增加“容量水位（P4）”，共 17 页。
- P2 allowlist：真实发行文件 82 条 / A=10 / B=72；有效子集可启用；未列入 allowlist 的绿规则不可清理；rules_version/hash 漂移、规则指纹变化、7 条系统级排除、红区混入、环境不支持、缺失/未知 schema 全部 fail-closed。
- P2 服务：计划 dry-run 不移动、apply 后隔离并可撤销、stale 拒绝且不创建隔离根、P1 candidate 索引拒绝、B 类未确认应用关闭拒绝、空选择/2001 项拒绝、计划过期拒绝、101 文件分 2 批、中文长文件名、retention 0 释放需确认“释放”、retention 3 未到期拒绝、allowlist 版本变化使计划失效、批次边界取消不误报无候选。
- P2 安全：AST 调用点断言只有 `quarantine.py` 调 `_MoveFileExW`（GUI 说明文案不算）；p2.py 无删除原语；清理槽与扫描槽互斥，扫描/清理进行中热更新被拒绝。
- P2.4 日志/诊断：日志幂等与滚动上限、不可写目录不抛异常；诊断默认路径脱敏、完整路径模式仍脱敏账户名、机器名/账户域字段写 `<redacted>`、原子写。
- P2.4 三机门槛：三份不同 label/指纹的报告通过；同指纹重复机器不通过；失败报告不计入 accepted。
- P2.4 资源 fail-closed：打包模式缺/坏 rules manifest 不回退，坏 manifest 时 selfcheck 必须非 0；缺 allowlist 时清理禁用。
- P2.4 GUI 风险摘要：未扫描区不显示 0、缺 scope 显示范围未知、`coverage=partial` 保留 `≥` 与“已测得下限”、只有覆盖区才允许 0 B。
- 0.9.3 可释放时间：空/非法/naive `moved_at` 不显示日期也不推算；到期只认 `can_purge`（与 `is_purge_due` 同源）；UTC→本地跨日期边界；混合 due+future+unknown 时“全部可释放”不给日期；完成文案不造日期；完成文案只统计本次 run 实际隔离的 entry_id，不会被隔离区里更早的到期条目误导。
- 包内删除原语白名单：仅 `cleantool/purge.py` 允许 `os.remove(`；另有反向测试断言 purge.py 恰好一次删除调用、API 不含 path 参数。
- P2.5 beta gate：20 人下限、21 天下限、硬上限 30、版本精确匹配、回档演练全通过、停止条件/P0/open hard category、五个硬指标全零；缺台账/坏 JSON/未知字段/重复参与者 fail-closed。
- P3：固定操作/固定参数、未知操作与缺确认拒绝、成功/3010/非 0/UAC 取消、intent 持久化、崩溃后 reconcile 为 unknown、状态目录不可写、已提升环境拒绝；UAC 策略预检 4 项（UAC 关闭、管理员提权不提示、策略读取失败均 fail-closed，只有提示可用才 can_run=true）；AST 证明 `p3.py` 无删除/移动原语、无 `subprocess`/`shell=True`；`SystemRoot` 被改指向时仍解析到系统目录；preview/state/operation 三个 schema 校验；ScanService 清理槽在完成后释放。
- P3.2.1：6 条黄色 allowlist 与规则指纹、schema/版本漂移 fail-closed、第 6 条之外黄规则不可进入、Chrome/VS Code 关闭检测与运行/未知拒绝、执行前复检、v1.2 manifest 往返、绿色/黄色 schema 互斥、独立黄色根、计划只收 record_id、索引变化整单拒绝、移动失败、恢复 hash、72h 释放、dry-run、合成扫描→计划→隔离→恢复→再隔离→释放闭环、GUI 第 13 页签无路径输入且释放初始禁用。
- P3.2.0：20 条黄色规则路线（Chrome AI 三条 + CachedData 属 app_cache；VS Code logs/Crashpad 属 observe）、未知黄规则默认 observe/未分类、重叠规则合计去重与权威归属、缺失根不伪造 0、权限拒绝根按 denied 计 partial（不报不存在、不填 0）、红色根/子目录不进入、`max_files` 保留下限、timeout、独立朴素遍历对账、glob 字面末尾、glob 展开统计只计一次、items 永远不可删、源码无删除/移动/subprocess、schema 校验、`p32-list --in`、导出脱敏、服务单槽 busy。
- P3.2.0 GUI：谨慎区页签唯一按钮，不含清理/删除/隔离/释放/回档；不写死“20 条”；状态说明与生成时间可见；页脚不被可伸展列表挤掉。
- P3.2.2 npm：固定 argv 与无 shell、默认预览不执行、未确认/已提升/缺 node 全部拒绝、非零退出不重试、超时、输出尾部截断到 4000 字符、JSONL 审计日志、status/result 两个 schema 校验；GUI 第 14 页签无路径输入、唯一确认勾选框、缺 node 或提升时禁用执行。
- P3.2.2 pip：解释器解析（py 固定 -3、python 不加）、缺解释器/缺 pip/提升/未确认拒绝、固定 argv 与无 shell、默认预览、非零退出不重试、探测与执行超时、4000 字符截断、JSONL 审计、GBK/UTF-8 输出解码、status/result 两个 schema 校验；GUI 第 15 页签无路径输入、唯一确认勾选框、缺 pip 或提升时禁用执行。
- P3.2.3 DO：固定 argv 且无 `-IncludePinnedFiles`、未知操作/缺确认/已提升/UAC 禁用/UAC 免提示/cmdlet 缺失拒绝、UAC 取消不算成功、非 0 退出不算成功、崩溃恢复 `unknown`、状态目录不可写不启动、模块无删除/移动原语且仅一处 `subprocess.run`、status/preview/result 三个 schema 校验、CLI 缺确认不启动、ScanService 槽释放；GUI 第 11 页签（总第 16）无路径输入，确认勾选前执行按钮禁用。

## 项目结构

~~~text
cleantool/
  catalog.py   红/黄/绿规则表与官方操作
  models.py    Tier/Rule/FileRecord/ScanReportV2 + DirRecord/TopFile/OccupancyReport
  paths.py     路径规范化、规则匹配、四区判定
  engine.py    规则引擎与 selfcheck
  scanner.py   P0 只读类别级扫描器
  index.py     P1.0 SQLite 文件索引、分页、旧索引保留
  indexer.py   P1.0 只读逐文件索引扫描器
  occupancy.py P1.3 全盘只读目录聚合、占用索引、有界 Top
  quarantine.py P1.4a/P1.4b 同盘隔离、manifest v1.1、对账、aborted、恢复
  purge.py     P1.4b 唯一删除原语位置：单条显式永久释放
  batch.py     P1.5 显式批量隔离/恢复/释放（逐条委托，无删除原语）
  p2.py        P2 allowlist/环境门禁/内存计划/分批应用/撤销/显式释放（UI 无关）
  p3.py        P3.1 固定 DISM StartComponentCleanup、runas、状态/对账（无删除原语）
  yellowmap.py P3.2.0 谨慎区只读地图：路线、阻塞原因、coverage、跨规则去重合计
  yellow_cleanup.py P3.2.1 黄色 allowlist、应用关闭检测、v1.2 计划/隔离/恢复/释放
  p322.py      P3.2.2 固定 npm cache clean 命令：解析、预览、执行、审计（无删除原语）
  p322_pip.py  P3.2.2 固定 pip cache purge 命令：解释器解析、预览、执行、解码、审计（无删除原语）
  p323.py      P3.2.3 固定 Delivery Optimization 官方 cmdlet：预览、runas、状态/对账（无删除原语）
  logs.py      P2.4 滚动文件日志（失败不阻塞启动）
  diagnostics.py P2.4 本地诊断导出（默认路径/账户/机器脱敏，无文件内容）
  rules_store.py P1.1 规则包加载、锚点/hash 校验
  cache.py     P1.2 启动 last-good 缓存（只存摘要、原子写）
  service.py   RuleService / ScanCoordinator / ScanService（UI 无关）
  report.py    文本/JSON 报告
  cli.py       命令行
  gui.py       Tkinter 界面（17 页签；只消费 service；无路径输入、强制删除；谨慎区只读 + 黄色应用缓存 + npm/pip 缓存；官方维护仅固定 DISM/DO）
schemas/
  scan.v2.schema.json           P1.0 JSON Schema
  occupancy.v1.schema.json      P1.3 JSON Schema
  quarantine.v1.schema.json     P1.4a legacy manifest Schema
  quarantine.v1.1.schema.json  P1.4b manifest Schema
  quarantine.v1.2.schema.json  P3.2.1 黄色 manifest Schema
  purge.result.v1.schema.json  P1.4b purge 结果 Schema
  batch.result.v1.schema.json  P1.5 批量结果 Schema
  p2.allowlist.v1.schema.json  P2 发行可清理集 Schema
  p2.plan.v1.schema.json       P2 计划 Schema
  p2.run.v1.schema.json        P2 隔离/撤销/恢复/释放 run Schema
  p2.due.v1.schema.json        P2 到期可释放清单 Schema
  p3.preview.v1.schema.json    P3 固定操作预览 Schema
  p3.state.v1.schema.json      P3 状态/最后结果 Schema
  p3.operation.v1.schema.json  P3 start 结果 Schema
  p3.yellow_inventory.v1.schema.json P3.2.0 谨慎区只读地图 Schema
  p322.npm_clean.v1.schema.json P3.2.2 npm 结果 Schema
  p322.pip_clean.v1.schema.json P3.2.2 pip 结果 Schema
  p322.pip_status.v1.schema.json P3.2.2 pip 状态 Schema
  p322.status.v1.schema.json    P3.2.2 npm 状态 Schema
  p323.operation.v1.schema.json P3.2.3 DO start 结果 Schema
  p323.state.v1.schema.json    P3.2.3 DO 状态 Schema
  p323.preview.v1.schema.json  P3.2.3 DO 预览 Schema
  rules-manifest.v1.schema.json P1.1 manifest Schema
  rules.v1.schema.json          P1.1 规则文件 Schema
  operations.v1.schema.json     P1.1 官方操作 Schema
rules/
  manifest.json / red.json / yellow.json / green.json / operations.json
release/
  p2_allowlist.json    P2 公测 82 条发行可清理集（A10/B72）
  p3_yellow_allowlist.json 黄色应用缓存可清理集（1.6.0 起 6 条）
  CleanTool-1.5.5-p3.3-embed-win64/ 1.5.5 内部候选（P0–P3.3；npm/pip 确认按钮修正；无演练/测试工具）
  CleanTool-1.5.5-p3.3-embed-win64.zip + .sha256 + .embed-build.json
  archive/1.5.3/                      1.5.3 内部候选（P0–P3.3；npm/pip 环境注入、DO 系统盘读取未修，历史与回滚）
  archive/1.5.2/                      1.5.2 内部候选（P0–P3.3；黄色对账误判、P2 按钮/翻页缺陷，历史与回滚）
  archive/1.5.1/                      1.5.1 内部候选（P0–P3.3；黄色释放/恢复旧语义，历史与回滚）
  archive/1.5.0/                      1.5.0 发布候选（P0–P3.2.3；历史与回滚）
  archive/1.4.0/                      1.4.0 发布候选（P0–P3.2.2；历史与回滚）
  archive/1.3.0/                      1.3.0 发布候选（P0–P3.2.2 npm；历史与回滚）
  archive/1.2.0/                      1.2.0 发布候选（P0–P3.2.1；历史与回滚）
  archive/1.0.0/                      1.0.0 发布包（P0–P3.1 冻结；历史与回滚）
  archive/0.9.7-p2.4/                 P2.4 测试包（gate 1/3，内置测试工具，仅历史）
  archive/0.10.4-p3/                  P3 预览包（UAC 策略预检，内置测试工具，仅历史）
  archive/0.9.1-p2.4/                 旧 embed / PyInstaller 产物（仅历史，禁止分发）
  archive/0.10.0-p3/                  0.10.0 P3 预览包（9 次真实 DISM + UAC 取消证据所在版本，仅历史）
  archive/0.10.1-p3/、0.10.2-p3/、0.10.3-p3/  P3 历史预览包（状态栏/测试工具/按钮布局，仅历史）
tools/
  export_rules.py      从 catalog 生成规则包
  build_embeddable.py  P2.4 方案 B 便携包（官方 embeddable Python）+ SHA256 + zip
  smoke_embeddable.py  P2.4 打包后资源 fail-closed 冒烟
  run_drill.py         P2.4 单机扫描/隔离/回档/释放演练
  verify_drills.py     P2.4 三机演练门槛校验
  beta_gate.py         P2.5 离线公测台账校验与 gate（不读磁盘、不联网）
reports/
  drills/              演练证据（不含明文用户名/主机名）
  beta/                P2.5 公测运营台账与空模板（不含真实路径）
docs/
  P0_IMPLEMENTATION.md   P0 实现说明
  P0_UI_WIREFRAME.md     P0 界面低保真稿与禁止项
  P1_IMPLEMENTATION.md   P1.0 实现与验证
  P1_1_IMPLEMENTATION.md P1.1 规则包实现与验证
  P1_2_IMPLEMENTATION.md P1.2 UI 适配、启动缓存与验证
  P1_3_IMPLEMENTATION.md P1.3 目录聚合、全盘占用与验证
  P1_4_IMPLEMENTATION.md P1.4a/P1.4b 同盘隔离、manifest v1.1、aborted、显式 purge
  P1_5_IMPLEMENTATION.md P1.5 显式批量与只读隔离仪表盘
  P2_SPEC.md            P2 公测清理规格（已实现）
  P2_IMPLEMENTATION.md  P2 实现、验证与限制
  P2_4_SUPPORT.md       P2.4 便携版用户支持说明
  P2_4_DRILL.md         P2.4 三机演练门槛与 0.9.7 当前 1/3 证据
  P2_4_IMPLEMENTATION.md P2.4 日志/诊断/打包/演练实现
  P2_5_BETA_PLAN.md      P2.5 公测计划、门槛、停止条件
  P2_5_ONBOARDING.md     P2.5 参与者引导与受控回档演练
  P2_5_FEEDBACK.md       P2.5 反馈分级、模板与台账结构
  P3_IMPLEMENTATION.md   P3.1 固定 DISM 实现、状态机、测试与限制
  P3_2_SPEC.md           P3.2 谨慎区规格（P3.2.0/P3.2.1/P3.2.2/P3.2.3 已实现）
  P3_2_1_SPEC.md         P3.2.1 黄色应用缓存隔离规格（已实现）
  P3_2_1_IMPLEMENTATION.md P3.2.1 实现、测试与发布状态
  P3_2_IMPLEMENTATION.md P3.2.0 只读地图实现、真实扫描与限制
  P3_2_2_IMPLEMENTATION.md P3.2.2 npm/pip 官方缓存命令实现与包内验证
  P3_2_3_SPEC.md         P3.2.3 DO 官方缓存清理规格
  P3_2_3_IMPLEMENTATION.md P3.2.3 DO 实现、固定命令、测试与本机 UAC 限制
  P3_PRIVILEGE_POLICY_NOTES.md P3 提权边界、方案与已拍板决策
  P1_ARCHITECTURE.md     P1.2–P1.5 设计约束
  P0_RULE_SPEC.md        历史设计草案
tests/                   单元测试与只读夹具
main.py                  CLI 入口
app_main.py              便携包单入口：无参数启动 GUI，有参数走 CLI
~~~

## 明确不做

- 不做没有显式清单的批量、不清空回收站、不自动 purge。
- 扫描不移动文件；只有显式 `quarantine` / `quarantine-restore` / P2 GUI 操作加确认才同盘移动/恢复。
- 永久删除入口只有 `quarantine-purge` / `quarantine-purge-batch` / `p2-release`（GUI 为显式释放按钮），都只收 `entry_id`，没有路径参数、`--all`、通配或目录遍历。
- 不结束浏览器/IDE/游戏进程。
- 除 P3 的固定 `dism.exe /Online /Cleanup-Image /StartComponentCleanup`、P3.2.2 的固定 npm `cache clean --force` 与 pip `cache purge`、P3.2.3 的固定 `Delete-DeliveryOptimizationCache -Force` 外，不执行 Windows Update、其他包管理器命令，也不执行 `cleanmgr`、`/ResetBase`、Windows.old 清理或任何其他提权命令。
- 不写注册表、不改服务、不改启动项。
- 不自动后台静默全盘索引；全盘索引只在用户点击/命令后运行。
- 不按扩展名猜可删，不做内容识别。
- 不做路径输入式清理、按目录“全选”、强制删除、高级模式或整程序提权。candidate 不是“现在可删”，占用 Top 也不是清理候选；P3 只提权固定的 `dism.exe` / `powershell.exe`，本工具代码不提权。
- 不做调度器/计划任务/后台 Timer；不会在启动、对账、扫描或关闭程序时自动 purge。
- P3.2.0 不提供黄色区清理、隔离或释放入口；黄色地图只解释路线和阻塞原因，不把黄色升级成可删。P3.2.1 仅对 6 条黄色应用缓存提供独立入口，其余 14 条黄色规则仍只观察。P3.4 的 scoop/yarn/pnpm 只调用官方命令，本工具不直接删除任何文件。

## 已知限制

- 规则是保守白名单；未覆盖的可清理项会落入 unknown，表现为“不推荐清理”，这是有意的假阴性。
- 红区安全/OEM 清单不声称穷尽所有厂商；未列出的目录仍由 unknown 保护。
- P3.2.0 黄色地图只覆盖黄色规则根，不是全盘黄色占用；单行大小可能重叠，不能相加；`coverage=partial` 是已测得下限，不是完整总量。
- P3.2.1 只覆盖 6 条黄色应用缓存，不是全部黄色区；应用进程检测是瞬时快照，执行前会复检，但应用可在两次检查之间启动，因此中途检测到启动会停止后续条目并返回 partial，不回滚。黄色缓存被应用重新生成后，隔离副本仍可显式释放，释放不会触碰新缓存；原路径存在时拒绝黄色恢复，避免留下 `.restored-*` 文件。绿色条目仍保持“原路径重现即拒绝释放”和改名恢复。
- P3.2.2 只做 npm 与 pip；P3.4 把 scoop/yarn/pnpm 也纳入官方命令入口，但三者同样无法回档、执行时可能联网，缓存目录只用于展示，不用于本工具直接删除。
- P3.2.3 只做 Delivery Optimization；Windows Update 下载缓存与 Windows.old 仍无官方入口，P3.4 只给只读路线。DO 清理不可回档、不能取消，pinned 文件保留；构建机 `ConsentPromptBehaviorAdmin=0` 只验证了 fail-closed，没有执行真实 DO 删除，真机验收需恢复默认 UAC 提示。
- P4 只读，不提供清理；`deleted_anything` 恒 false，卸载前后差值只是观测值，不代表本工具删除量。P3.4 的 pnpm store 路径随项目变化，工具不推断，只显示探测结果；scoop/yarn 未安装时返回 `STORE_NOT_AVAILABLE`。
- 1.5.5 已完成五模块代码评审修正，并修正 npm/pip 未勾选确认时按钮可点击的问题，但未做外部公测；真实 DO 删除（需恢复默认 UAC）、真实 npm/pip 缓存清理和第二台机器普通桌面验收仍未完成。P3.3 预检只覆盖四个写索引的扫描入口，不 gate 隔离/释放；TIMEOUT 同进程粘性，需重启（或 force）重试；1.4.0 不认识 DO 页面与 `p323-*` 命令；1.3.0 不认识 pip 页面与 `p322-pip-*` 命令；1.2.0 不认识 npm/pip 页面与 `p322-*` 命令；1.0.0 包遇到 v1.2 黄色隔离区会拒绝整批，不列出、不恢复、不释放、不改写。

</details>
