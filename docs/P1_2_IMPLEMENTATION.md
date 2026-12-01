# P1.2 实现与验证：UI 只消费 ScanService

状态：**已实现，只读，零删除**。  
范围：Tkinter 前端改为只消费 ScanService / SQLite 索引；增加启动 last-good 缓存；不实现 P1.3 的全盘占用索引，也不实现 P1.4 的隔离/软删除。

## 1. 目标

P1.2 不是视觉升级，而是架构修正：

1. UI 不再 import scanner / catalog / engine，也不再自己拼扫描逻辑。
2. ScanService 是唯一业务入口，返回纯 dict/list，不 import tkinter。
3. 将来若加 HTTP 适配器，只做“解析参数 → 调同一方法 → 序列化 JSON”，不复制判定逻辑。
4. 保持 P0/P1.0/P1.1 的硬约束：未知永远保护、红区硬保护、全流程零删除、deleted_anything=false。

## 2. 新增与修改

### 2.1 cleantool/cache.py（新增）

启动缓存只保存摘要，不保存逐文件路径：

- scan_id、scanned_at、duration_ms；
- 四区 bytes/files/dirs、denied_dirs、coverage；
- rules_version、rules_hash、schema_version、tool_version；
- scanned_roots（规范化、排序）；
- mode（只允许 candidate）；
- complete=true 才可展示。

公开函数：

~~~python
read_cache(path, *, mode, tool_version, rules_version, rules_hash, expected_roots) -> CacheLoad
build_cache_entry(report) -> Optional[CacheEntry]
write_cache(path, entry) -> Path
default_cache_path(mode="candidate") -> Path
~~~

read_cache 是 fail-closed 的：

- 文件缺失 → missing；
- JSON 损坏、根不是对象、缺键/多键、schema 不认识、tool_version 不一致、mode 不一致、complete 不是 true、coverage 非法、scan_id 为空、duration_ms/denied_dirs 非非负整数、scanned_at 无时区、rules_version 为空、rules_hash 非字符串、by_tier 不是精确四区或值不是非负整数、totals 缺键、scanned_roots 不是非空字符串列表 → invalid，并带具体 reason；
- 规则版本/hash、扫描根变化只产生 warning，保留旧记录并明确标注；
- 扫描根不存在时追加 scanned_root_missing。

build_cache_entry 只接受 status=complete 且 mode=candidate 的扫描；取消、超时、错误一律不缓存。  
**关键语义**：CacheEntry.complete 表示“这是一次已完成扫描的完整记录”，不等于 coverage 100%。真实机器通常有 denied，coverage=partial 仍可缓存，但 UI 必须显示 partial，不能冒充完整总量。

write_cache 在同目录写临时文件，flush + fsync 后 os.replace 原子替换；失败不会留下半份缓存。

### 2.2 cleantool/service.py（扩展）

新增 ServiceError(code, message) 与 ScanService。ScanService 只返回纯数据：

| 方法 | 作用 |
|---|---|
| load_last_good() | 读取与当前规则版本匹配的 last-good 缓存 |
| start_candidate_scan(options=None) | 通过同一个 ScanCoordinator 启动只读候选扫描 |
| cancel_scan() / wait_scan(timeout) / status() | 单槽生命周期 |
| summary(scan_id=None) | 扫描结果 / 缓存 / 索引三种来源的摘要 |
| page(tier, status, offset, limit, order, scan_id, include_dirs) | 索引分页；无索引抛 ServiceError("NO_INDEX") |
| top(limit=50) | 仅当前候选索引的 Top；不是全盘占用 |
| rules(tier) / rule(id) / operations() | 规则解释 |
| reload_rules(manifest_path=None) | 热更新；扫描中返回 SCAN_IN_PROGRESS |
| classify(path) | 任意路径判定与解释 |
| describe() / events() | 只读诊断信息 |

ScanService 不 import tkinter，不提供删除、移动、隔离方法。describe()["capabilities"] 固定为：

~~~json
{"read_only": true, "delete": false, "quarantine": false, "occupancy_scan": false}
~~~

