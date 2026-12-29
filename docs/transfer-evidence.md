# 北京 2025 概算的转移核查

## 先识别金额层级

`read-open --estimate-review` 原字段不变。兼容旧回执的 `review.project_amount` 取自所选单位的父级造价分析，不能直接认作建设项目总投资。新增 `amount_scopes` 指明父路径、父级建安费和归档投资。差额为归档投资减父级建安费。在未查根节点时，其他单项工程和其他费用都可能形成差额。旧 `totals_match` 不放宽，金额恰巧相同也不等于有根节点证据。

在合法授权独立试件上使用同一工作副本、运行目录和指纹。依次采集完整单位联查和该单位措施项目，再以 `read-open --unit-path 根名称` 选中根节点，用 `read-open --tab 概算汇总` 读取。后者返回原始表和附加的 `investment_review`。仅识别已知的北京概算表头、树、费用表达式和七个代码。非零设备、非零基本预备费和未知布局须单独核验。此功能不写入或自动切换其他页面。汇总页数值通过不证明其他费用的每条明细、费率来源或审批。

## 离线串联保存和重开

在独立研发环境提供匹配的 LiteCost 包与当前仓库 src。下列入口只消费已经存在的原生回执，不启动原厂，不重放任何指令。路径参数依次为保存后的 GPB7、保存成功回执、重开的联查、重开的措施、原回执 ipc_records 按顺序列出的三个原文件。可在末尾追加 `--root 概算汇总.json`。使用原始文件名，不按历史绝对路径去读取其他内容。

```text
python -m gccp_foundation.application.native_transfer_evidence final.GPB7 saved.json review.json measures.json CHECK.result.json SAVE.result.json INSPECT.result.json
```

限单单位、唯一编码、不含主材和设备的已知试件布局。多单位、同码多父项、额外表式、未知保存结果都不做自动推断。要求三条回执同进程同命令、派发序列 0/1/0，重开进程创建时间更新，保存前后与重开预算表一致。措施按 16 列验证。当前北京绿色分组的五条显示汇总与磁盘明细分开处理。无根节点时 `root_observed=false`，仅能给出档内费用解释。核对结果不作为写入许可，不保证输入证据的签发真实性，请与私有归档指纹配套。

`handoff-preflight --source` 对 lcwork 同时核投资方案和绿色模型。试算中的人工加机具基数、措施金额、B/C/D 分组及未确认状态必须成立。加 --project-scope 后，项目方案状态见 `project_scope`，缺失方案与显式空方案不同。概算措施建行及项目级其他费写入尚无本 CLI 已验入口。
