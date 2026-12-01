# P1.3 实现与验证：DirRecord、全盘只读占用 Top 与目录树

状态：**已实现，只读，零删除**。  
范围：目录聚合完整性、可选全盘只读占用索引、目录树懒加载、旧索引保留策略、Tkinter 全盘占用页签。P1.3 仍不实现隔离区、软删除、purge 或任何用户文件删除。

## 1. 目标

P1.2 已有候选文件索引和摘要缓存，但只能回答“绿色白名单里有哪些候选”，不能回答“这台机器到底被谁占满”。P1.3 补的是观察能力，不是清理能力：

- 目录级聚合，大小用于解释占用，不用于自动删除；
- 任一子项 denied/truncated/reparse/error 沿祖先链传播，父目录不能显示精确大小；
- 全盘索引只写目录聚合与有界 Top，不写逐文件明细；
- 红色禁碰区可以出现在占用视图里，但永远 `deletable=false`，UI 必须标“禁碰区/不可删除”；
- 所有入口仍共用同一个 `ScanCoordinator` 单槽，不并发、不排队。

## 2. 数据模型

`cleantool/models.py` 新增：

- `DirRecord`：`path / parent_path / name / depth / tier / rule_id / category_id / size / files / dirs / own_bytes / own_files / own_dirs / mtime_ns`，以及完整性字段 `complete / denied_self / denied_descendants / denied_dirs / denied_files / truncated_self / truncated_descendants / error_self / error_descendants / error_dirs / error_files / is_reparse / reparse_descendants / reparse_dirs`；`deletable=False` 固定。
- `TopFile`：`path / parent_path / size / mtime_ns / tier / rule_id / category_id`；`deletable=False`、`auto_select=False` 固定。
- `OccupancyReport`：schema `cleantool.occupancy.v1`，mode `occupancy`，含 status/coverage/totals/drive/top_by_tier/index/top；`deleted_anything=False` 固定。

完整性语义与 P1.0 的 candidate 索引一致但独立：

- `status` 是扫描生命周期：complete / cancelled / timeout / partial / error；
- `coverage` 是数据完整性：只有无 denied、无 truncated、无 error、无 reparse 跳过且 status=complete 才是 complete；
- 目录自身拒绝 → `complete=false`；任一子目录不完整 → 所有祖先 `complete=false`；
- `denied_descendants / truncated_descendants / error_descendants / reparse_descendants` 逐级累加；
- `complete=false` 时 UI 只能显示 `≥`，不能显示精确大小；
- 权限拒绝只计 denied，不再同时计为工具 error。

## 3. 全盘占用索引

新增 `cleantool/occupancy.py`：

- SQLite 表 `meta`、`dirs`、`top_files`；`dirs.path_key` 唯一，按 parent/tier/size 建索引；
- `OccupancyIndex` 支持 create/readonly、批量 `add_dirs`、`add_top`、`finalize`、`tree(parent, limit)`、`top(limit)`；
- 扫描器 `scan_occupancy` 用显式目录栈做后序聚合；内存只保留当前栈与 Top 有界堆（默认 1000，UI 取 50），不攒全量目录；
- 每 500 个 `DirRecord` 批量 commit；
- 不跟随 reparse；reparse 目录记为不完整且不进入 Top；
- 红色目录可以遍历元数据做聚合，但不读内容，所有记录 `deletable=false`；
- 扫描前把工具自己的索引目录/目标索引/staging 加入排除集，避免 SQLite 统计自己；若索引目录包含扫描根则直接报错，防止越界；
- 只有 `status=complete` 才发布索引；取消/超时/异常丢弃 staging，不发布半份；
- 显式目录栈在取消/超时/limit 时执行 `_unwind`，把已进入的祖先链结算成连贯的部分结果。

## 4. 旧索引保留策略

`cleantool/index.py` 新增 `prune_index_dir(index_dir, *, keep=3, protect=(), dry_run=False)`：

- 只认两种工具自有文件名：`<scan_id>.sqlite` 与 `<scan_id>.occupancy.sqlite`，scan_id 只允许字母数字、`-`、`_`；
- 不匹配 `reports/`、用户文件、目录、symlink、`.staging-*`；
- 普通索引与占用索引各自保留最近 `keep` 份（默认 3），按 mtime 新到旧；
- `protect` 中的 scan_id 永不删除（当前候选/缓存/全盘结果）；
- 删除前校验 `path.parent.resolve() == index_dir.resolve()`、目标是普通文件、非 symlink；用 `Path.unlink`，失败记 errors 不中断；
- `dry_run` 只报告，不删。

