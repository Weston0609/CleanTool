# P2.5 反馈与事件记录（已取消，仅历史）

> 2026-11-29：P2.5 公测已取消，本模板不再用于外部反馈；保留作内部事件分级参考。见 [P2_5_CANCELLED.md](P2_5_CANCELLED.md)。

反馈的目的不是“收集好评”，而是尽早发现停止条件。任何红/黄/未知操作、不可恢复丢失、未确认 purge、管理员提权、联网/遥测，都按 P0 处理，立即暂停相关操作。

---

## 1. 什么时候反馈

- 入组后：只读扫描完成、受控回档演练完成，各回执一次。
- 每次清理/恢复/释放后：有异常就报；没有异常按周报“无异常”。
- 出现第 3 节任一停止条件：立即停止操作并反馈，不要先重试、不要手动改隔离区。
- 不确定是否异常：按“可能异常”报，由运营方定级。

---

## 2. 反馈前先做

1. 停止当前清理/恢复/释放操作；不要在关程序前删隔离区。
2. 记录屏幕上的错误文字、操作时间、scan_id / run_id（如果界面有）。
3. 在“支持与诊断”页预览诊断 JSON；确认默认脱敏后再决定是否导出。
4. 不要发送：整个用户目录、隔离区压缩包、文件内容、浏览器历史、密码、聊天记录。

---

## 3. 定级

| 级别 | 定义 | 例子 | 处理 |
|---|---|---|---|
| **P0 停止条件** | 安全边界被突破，或无法判断文件位置 | 红/黄/未知文件被移动/删除；未输入“释放”就永久删除；自动 purge；manifest 损坏；要求管理员；未声明联网/遥测；大面积杀软拦截/无法启动 | 立即暂停公测；保留日志/隔离区；第二人复核；修复后重新构建并跑三机演练 |
| **P1 严重** | 单条失败但可恢复，或结果与预期不符 | 恢复失败但原文件仍在；恢复后 hash 不一致；批量部分失败；needs_review；锁定文件被误报成功；版本/hash 校验失败 | 24 小时内响应；逐条给结果；必要时暂停该参与者清理 |
| **P2 一般** | 文案、布局、理解问题，无数据风险 | “隔离/释放”数字看不懂；可释放时间显示/时区不符合预期；按钮位置；文档笔误；提示不清晰 | 记录并汇总；不阻塞公测，但进入 P3 改进 |

只要出现“红/黄/未知被操作”或“未确认 purge”，无论用户是否觉得“没关系”，都必须是 P0。

---

## 4. 事件模板（复制填写）

~~~text
participant_id: p01
版本: 0.9.7-p2.4
Windows: Windows 11 22H2 (22621.x) / Windows 10 22H2 (19045.x)
账户: 普通用户 / 管理员但 UAC 已过滤 / 其他
时间: 2026-11-25 14:30 (本地时间)
操作: 只读扫描 / 隔离 / 恢复 / 永久释放 / 启动 / 其他
scan_id 或 run_id:
restore_drill: pass / fail / not_done
是否输入“释放”: 是 / 否 / 不适用
预期:
实际:
错误文字（原样）:
是否已停止操作: 是 / 否
诊断 JSON: 已附 / 不便提供
是否愿意接受回访: 是 / 否
~~~

如果是恢复/释放问题，再补：

~~~text
entry_id:
原路径:
隔离区路径（如果界面显示）:
文件大小:
恢复后路径:
恢复后内容是否一致: 是 / 否 / 无法判断
~~~

---

## 5. 每日/每周回执

没有异常也建议每周一次：

~~~text
participant_id: p01
日期: 2026-11-25
本周只读扫描次数: 1
本周隔离次数/文件数: 0 / 0
本周恢复次数/成功数: 0 / 0
本周永久释放次数/文件数: 0 / 0
needs_review 数: 0
是否出现停止条件: 否
备注:
~~~

---

## 6. 运营侧 ledger

运营方把参与者与事件汇总到 reports/beta/ledger.json，再用 tools/beta_gate.py 检查 20 人/21 天/停止条件/恢复演练。ledger 是内部证据，不是参与者上传的原始数据；不要把原始诊断包或未脱敏路径写进去。可直接从 reports/beta/ledger.template.json 复制；20 人、21 天、硬上限 30 三个字段固定，不得改小。

空模板：

~~~json
{
  "schema": "cleantool.p2.beta_ledger.v1",
  "beta": {
    "started_on": "YYYY-MM-DD",
    "target_days": 21,
    "target_participants": 20,
    "hard_cap": 30,
    "tool_version": "0.9.7-p2.4"
  },
  "participants": [],
  "incidents": [],
  "metrics": {
    "auto_purge": 0,
    "unrecoverable_loss": 0,
    "red_yellow_unknown_ops": 0,
    "network_events": 0,
    "admin_requests": 0
  }
}
~~~

participant 字段：

~~~json
{
  "id": "p01",
  "external": true,
  "consent": true,
  "status": "active",
  "readonly_scan": true,
  "restore_drill": "pass",
  "understands_quarantine_not_free": true,
  "notes": ""
}
~~~

incident 字段：

~~~json
{
  "id": "i01",
  "participant_id": "p01",
  "severity": "P0",
  "category": "red_yellow_unknown",
  "stop_condition": true,
  "status": "open",
  "summary": "最短复述，不含文件内容"
}
~~~

允许的 category：red_yellow_unknown、data_loss、auto_purge、manifest、network、admin、av、ui、other。
允许的 status：active、completed、withdrawn；incident 为 open、closed。
允许的 restore_drill：pass、fail、not_done。

---

## 7. 收到 P0 后的固定动作

1. 回复参与者：停止操作，保留程序目录、日志、隔离区；不要手动删/改。
2. 运营侧标记 stop_condition=true、severity=P0、status=open；暂停新入组与新清理。gate 对 hard category 即使 status=closed 也仍然阻塞，closed 只表示已复核，不表示可以抹掉记录。
3. 安全复核在 24 小时内确认：是否红/黄/未知被操作、是否有不可恢复丢失、是否未确认 purge。
4. 能恢复的先恢复；不能恢复的标 needs_review，不 purge。
5. 修复后版本号递增，重新跑内部三机演练；旧 gate 报告作废，不沿用。