> 历史记录：P1.2 阶段 `occupancy_scan` 为 false。P1.3 接入全盘占用索引后改为 true，见 [docs/P1_3_IMPLEMENTATION.md](P1_3_IMPLEMENTATION.md)；`delete` / `quarantine` 仍为 false。

ScanCoordinator 增加 on_complete 回调；扫描完成后由 ScanService 写缓存。只有 report.status == "complete" 才替换当前结果与索引；取消/错误保留上一份完整结果。

### 2.3 cleantool/gui.py（重写）

旧 P0 GUI 的 scanner / catalog / engine 数据路径退役，Tk 只做渲染、按钮和 200ms after 轮询。

六个页签：

1. **风险摘要**：四区卡片、绿色候选大小/文件数、scan_id、规则版本/hash、coverage、denied、index 路径、warnings；点击卡片设置筛选并跳到文件列表。
2. **文件列表**：ScanService.page() 分页；等级/状态/排序/每页条数/包含目录行；详情显示路径、大小、状态、原因、规则 explain；无删除按钮。
3. **Top 50**：只显示当前候选索引中的绿色 candidate，明确标注“不是全盘占用；全盘只读索引 P1.3”。
4. **规则库**：规则列表与详情，显示 explain / why / official_route / flags。
5. **路径检查**：ScanService.classify()，未知路径明确显示“未知 ≠ 可删”。
6. **边界说明**：四区、优先级、未知保护、partial/≥、启动缓存/2 秒预算、只读零删除、P1.4 未实现。

启动行为：

1. 先 summary() 读 last-good 缓存；有缓存立即显示四区摘要和“上次扫描于 X 分钟前”。
2. 无缓存时显示“首次扫描中（已用 X 秒）”，**不显示 0 B / 0 文件**。
3. 后台自动启动 candidate 扫描；2 秒是 UI 等待预算，不是扫描正确性预算。
4. 超过 2 秒继续显示上次完整结果，横幅标“正在更新”，可取消。
5. 完成才替换；取消/超时/错误不发布半份，保留上一份完整结果。
6. 扫描失败时横幅和摘要页显示具体错误，不再永远停在“首次扫描中”。

扫描中重新加载规则会显示红字：

~~~text
规则更新已拒绝：扫描进行中，仍在使用版本 X
~~~

### 2.4 版本

cleantool/indexer.py 的 TOOL_VERSION 升为 0.4.0-p1.2。旧 P1.1 缓存因 tool_version 不一致被拒绝，符合“版本不认识就丢弃”的缓存失效顺序。

## 3. 数据流

~~~text
Tkinter (gui.py)
   │  start/cancel/status/summary/page/top/rules/classify/reload
   ▼
ScanService (service.py)          ← 纯数据，不依赖 UI
   ├─ RuleService / rules package
   ├─ ScanCoordinator（单槽）
   ├─ indexer.scan_candidates → SQLite ScanIndex
   └─ cache.read/write（只存摘要）
   ▼
P0 paths.classify（完整规则，RED > YELLOW > GREEN > UNKNOWN）
~~~

UI 不直接读文件系统，不重新扫描来过滤标签；标签过滤只查索引。

## 4. 验证

### 4.1 单元与集成测试

~~~bat
python -m unittest discover -s tests -v
~~~

结果：**72 个测试通过**（P0 33 + P1.0 14 + P1.1 12 + P1.2 13）。

P1.2 新增覆盖：

- 缓存 roundtrip、原子写、无临时文件残留；
- 缺缓存返回 missing，不伪造 0；
- 规则/hash/扫描根漂移保留并 warning；
- 20 类非法缓存表驱动拒绝；
- 只有 complete 且 candidate 的扫描可缓存；
- ScanService 扫描后 summary.source=scan、分页、Top、未知保护；
- 重启后 summary.source=cache，逐文件分页明确抛 NO_INDEX；
- 空服务不显示假的四区 0；
- service.py 不 import tkinter；
- 包内仍无删除原语。

### 4.2 GUI 冒烟

用注入的 ScanService（工作区临时索引/缓存，自定义绿色规则）跑完整 Tk 事件循环：

- 启动后自动扫描完成，summary.source=scan；
- 分页 total=2，所有行 status=candidate、deletable=false；
- Top 返回 2 行；
- _refresh_all() 无异常；
- 关闭后重启，换一个空索引目录，同一缓存：summary.source=cache，page() 返回 NO_INDEX，GUI 显示缓存摘要不崩溃。

