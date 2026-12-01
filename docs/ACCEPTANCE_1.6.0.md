# 1.6.0-p4 真机验收清单

本文件针对开发候选构建 `1.6.0-p4`，把新增能力（P0–P6 安全加固、P4 容量水位与策略、P3.4 开发缓存、P5 离线解释包与灰度评估、P6 完整报告、6 条黄色 allowlist）的真机检查写成可执行步骤。发布前仍需关闭三道外部/真机门：真实 DO 删除、第二台机器验收、Authenticode 代码签名。

当前候选包（改源码必须重建包并重新验收）：

- `release/CleanTool-1.6.0-p4-embed-win64.zip`
- 大小与 SHA256：待本轮重打 `--release` 包后同步（见同目录 `.zip.sha256`）

## 0. 每台机器先做的准备

1. 解压到普通目录（例如 `D:\Tools\CleanTool`），不要放 `C:\Windows`、`Program Files` 或受保护目录。
2. 校验 zip：`certutil -hashfile CleanTool-1.6.0-p4-embed-win64.zip SHA256`，必须等于 `.zip.sha256`。
3. 确认普通非管理员账户：`whoami /groups | findstr /i "S-1-16"` 不含 `High Mandatory Level`；`net session` 应拒绝访问。
4. 版本自检：
   ```
   CleanTool.bat --version     -> cleantool 1.6.0-p4
   CleanTool.bat selfcheck     -> selfcheck: OK（red=66 yellow=21 green=97 total=184 operations=6）
   ```
5. 跑证据收集脚本 `acceptance_1_6_0.cmd`（已内置在包根目录，与 `CleanTool.bat` 同级，双击运行）。它只做只读检查，不执行任何清理、不提权，输出写入 `acceptance-<计算机名>.txt`，同时生成 `acceptance-report-<计算机名>.md`（完整报告）与 `acceptance-diag-<计算机名>.json`（脱敏诊断）。

   期望看到的关键行：

   | 行 | 期望 |
   |---|---|
   | `files=… bad=0` | 包内 `SHA256SUMS.txt` 全量一致 |
   | `cleantool 1.6.0-p4` | 包内版本正确 |
   | `"entries": 6`（`p321-status`） | 黄色 allowlist 为 6 条、`enabled=true` |
   | `coverage_total=21 counts=p321_quarantine:6,p322_command:2,p324_command:3,p3_cmdlet:1,read_only_route:9` | 21 条黄规则每条都有唯一归属 |
   | `"status": "critical"/"low"/"healthy"`（`p4-watermark`） | 容量水位只读可用、`deleted_anything=false` |
   | `完整报告已写入` | 报告六节生成成功（含 `### DO 审计` 与快照 `taken_at` 时间戳） |

## A. 普通桌面 GUI 验收

1. 双击 `启动.bat`，窗口应秒开（pip/DO/P3.4 探测后台异步执行不卡界面），标题为 `C 盘清理助手 · 1.6.0-p4 · 只读扫描 / 放心区回档 / 官方维护 / 容量水位`。
2. 确认页签共 18 个（精确顺序）：风险摘要 / 清理 / 文件列表 / Top 50 / 全盘占用 / 谨慎区（只读）/ 谨慎区清理（P3.2.1）/ npm 缓存（P3.2.2）/ pip 缓存（P3.2.2）/ 隔离与回档 / 官方维护 / DO 缓存（P3.2.3）/ 容量水位（P4，第 13 页签）/ 开发缓存（P3.4，第 14 页签）/ 规则库 / 路径检查 / 边界说明 / 支持与诊断。
3. 点“重新扫描”，确认风险摘要出现、无红色“数据目录不可写”横幅、无未捕获异常。
4. 只读操作各一次：全盘占用选目录、谨慎区地图、P3.2.1 扫描、文件列表翻页；确认无文件被删除。
5. 容量水位（P4，第 13 页签）：页面显示系统盘剩余/阈值/四态，状态栏**右侧**同步显示水位；点“记录快照”应提示已记录；确认 P4 页签无任何清理/删除按钮。
6. 开发缓存（P3.4，第 14 页签）：未勾确认框时“执行”按钮必须 disabled；勾选后可点，但**不要**在真实 store 上执行（见 C）。
7. 支持与诊断：点“导出完整报告”，选 `.md`，打开确认六节齐全、快照时间非空、含 DO 审计；再点“导出 JSON”确认脱敏诊断仍可用。
8. 关闭窗口，任务管理器确认 `python.exe` 退出。

通过标准：18 页签齐全；启动无明显阻塞；扫描完成；P4 水位与状态栏右侧一致；报告六节完整；无未捕获异常；关闭干净。

## B. 真实 DO 清理：成功一次 + 取消一次

```
CleanTool.bat p323-clean --apply --confirm DELIVERY_OPTIMIZATION_CACHE --wait
```

- 第一次 UAC 点“是”：状态应为 `completed`，退出码 `0`（非 0 按失败处理）。
- 第二次 UAC 点“否”：状态应为 `cancelled`，说明为“用户取消了 UAC 提权”，且未删除任何文件。
- 两次的 `%LOCALAPPDATA%\CleanTool\p323\p323-state.json`、`%LOCALAPPDATA%\CleanTool\p323\p323.log` 与窗口截图留证。

## C. 开发缓存（P3.4）真实执行

只有装了对应工具才做；没装时 `p324-status` 返回 `STORE_NOT_AVAILABLE` 即为通过。

- pnpm（推荐用隔离 store，先证明调用链，再决定是否动真实 store）：
  ```
  set npm_config_store_dir=D:\Tools\pnpm-store-test
  CleanTool.bat p324-clean --manager pnpm --apply --confirm PNPM_STORE_PRUNE
  ```
  期望 exit 0、`deleted_anything=false`、`%LOCALAPPDATA%\CleanTool\p324\p324.log` 有记录。
- yarn：`CleanTool.bat p324-clean --manager yarn --apply --confirm YARN_CACHE_CLEAN`
- scoop：`CleanTool.bat p324-clean --manager scoop --apply --confirm SCOOP_CACHE_CLEAN`

## D. 第二台机器

把 zip 拷到另一台 Windows 10/11，解压并重复 §0 与 A；记录系统版本差异。

## E. 代码签名与验签

Embeddable 便携包内的可签名目标为所有 PE/PS1 文件（`python.exe`、`*.dll`、`*.pyd` 等）；`.bat`/`.cmd` 无法做 Authenticode 签名，由 `SHA256SUMS.txt` 保障完整性。

```
python tools/sign_release.py <解压目录> --sign --pfx <证书路径>
python tools/sign_release.py <解压目录> --out signature-report.json
```

期望 `all_signed_valid=true` 且 `sha256sums.mismatches=[]`。

## 验收记录

| 日期 | 机器 | A GUI | B DO | C pnpm | D 机器2 | E 签名 | 证据 |
|---|---|---|---|---|---|---|---|
| 2026-12-01 | 本机（开发机） | 18 页签异步启动烟雾 `GUI_SMOKE=OK`（待桌面人工点检） | 未执行（需默认 UAC 人工点击） | pnpm 隔离 store 实跑 pass；yarn/scoop 未安装 | 未做 | 未签名（验签脚本就绪） | `reports/p3-acceptance/machine-1-1.5.5.md` |
