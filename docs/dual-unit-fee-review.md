# 两个同级单位的只读取费联查

北京概算 7.5000.2.4 在首个单位预算书就绪时，使用现有 `read-open --fee-transfer-review`。原有单单位结构保留。双单位要求同一工程、同一单项，完整树中只有这两个单位。此命令切换视图并尝试恢复首单位预算书，业务写入和保存派发数均须为零。切换视图可能触发软件的退出保存提示。

- `observations[0].path` 对应 `fee_capture.measures`。其余单位按 `fee_capture.sibling_measures` 中的显式路径配对。回访第二单位须先核预算与首次读取一致。
- 双单位根汇总要求“工程费用 → 单项 → 两单位”，每个单位的总额逐名与费用汇总比对，建筑、安装、设备、其他、金额五列加总逐列等于单项。单项与单位不能重复相加。缺层级、重名、错列、同总额错分配或切换进程均拒绝。
- 旧 `review.totals_match` 比较单项与工程总投资，`amount_scopes` 仅描述该步。不能单独用它判断整项结论。查看 `fee_capture.construction_numeric_match` 和 `fee_capture.investment_review.summary_numeric_match`，核对 A、B、C 和 TOTAL。其他费表、专业和业务依据需另审。保留单单位写入及验收的原限制。
- 标准测试为 `python -X utf8 -m unittest discover -s tests/application -p test_fee_capture.py`。不涉及新增原生写入命令或授权。
