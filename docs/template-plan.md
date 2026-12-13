# 整份概算的目标清单与分批执行

0.4 系列 的 `template-plan` 在本地读取[概算联查](estimate-check.md)快照，不连接广联达，不启动编译，不删除、不改量、不保存。目标清单描述最终想看到的内容。所有单位先一起检查，再按每单位改量、补套的顺序组织批次。清单顺序在同类操作内部保留。

## 一次读全

在已授权工作副本取得完整联查快照，保留原文件回退点、原账本和运行目录。这里的 `gccp` 指开发版。以下 PowerShell 7 示例先检查进程退出码，使用结果前还须核对 JSON 状态、目标范围与待核项。

~~~powershell
gccp template-plan --estimate .\before.json --draft | Set-Content .\draft.json -Encoding utf8
if ($LASTEXITCODE) { throw '起草失败' }
$draft = Get-Content .\draft.json -Raw -Encoding utf8 | ConvertFrom-Json
$draft.data.skipped
$draft.data.request | ConvertTo-Json -Depth 32 | Set-Content .\targets.json -Encoding utf8
~~~

草稿从全部单位提取可唯一识别的普通定额。补充子目、换算行、非数字表达式、不能唯一定位的行等列在 skipped。空白占位行不作为定额。以项目资料修订目标清单，可以直接复用已有改量计划的业务身份项和分部套项的输入项。合成示例为

~~~json
{
  "units": [{
    "unit": ["工程", "单项", "管网"],
    "items": [
      {"section":["安装"],"quota_code":"3-194","name":"现场的原厂全名","unit":"个","note":"三通","expected":"1","value":"2"},
      {"section":["井室"],"vendor_id":6620,"expect_unit":"个","quantity":"1","item_label":"井室连接管件"}
    ]
  }]
}
~~~

- 每单位至多 500 项，单位全路径唯一。已有项必填完整分部、定额号、原厂全名、单位和目标自然量 value。可给完整备注 note、旧表达式 expected、主材 material 数组（编码、名称、规格、单位）。仅在汇总和预算可唯一关联时使用材料。数量不参与身份消歧。已经达到目标时列为 keep。旧量另有变化则停止。没有匹配行的已有项不会自行借套。
- 补套目标须给出已核定的原厂 ID、单位、自然量和用途。按随包索引解析，现场仍需校验候选。已存在同分部、同编号和同用途行时核对原厂名称、单位和数量，避免同一目标重复插入。不能靠用途文字推断施工适用性或实际主材规格。
- 默认只改清单指定内容。可在单位对象上增加 `"complete_sections":[["安装"]]`，声明该分部**直接子目**的完整目标范围。未列出的旧行进入 review_only_surplus，禁止导出，需另核。不会递归推断下级分部或其他单位也应清理。空清单只能配合明确的完整分部范围做对照。

## 统一规划

~~~powershell
$inputArgs = @('template-plan','--estimate','.\before.json','--request','.\targets.json')
gccp @inputArgs | Set-Content .\plan.json -Encoding utf8
if ($LASTEXITCODE) { throw '规划失败' }
$plan = (Get-Content .\plan.json -Raw -Encoding utf8 | ConvertFrom-Json).data
$plan.status
$plan.guidance
$plan.next_step
~~~

先读 guidance。action 为 resolve_blockers 时按单位核查 blockers。ambiguous_unit_budget 表示当前单位预算与另一单位内容相同，观察器快照无法唯一指认，省略另一个单位的目标也不能消歧。review_batch 只推荐目前能交给 CLI 核验的 edit_and_append 路线，仍要审核首批。review_scope_and_cost 转到范围和造价复核。

omitted_unit_count 是未提需求的单位数。unclaimed_rows_in_selected_units 是所选单位中未唯一判为 keep 或 change 的原子目数，含未请求、跳过和冲突的行。它不等于应删除的数量。保留原草稿的 skipped 便于追查。

检查各单位 decisions、blockers、routes 和 by_section。全局有一项未解决时，状态为 review_required，没有 next_step。targets_already_met 只说明请求中的工程量和用途已满足，仍要核对 skipped、缺价、费用和实际交付范围。

