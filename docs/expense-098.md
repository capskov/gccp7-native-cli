# E098 项目根建设其他费试验

0.6.1.dev5 私有候选，沿用 gccp 入口与原生桥的 fee-rate-edit。未部署到正式安装。传输以无缩进 UTF-8 交付完整请求，发送前按字节执行与原生侧相同的 48,384 字节上限。存档证据仍保留缩进。

## 覆盖边界

本轮仅验证北京 2025 双单位、无设备购置费或预备费、项目根 102 行的原模板。四项为 J1、J2、J5、L1，均已选择、费率栏为 0、过程为 (建筑安装工程费+设备购置费)*100%。只允许在带有“测试版”后缀、摘要匹配的合法独立副本上，依据明确的四项 off 决策逐项取消计算。不改变公式、数值或其他选项。不支持新增明细、启用、固定金额或改费率，不授予正式造价审批。绝不由费率栏推导是否计取。

1. 先核已审的 LiteCost/migration-plan/1、同源已保存档、跨进程 read-open --fee-transfer-review 回执、操作者授权。对新测试副本按原流程绑定，定位根节点、建设其他费，核对项目和所有行。不能用来源不明的 JSON 获取写授权。
2. 使用原 fee-rate-edit 命令及 --state、--runtime-root、--project-id、--command-id、--trial-sha256。--unit-path 在本模式必须只传一次项目根名。--trial-expense-review 指向同源原存档的已验证组合回执，--trial-expense-plan 指向已复核的原始迁移计划。指定 --code、--name、--formula JAGCF+SBGZF、--expected true、--value false。先 --check-only，检查 editable=true、role 布尔值、已取消项集合和零派发。任一不符停止。执行时用单独唯一命令号，原生派发前再次核对。不得盲重试。
3. 每次派发一次原模型布尔编辑，复核全部行。被取消项仍保留金额，只有原选择和祖先汇总变化。预检和编辑独立，费用和保存独立。回预算页校验 project-save --check-only 后才保存。核实原回执及终档，关闭试件，用新进程和 read-open --fee-transfer-review 独立校核。
4. command-status --audit-expense ORIGINAL SUMMARY DETAIL 只用于本轮旧版“Project expense did not recalculate”误判。要求原状态、命令号、前置证据、原始四个 IPC、唯一派发标记、同会话后续概算汇总及建设其他费只读证据。未保存时仅允许 ProjectAmount 仍是前档值。核验后只更新原账本，保存另行处理。不处理其他未知结果，不触发任何工程写入。