`ScanService.__init__` 启动时调用一次，保护当前缓存 scan_id；索引目录不存在时直接短路，不产生噪声。CLI 另有显式入口 `index-prune`，便于诊断。

## 5. 服务、CLI 与 GUI

`ScanCoordinator` 仍是单槽，新增：

- `on_occupancy_complete` 回调；
- `start_occupancy_scan(options)`、`wait_occupancy(timeout)`；
- `status()` 增加 `scan_mode / last_occupancy_*`；
- candidate 与 occupancy 共用 `idle/running/cancelling`，忙碌返回 BUSY，不排队；
- 两种扫描各自保留自己的 last result，启动一种不会清空另一种的已完成结果。

`ScanService` 新增：

- `start_occupancy_scan(options=None)`、`wait_occupancy_scan()`；
- `occupancy_summary(scan_id=None)`、`occupancy_top(limit=50)`、`occupancy_tree(parent, limit=500)`；
- `prune_old_indexes(keep=3, dry_run=False)`；
- `describe()["capabilities"]["occupancy_scan"]` 改为 true；`delete/quarantine` 仍为 false；
- 无占用索引时抛 `ServiceError("NO_OCCUPANCY_INDEX")`，不返回假 0；
- 无候选索引时 `page()` / `top()` 的提示改为“上次索引已过期，点击重新扫描可查看文件列表。”

CLI 新增：

~~~bat
python main.py occupancy --root C:\ --max-seconds 420 --top 20
python main.py occupancy --root C:\ --json --out reports/occupancy.json
python main.py tree --index <scan_id>.occupancy.sqlite --parent ""
python main.py index-prune --dir %LOCALAPPDATA%\CleanTool\index --keep 3 --dry-run
~~~

GUI 新增“全盘占用索引”按钮与“全盘占用”页签：

- 按钮在候选或占用扫描进行中禁用；
- 页签顶部显示状态/覆盖/拒绝目录/重解析目录/用时；partial 时标题固定“已索引占用 Top”，大小带 `≥`；
- 左侧目录树只查单层 `tree(parent, 500)`，展开时再查，不一次加载全树；
- 右侧 Top 50 来自全局有界堆；
- 红色节点/行显示“禁碰区/不可删除”，所有占用行显示“不可删除”；
- 全盘统计完成只刷新占用页签，不覆盖候选页签结果。

## 6. 验证

### 6.1 单元与集成测试

~~~bat
python -m unittest discover -s tests -v
~~~

结果：P1.3 当时 **85 个测试通过，1 个 symlink 用例在 Windows 无权限环境跳过**；加入 P1.4a/P1.4b、双快照竞态与 P1.5 批量测试后，当前全量为 130 个测试通过（1 个 skip）。

P1.3 新增覆盖：

- `tests/test_occupancy.py`：嵌套目录 denied、文件 stat denied、reparse junction 三类夹具；断言从失败点到扫描根整条祖先链 `complete=false`、denied/truncated/reparse 逐级传播；Top 有界排序；单个超大目录在 max_files 边界立即停止；工具索引不统计自己；取消不发布索引。
- `tests/test_index_retention.py`：只删合法工具索引、每类保留 keep 份、protect 不删、dry-run 不删、非匹配文件/staging/目录不动、目录不存在时返回错误。
- `tests/test_service.py`：占用扫描 roundtrip、summary/top/tree、重启后从已发布索引读、全部记录不可删；无候选索引时 NO_INDEX 文案。
- `tests/test_schema.py`：`cleantool.occupancy.v1` JSON Schema 校验，篡改 `deletable=true` 会被拒绝。
- 既有 no-deletion 检查仍通过：包内没有 `os.remove(` / `os.unlink(` / `shutil.rmtree(` / send2trash / SHFileOperation / DeleteFileW / RemoveDirectoryW。

### 6.2 GUI 冒烟

用临时根 `volume/big.bin`（2048 B）与 `volume/sub/small.bin`（16 B）跑完整 Tk 事件循环：

- 全盘页签显示“全盘占用索引（只读）”；
- stats 为 2.02 KB / 2 文件 / 2 目录 / 拒绝 0 / 重解析 0；
- 根节点展开后只多出 1 个子目录；
- 树与 Top 的 tier/state 显示“只读观察/不可删”，所有记录 deletable=false；
- 中文显示为终端编码乱码，数据路径与数值正确。

### 6.3 真实只读全盘占用扫描

