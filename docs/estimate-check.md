# 概算总价、费用、预算与价源联查

适用 0.4 系列。这里的 gccp 指隔离安装的最新版。默认安装不变。先检查版本和 doctor。现场读取沿用现有授权宿主及工作副本。离线检查只读取指定快照和原账本。

**请先安排保存顺序。** 跨单位读取会切页，可能重建预算模型和控件。即使回到原单位、原行且所有内容一致，也不能把旧控件当作当前写入身份。已有待保存批次时，先按原步骤完成同一预算的核验和单独的 project-save --after-batch，再跨单位读。若决定先看未保存费用，原批次之后可能无法约束保存。QUANTITY_VIEW_CHANGED 时保留账本和现场，不重放写入，不移除保存条件。另行核实后再决定处理方式。

## 从当前预算核查

1. 进入已核实的单位工程预算书，保持完整“整个项目”视图。只支持一个项目下单一单项工程、1 至 7 个同级单位，原厂人材机汇总需为“所有人材机”。支持已核实的三层树、费用表 A 至 I 及单项造价分析列。其他层级、筛选或不支持的表式会拒绝。仅在本机两单位测试副本上实测。
2. 确认工程副本和摘要。以下为 PowerShell 7 示例。每次命令均检查退出码及 JSON 外层 status。变更后使用重新核对的摘要。不可在运行时并行编辑、保存或切页。
3. 依序核查预算、费用、价源、单项工程造价和原单位预算。完整读取按顺序发生，无法保证所有视图属于同一瞬间。失败时可能停在中间视图。成功回到原单位预算，不保证滚动、行列或控件身份。再次写入前获取新的现场快照和审核计划。

~~~powershell
$ro = @('read-open','--workcopy',$workcopy,'--expected-sha256',$sha,'--runtime-root',$runtime)
gccp @ro --estimate-review | Set-Content -Encoding utf8 .\baseline.json
~~~

复查同一路径的受信任工作副本时可以使用完整参照。每个视图都会实际读取。只有参照中表内容唯一、此次所有表头及行完全匹配时，才采用原生切换时一并取得的结果。其余情况独立读回。出现延迟刷新疑虑或范围变化时，重新执行完整核查。

~~~powershell
gccp @ro --recheck-estimate .\baseline.json | Set-Content -Encoding utf8 .\current.json
~~~

外层成功表示完成观察。仍需检查 review.totals_match、各单位 discrepancies、assessment.rates_match、budget_review、market_review、price_conflicts、source_variations、blank_sources 和 comparison。budget_view_recreated 标记本次始末模型或控件发生变化。write_context_reusable 始终为 false。

## 模板改编前后核查

开发主线的 `--template-review` 复用已取得的完整联查结果。先在同一授权工作副本上取得改编前的快照。改编后按上文保存与核查顺序取第二份快照，不能把原工程和另存副本直接当成同一文件比较。

~~~powershell
gccp estimate-report --template-review --snapshot .\baseline.json
gccp estimate-report --template-review --snapshot .\current.json --compare-with .\baseline.json
~~~

- `template_review.units[].main_rows` 按单位保留主材身份、原价、价源及可核对的定额引用。缺规格、缺价源、锁定或不输出等标志独立列出。预算子行不带独立规格，若同码同名同单位对应多条汇总，或数量和单价对不上，不推定归属。`exclusive_to_section[].rows` 是仅在该直接分部找到引用的带价主材汇总行号，从零开始，用于定位清理风险。不能据此判断删除后的原厂价格存储行为。
- 两份快照时，`comparison.changed_fee_codes` 比较可见费用名称、公式、基数说明、费率和属性，金额随量重算不算设置改变。没有覆盖隐藏的专业配置。`comparison.resource_counts` 按单位分别对照全部人材机，按编码、类别、名称、规格和单位匹配。比较正价及价源、锁价、输出、品牌等属性，不将数量和合价变化当作调价。新增有量缺价单列为 `added_unpriced`。原身份未见可能是改码、改名或不再显示，逐条见 `exceptions`。
- 本报告用于定位风险，不能确认旧价适用或授权删除、改价。试算总价须随附缺价与重复计价提示。使用场景见[模板处理](estimating/efficiency.md)。

## 离线追溯

~~~powershell
gccp estimate-report --snapshot .\current.json --compare-with .\baseline.json |
    Set-Content -Encoding utf8 .\review.json
$review = Get-Content .\review.json -Raw | ConvertFrom-Json -Depth 100
if ($LASTEXITCODE -eq 0 -and $review.status -eq 'ok') {
    $review.data.markdown | Set-Content -Encoding utf8 .\review.md
}
~~~

0.5 的 `estimate-report --template-review` 另列每个单位的 main_consumption。按预算主材行保留所属定额、当前含量、数量、显示单价与合价。汇总没有对应行、归属不明、含量非正、金额信息不全、显示数量乘单价按分舍入不符均单列。显示合价只合计一次，缺数时不给总和。这里的合计仅用于对照，不另加进工程造价。显示舍入差异须结合原厂精度核对。

原始含量、损耗和锁量不能从预算子行推定。对照同一预算摘要的 63 条定额，78 处主材的当前含量、数量、单价和合价与存档明细一致，但 6 处当前含量不同于原始含量。另一单位有一处含量、数量和合价均为零的主材只出现在预算里。缺少汇总记录不能推断已删除。用[复用核查](quota-reuse.md)的绑定明细继续判断。

- 可省略 --compare-with 查看单次结果。按需附加 --price-period YYYY-MM，使用项目已批准的参考月份。只标出价源中唯一明确年月与之不同的行。没有年月的询价不推定月份，空白来源单列。市场价锁定、空白来源、异价和跨期都不能直接判定错误。
- 需要核验一个已完成改量批次时，在双快照命令中加 --state 原账本目录 --batch-id 原批次号。保留原运行目录和有效账本证据。离线重新核对历史预演、意图、原生回执和末次独立读回。plan_check.receipt_verified 说明该批次历史证据成立，target_matches 表示目标预算与预演吻合，other_budget_changes 给出其他预算变化。分别判断三项，不推断所有现场变化都由批次造成。
- 没有账本时可改用 --reviewed-plan 原计划文件 --plan-snapshot 生成计划时的原始观察器快照。只重算计划并核对目标结果，不认证历史派发。旧预算摘要不能唯一匹配时拒绝。
- comparison.amounts 按直接费、主材费、设备费和 B 至 I 分解变化，排除其中项的重复加总。unexplained 和 parent_gap 显示差额。总额勾稽、费率试算、计划核对和价源复核相互独立。E 至 I 仅按支持的显示基数和费率用十进制四舍五入至分，其他公式标记为未核。
- 资源按编码、类别、名称、规格和单位精确分组。出现同键多行变化会标记 ambiguous，避免猜测行对应关系。汇总显示合价的加总与费用表 A 保持分列。补充子目有量缺价需看预算。逐条追溯定额资源构成仍用 [quota-resources](quantity-workflow.md)。
- 有未保存变化时，现场总价与磁盘概要可能不同。核对 totals_discrepancies 的 ProjectAmount 和其他分项。所有离线结果依赖可信原始文件，不能代替当前现场核验或保存授权。
- 从本地开发版 0.3.6+audit.20261213.10 起，comparison.auxiliary_budget_tables_changed 单列预算附表变化的单位路径。例如切换选区后，工料机明细会随之改变。完整视图复读仍逐表校验。预算主表、费用和人材机汇总的差异继续查看 comparison.units。