### 4.3 真实只读扫描

2026-11-23，使用默认规则包与工作区临时索引/缓存：

~~~text
status=complete  coverage=partial  duration=13.25s
files=8694  dirs=329  bytes=1,172,762,678
candidate_files=8694  candidate_bytes=1,172,762,678
denied_files=0  denied_dirs=23  errors=0  reparse_skipped=1
deleted_anything=false
cache_status=ok
~~~

Top 3：

1. 200,802,304 B C:/Windows/Temp/Whesvc/whesvc_input_delays_trace.etl
2. 46,145,536 B C:/Users/13639/AppData/Local/Microsoft/Edge/User Data/Default/Cache/Cache_Data/data_3
3. 16,777,216 B C:/Users/13639/AppData/Local/NVIDIA/DXCache/e1efa9db72a5044d.nvph

重启后同一缓存：summary.source=cache，page() 返回 NO_INDEX。  
coverage=partial 来自权限拒绝目录，不是扫描中断；GUI 对 partial 显示“≥”。

### 4.4 缓存读取侧校验链（对应 10.7）

`cleantool/cache.py` 的 `read_cache` 已按 fail-closed 顺序实现，不是只校验写入侧：

1. 文件不存在 → `missing`，UI 不伪造 0；
2. JSON 解析失败 / 根不是对象 / 缺键或多键 → `invalid`；
3. `schema_version != CACHE_SCHEMA_VERSION` → `invalid`（不认识就丢弃）；
4. `tool_version != TOOL_VERSION` → `invalid`（扫描口径可能变化，直接丢弃）；
5. `mode != candidate` → `invalid`（候选/全盘缓存不混用）；
6. `complete is not True` → `invalid`（未完成/取消/失败不展示）；
7. `coverage not in {complete, partial}` → `invalid`；
8. `scan_id` / `duration_ms` / `denied_dirs` / `scanned_at` / `by_tier` / `totals` / `scanned_roots` 类型或结构不合法 → `invalid`；
9. `rules_version` / `rules_hash` 不一致 → 保留记录，追加 `rules_version_changed` / `rules_hash_changed` warning；
10. `scanned_roots` 不一致 → 保留记录并 warning；根路径已不存在时追加 `scanned_root_missing`。

验证记录：

- `tests/test_cache.py` 的表驱动用例覆盖缺键/多键、坏 JSON、未知 schema、tool_version 不一致、mode 不一致、complete 非 true、非法 coverage、非法 scan_id/duration/denied/scanned_at/by_tier/totals/scanned_roots 等 20 类拒绝；
- 规则版本/hash/扫描根漂移用例断言 `status="ok"` 且 warnings 包含对应项；
- 原子写用例断言写完后无 `.tmp-*` 残留，旧目标不被半份覆盖；
- P1.3 将 `TOOL_VERSION` 升为 `0.5.0-p1.3`，P1.2 的 `0.4.0-p1.2` 缓存会按第 4 条直接判 `invalid`，旧数字不会继续冒充新结果。

## 5. 边界

- P1.2 仍无删除、移动、重命名、隔离、清空回收站。
- 自动扫描只碰绿色白名单；全盘占用索引留到 P1.3。
- 缓存只是摘要，不能用来证明“全盘只有这些”；没有索引时不能分页。
- candidate 不是“现在可删”；P1.2 没有清理按钮。
- 红/黄/未知行仍 deletable=false、auto_select=false。
- 2 秒预算不改变扫描正确性；未完成不发布半份。

## 6. 交给 P1.3

P1.3 再做：

- DirRecord 目录聚合与祖先 complete=false 传播；
- 可选全盘只读占用索引（不写逐文件明细，只写目录聚合 + 有界 Top）；
- 目录树懒加载；
- Top 明确区分“候选 Top”与“全盘占用 Top”，观察型数据永远不可删除。

P1.4a 已实现同盘隔离区、manifest 与恢复（只移动，不 purge）；P1.4b 随后增加 manifest v1.1、aborted 与单条显式 purge，仍无批量/调度器。