2026-11-23 在本机对 `C:\` 执行了一次真实只读扫描。命令：

~~~bat
python main.py occupancy --root C:\ --max-seconds 420 --max-files 2000000 --top 20 --index-dir _p1index/real --json --out reports/p1_3_occupancy.json
~~~

结果（scan_id=`20261123-235614-dddbe071`）：

| 项 | 值 |
|---|---|
| status / coverage | `complete` / `partial` |
| complete | false（有 denied 与 reparse，不是扫描中断） |
| 用时 | 142.765 s |
| totals.bytes | 102,276,350,587 B（约 95.3 GiB，逻辑大小） |
| totals.files / dirs | 609,632 / 115,735（含根目录） |
| denied_dirs / denied_files | 261 / 0 |
| reparse_dirs | 1,042 |
| errors / truncated / cancelled | 0 / false / false |
| index | `20261123-235614-dddbe071.occupancy.sqlite`，dir_rows=115,735，top_rows=1,000，complete=false |
| deleted_anything | false |

卷容量：total=106,583,924,736 B，used=99,688,783,872 B，free=6,895,140,864 B。totals 是目录聚合后的**逻辑文件大小**，可能因硬链接、稀疏文件、NTFS 压缩等大于卷的 allocated used；它不是可释放空间。

Top 1000 的前三条：

1. `C:\Users\13639\AppData\Local\wsl\{...}\ext4.vhdx`，1,676,673,024 B，unknown，不可删除；
2. `C:\Users\13639\.cache\huggingface\hub\...\pytorch_model.bin`，1,302,220,525 B，unknown，不可删除；
3. `C:\Windows\Installer\1016f95.msi`，687,386,624 B，red，显示“禁碰区/不可删除”。

Top 1000 的 tier 构成为 unknown 523、red 449、green 9、yellow 19。该分布只描述 Top 集合，**不是全卷四区总量**。

根对象表现符合预期：`C:\System Volume Information`、`C:\$Recycle.Bin` 以红色目录行出现，`C:\swapfile.sys`（268,435,456 B）以红色文件行进入 Top；`C:\pagefile.sys` 与 `C:\hiberfil.sys` 在本机不存在（分页文件/休眠未启用），`C:\DumpStack.log.tmp` 为 12,288 B、低于 Top 1000 门槛，均未产生 error 堆栈。ProgramData 下受保护目录同样没有产生 error；权限拒绝单独计入 denied（261 个目录），errors 保持 0。报告中的 `errors` 数组是截断后的 50 条诊断消息，不是错误计数。

目录树抽查：

- `tree(parent="C:\")` 返回 1 条根记录：`≥ 95.3 GB [unknown] C:\`，files=609,632，dirs=115,734，不可删除；
- `tree(parent="C:\Windows")` 中 WinSxS=12.4 GB、System32=≥11.1 GB、assembly=1.44 GB、Installer=1.17 GB，均标 `[red]` 与“禁碰区/不可删除”；
- `tree(parent="C:\Users\13639\AppData\Local")` 只返回单层 121 条中的前 5 条，truncated=true，未一次加载全树。

`reports/p1_3_occupancy.json` 已用 `schemas/occupancy.v1.schema.json` 校验通过；`deleted_anything` 为 false，Top 所有记录 `deletable=false`、`auto_select=false`。

本次没有验证 `C:\Windows\SystemTemp` 的拒绝行为（当前会话对此目录无权限，P0 已记录），也没有在管理员上下文重跑；P1.3 不请求管理员权限。

## 7. 边界

- P1.3 零删除：不删除、不移动、不重命名任何用户文件；`deleted_anything=false`。
- 全盘索引是占用观察，不是清理候选；红色目录出现在 Top 中不代表可删。
- 只写工具自己的 SQLite 索引；旧索引保留策略只删工具自有、名称合法、位于索引目录内的文件。
- 不读文件内容，只读元数据；不请求管理员权限。
- coverage=partial 时不承诺“全盘实际占用”，只承诺“已索引部分的下限（≥）”。
- 目录树只返回单层子目录聚合，不承诺任意目录展开文件明细。
- MFT 直读、NTFS 压缩、隔离区、恢复、purge 均未实现。

## 8. 交给 P1.4

P1.4a 实现同盘隔离区、manifest 与恢复（只移动）；P1.4b 增加 manifest v1.1、aborted 与单条显式 purge。P1.3 的 `DirRecord` 与完整 Top 只用于观察，不作为删除依据。