四种路线按相同的目标内容比较。默认保留未列明的行，重套时也将它们计入重建工作量。每修改、补套、临删、清理一条子目各计一次。row_operations 不含查价、选材、人工判断和原生往返，不能换算成时间。临删后重套的统计含最后清理原行。单位内的批次数按跨分部合并算，不能把每个分部的批次直接相加。priced_main_rows_to_recheck 为全部引用都落在拟清理范围中的带价主材汇总行号，结合 [模板价格核查](estimate-check.md)使用。

可交给现有执行命令的范围是改量和补套。重建路线仅作模拟。目前没有整批临删与恢复保证，清空后也可能缺少批量套项需要的非空末行。原价是否随最后一处引用消失仍需对照。涉及删旧的路线不生成写入命令。

## 用现有 CLI 执行一批

审核所有单位的需求及预演结果。plan_sha256 覆盖清单、索引、单位预算、取费表、价格表和计划。只处理 next_step 指定的首批。不要把后续批次的预演当成已核实的现场。换页可能重建预算控件，执行前重新核对文件、进程、当前单位、账本及未决命令。

1. **已有行改量**。每批最多 20 条。当前观察器完整快照须唯一匹配首批单位的预算，进程、磁盘和计划摘要均须一致。导出的完整信封交给原 [quota-quantity-batch --reviewed-plan](quantity-workflow.md)，先预检。历史快照只能用于离线复核。

~~~powershell
gccp @inputArgs --emit-plan --snapshot .\fresh.json --project-id $projectId --expected-sha256 $sha --review-sha256 $reviewedSha |
    Set-Content .\quantity.json -Encoding utf8
~~~

2. **新增定额**。每批最多 5 条。用同样的首批、计划摘要、进程和预算核对规则导出当前补套输入。不得直接复制后续预演。离线导出只透传工程号，不能证明实际绑定、现场候选或当前视图仍有效。

~~~powershell
gccp @inputArgs --emit-section-items --snapshot .\fresh.json --project-id $projectId --expected-sha256 $sha --review-sha256 $reviewedSha |
    Set-Content .\section.json -Encoding utf8
if ($LASTEXITCODE) { throw '补套导出失败' }
$export = Get-Content .\section.json -Raw -Encoding utf8 | ConvertFrom-Json
if ($export.status -ne 'ok' -or !$export.data.section_items) { throw '缺少首批清单' }
$export.data.vendor_ids
ConvertTo-Json -InputObject @($export.data.section_items) -Depth 16 | Set-Content .\items.json -Encoding utf8
~~~

用 vendor_ids 去重查实机候选。核对单位工程、专业、计量单位和用途，把 items.json 交给[跨分部套项](section-run.md)的 runtime-prepare。即使只有一条也保留数组。另审现场生成的计划摘要，不能用离线摘要代替。

## 核对结果后推进

遵循原命令的保存顺序，再取完整的结果快照。结果待定只查原命令，绝不重发。首批已完整核验后，保持原输入，关联该批命令号。

~~~powershell
gccp @inputArgs --review-sha256 $reviewedSha --state $state --after-command $batchId --after-estimate .\after.json |
    Set-Content .\verified.json -Encoding utf8
~~~

核验会比对原账本、操作顺序、目标整表、其他单位预算、可见费用设置、原有资源价格和价源，以及工程差额。核验通过后才返回 remaining。先看顶层 next_action，先解决阻塞，再复核 resource_review_required。出现 review_resources 时查清资源差异，不根据 remaining 的数量状态直接结案。缺价或无法加总的百分比资源仍见 resource_flags 与 unverified_resources。下一轮用 after.json 作新的 --estimate，沿用同一目标清单，核对 remaining.plan_sha256。仍需新的现场上下文和命令号。该过程不具备跨批事务回滚能力。

## 存档验证

两单位快照中提取 120 个草稿目标，单列 9 个非普通子目和 5 个非数字量。把六分部改量与两条补套组合成模拟请求，涉及 67 条旧子目。四条路线的逻辑行操作量分别为 8、136、203、136。重套需重新核实 52 行带价主材。样本只改变少数旧行，不能据此推断高差异模板的最快路线。

用两次独立的历史实机记录核验。六条改量投影与原完整预算结果摘要一致，原回执通过后仅余两条补套，颠倒顺序会被拒绝。另一份两条补套记录通过后无须再次插入，保留两处零价提示和一项百分比资源待核。没有在本轮实机串行写入这八项。
