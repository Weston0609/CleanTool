# P2.5 公测取消记录

日期：2026-11-29  
状态：**已取消，不再招募、不再分发公测包。**  
决策：用户选择方案 A，只把 P0–P3.1 封为 v1.0；P3.2/P4 留到 v1.1/v1.2。

## 取消范围

1. 不启动 20 人 / 21 天外部公测。
2. 不向外部参与者发放 0.9.7-p2.4 候选包，也不把该包称为“公测包”。
3. 1.0.0 发布包不包含任何演练/测试工具：DRILL.md、run-drill.bat、verify-drills.bat、beta-kit 五个文件、tools/run_drill.py、tools/verify_drills.py、tools/machine_label.py、cleantool/test_helper.py、reports/。
4. 源码仓库保留自动化测试和测试工具，用于回归；它们不再随发布包分发。
5. 不伪造 3/3 gate，不把 machine-1 的内部验证写成外部公测，不删除已有证据。

## 已有证据如何称呼

- 0.9.7-p2.4 的三机演练 gate 记录为 **1/3**，只完成 machine-1；machine-4/machine-5 未提交同一版本的通过报告。
- 0.9.7 及更早的 drill 报告只作内部测试证据，不作为“公测通过”证据。
- 1.0.0 的验证只写“内部验证”，机器数量按实际填写。

## 1.0.0 的替代验证

1. 全量自动化测试与 selfcheck。
2. 发布包由包外工具做 smoke，断言包内没有测试工具、资源 fail-closed 仍生效、rules_hash 未变、P2 可清理集为 enabled。
3. 标准用户与自定义 %TEMP% 启动检查。
4. 合成文件的“隔离 → 回档 → 到期 → 显式释放”闭环；不碰真实用户文件。
5. machine-1 真机 DISM 成功一次、UAC 取消一次。
6. 如果 machine-4/machine-5 仍可联系，使用同一 1.0.0 包各跑一次隔离/回档闭环；只算内部验证，不改变“未做外部公测”的披露。

## 相关文件

- [P2_5_BETA_PLAN.md](P2_5_BETA_PLAN.md)（冻结，仅历史）
- [P2_5_BETA_GUIDE.md](P2_5_BETA_GUIDE.md)（冻结，仅历史）
- [P2_5_ONBOARDING.md](P2_5_ONBOARDING.md)（冻结，仅历史）
- [P2_5_INVITE_KIT.md](P2_5_INVITE_KIT.md)（冻结，仅历史）
- [P2_5_FEEDBACK.md](P2_5_FEEDBACK.md)（冻结，仅历史）
