# 定额复制、主材更名与核查

是否适用同一定额，先核对[专业判断](estimating/professional-decisions.md)。这是 `quota-clone`、`quota-clone-reconcile` 和 `quota-reuse-plan` 的操作说明；参数全集见[命令参数](command-reference.md)。

## 原生复制并填量

在“整个项目”预算表选中源定额父行，打开“工料机显示”。使用已有工程绑定。源行须为普通定额，有可核对的单一数字工程量；按完整分部路径、源定额编号、原厂完整名称、单位和当前主材编码定位。保持广联达选区和剪贴板不变。新名称应是经核定的实际材料名称，且每个名称在本批及目标分部内唯一。

```json
[
  {"material_name": "DN500 球墨铸铁三通", "quantity": "1"},
  {"material_name": "DN500 球墨铸铁弯头", "quantity": "2"}
]
```

将上面的材料清单按实际情况修改并存为 UTF-8 的 `variants.json`。

```powershell
& $gccp quota-clone --state $state --runtime-root $runtime --inspector $inspector `
  --project-id $projectId --parent-section '实际一级分部名称' `
  --code '3-199' --quota-name '现场回读的定额完整名称' --unit '个' `
  --material-code '现场拟更名主材的实际编码' --variants .\variants.json `
  --command-id 'pipe-fitting-clone-001'
```

嵌套分部从顶层开始逐级传 `--parent-section`。单条可用 `--material-name` 和 `--quantity` 代替 `--variants`。命令调用预算表原生「复制」和普通「粘贴」，保留子目下的主材，依次追加在同一分部的上一行下面。每批一次复制，最多 5 条。已定价或锁定数量的待更名主材需要单独处理。规格、单位、含量及其他材料沿用源定额，原厂材料库选材替换属于独立操作。广联达可能为改名主材重新编码，读回以新名称、编码、所属定额及数量为准。

写入回执中的 `clones` 记录逐条成功读回的结果，`save_dispatches=0` 表示 CLI 未派发保存。部分完成时使用同一命令号查询，人工判断待定步骤。

连续粘贴若停在“粘贴后未选中相邻副本”，可对原命令运行 `quota-clone-reconcile`。它检查最后一次粘贴前后的完整预算。回读确认该次无变化后，保留前面已核实的副本，再从源行复制剩余主材。

### 数量输入

单条和 JSON 变体的输入单位、数字限制及回读规则统一见[工程量输入与回读](quantity-input.md)。

核对源行未更改、其他行未误改、每条新增行的落点与工料机；读回新编码、实际品名、规格、用量和计价。只得到部分结果或状态未知时按[诊断与恢复](diagnostics.md)查询原命令，不盲目重发。

## 已有整份联查时先筛选需要读取的明细

0.5 开发版的 `quota-reuse-plan --estimate` 适用于已有[完整联查](estimate-check.md)和一份成组变体请求时。每次指定一个单位的完整路径，输入仍用下文的 groups.json。只有几行或已有同一预算的有效工料机扫描时，直接用原流程。需要核含量、损耗、锁量、调价、换规格或复制时保留明细检查。

~~~powershell
gccp quota-reuse-plan --estimate .\estimate.json --request .\groups.json --unit-path $projectName --unit-path $parentName --unit-path $unitName |
    Set-Content .\screen.json -Encoding utf8
if ($LASTEXITCODE) { throw '主材预筛失败' }
$result = Get-Content .\screen.json -Raw -Encoding utf8 | ConvertFrom-Json
if ($result.status -ne 'ok') { throw '未取得完整预筛结果' }
$screen = $result.data
$screen | Select-Object decisions,next_action,candidate_rows,detail_rows,skipped_selections
~~~

仅在预算主材直接归属明确、汇总唯一、数量及价格对账、规格与价源齐全、汇总行未锁定且计价、定额与目标用量吻合时记为 matched_in_estimate。它是当前存档的匹配结论。预筛没有逐行读回工料机，不证明每条明细的锁量状态。材料编码相同但规格有冲突的行不能靠备注消歧。

- review_missing_quota 要先解决缺项。空的 detail_request 不能当作全部通过。
- read_details 时保留原始清单。涉及改量、复制、缺规格、歧义或未能关联的目标保留全部同组候选。有重叠的请求也并入，逐条见 included_in_detail_request。仅当核对了单位路径、当前文件摘要与预算摘要和本次联查一致时，在下文第一、二步用新生成的 pending.json 替代 groups.json。变化后重新联查。仍须使用刚取得的现场快照、原绑定和原账本。
- review_scope_and_cost 转入范围、价源与取费核查。不导出改量，不自动复制。明细核查结果应与原清单合并复核，不能只看缩小后的请求。原来缺失的规格和价源仍须单独核对。

~~~powershell
if ($screen.next_action -ne 'read_details' -or !$screen.detail_request -or $screen.disk -ne $sha) { throw '没有可移交的当前明细请求' }
$screen.detail_request | ConvertTo-Json -Depth 32 | Set-Content .\pending.json -Encoding utf8
~~~

在同一预算摘要的历史样本中，63 条定额的 78 处主材引用与完整工料机明细按所属行、编码、类别、名称、规格、单位、用量和价格逐项对照一致，包含空规格。四个分部 11 项的原请求需检查 21 行，明确完整备注后 9 项在联查中匹配，另 2 项保留 5 行、86 条明细。省略备注仍有一项歧义，需要 7 行。另一份有三处改量的请求仍需全部 19 行。以上为存档复核的范围对比，无耗时推算。

### 合并已有的分批明细

已有与联查中该单位匹配的扫描，可在预筛命令追加 `--project-id $projectId --resources .\scanA.json --resources .\scanB.json`。只在 `--estimate` 模式接受 1 至 32 份绑定扫描。检查原工程号、预算摘要、文件摘要、进程创建时间、预算控件、模型、明细摘要及主材当前含量。重复摘要、同一行的两次明细不一致、切页重建控件或缺失身份时拒绝合并。不要自行拼扫描或去掉身份字段。

- decisions 是联查预筛结论。observed_decisions 仅统计完整覆盖了同组候选的请求。covered_rows 是已读候选数，unobserved_candidates 为没有明细的路径。部分覆盖的待查组仍保留全部同组行，保证能独立复核。
- detail_usage 区分当前和原始含量。main_usage_review 覆盖候选中的所有主材，可能包含同一定额的其他主材。数量 keep 也可能有含量差异。遇到 review_observed_details 核对差异、锁量、计价标记、规格和原清单，不能自动覆盖原值。差异不代表录入错误。
- 合并输出始终是离线复核，不能导出写入计划。需要改量时按下一节确认当前预算、完整单批证据、工程身份和预检结果。旧存档只说明当次状态。

同一单位两份历史扫描分别覆盖 21 和 19 条定额，合并请求共 30 项。只给第一份，仍需查 19 行。只给第二份，另有 5 行需查。两份均匹配时无需重复选行。复核结果为 27 项用量相同，3 项拟改量，64 处主材中有 4 处当前含量与原始含量不同。这里没有计入采集两份明细的成本，不能外推成首次读取耗时。

## 多定额复用与改量预演

0.4 系列支持从同一份“整个项目”预算和[工料机明细](quantity-workflow.md)核查多个分部、定额与主材。以下 `gccp` 指已核对版本和帮助的隔离入口。先核对工程、单位工程、当前磁盘摘要、进程和账本。沿用原绑定，`before.json` 为当前完整预算观察结果。已有匹配的明细时直接从第二步开始。

### 1. 按需读取工料机

已知目标时把下方单组示例放入 `{"groups":[...]}` 数组中，可并列多组，合计 1 至 100 个变体。已有行可以省去组内的 `source_material_code`。同组每条变体独立给出分部、材料四项和数字自然量。没有计划时，将下面的 `--reuse-request .\groups.json` 改为 `--all-ordinary`，随后起草。

~~~powershell
$context = @('--state',$state,'--runtime-root',$runtime)
$identity = @('--project-id',$projectId,'--expected-sha256',$sha)
gccp quota-resources @context @identity --snapshot .\before.json --reuse-request .\groups.json --group-size 5 |
    Set-Content -Encoding utf8 .\resources.json
~~~

同一分部里相同编号及带空格后缀的定额、换算行一起读取。不会按数量或材料预先剔除候选。超过 20 个候选时自动分批，手填 `--paths` 仍限 20 条。若请求只有缺项，没有可读候选，可用完整扫描核查。

### 2. 起草或直接核查

~~~powershell
$review = @('quota-reuse-plan','--capture','.\before.json','--resources','.\resources.json') + $identity
gccp @review --draft | Set-Content -Encoding utf8 .\draft.json
~~~

已有请求可跳过起草。检查 `data.skipped` 和 `data.request`。草稿仅纳入同编号候选中恰有一种主材编码能独立定位、且当前量可验证的普通定额。共用辅料、两种可用主材和未读全的同组行需要另核。取出 `data.request`，按已审业务资料调整 `quantity`，保存为 `groups.json`。改动分部或编号后需确认明细仍覆盖所有同组行。

~~~powershell
gccp @review --request .\groups.json | Set-Content -Encoding utf8 .\review.json
~~~

- 先核分部全路径、普通定额编号、全名和单位，再核主材编码、名称、规格和单位。主材相同的多条定额可在各自变体里给出非空的完整 `quota_note`，例如 `"quota_note":"保护套管 DN150工作管"`。同码异规、备注仍不唯一、多个变体落在同一行、锁量或不计价的主材均保留复核。旧量、行序和部分备注不参与消歧。
- `keep` 沿用，`change` 拟改量。对照 `expected` 原表达式、`quantity` 新自然量、`projected_display` 新显示量和 `current_material` 原明细。核查以原始工料机行和预算直接子行为准。旧扫描如无工程、磁盘、进程、控件及明细摘要，只能核查，不能起草或导出。
- 指定编码缺失时返回 `material_missing`。若已确认要复制后改名并由原厂决定编码，给组内唯一的 `source_material_code`，并明确写 `"material_code":null`。新名称须在该分部唯一，规格和单位沿用源主材，源行须满足现有复制限制。`clone_groups` 每组最多 5 条，仅供另审。核对源行后使用上文的 `quota-clone`，每批完成后重新取预算与明细。核查命令不复制、不派发保存。

### 3. 导出到已有批量流程

整份请求只含 `keep` 和 `change`、有 1 至 20 条改量且整表预演通过时，`plan_available=true`。存在复制候选或待核项时不导出部分计划。核查结果为 `REUSE_NO_CHANGES` 时无需改量。

~~~powershell
gccp @review --request .\groups.json --emit-plan | Set-Content -Encoding utf8 .\plan.json
if ($LASTEXITCODE -ne 0) { throw '请检查复用计划拦截原因' }
gccp quota-quantity-batch @context @identity --command-id $batchId --snapshot .\before.json --reviewed-plan .\plan.json --check-only
~~~

检查标准计划的 `request`、`steps`、`cells` 与定额合价差额。`quota_delta` 只统计定额，不代表工程总价。离线摘要核对不证明当前现场未变。原生预检会重新核实预算和目标，工料机独有的规格仍来自上次读取，如有变动需重取。实际执行、审计和回退见[批量流程](quantity-workflow.md)。切换单位、复制或编辑后不得沿用旧计划。

### 候选 .14 的验证范围

授权副本的 152 行预算中，三组 19 条管件定额共 107 行资源。每组读取最多 5 条时用了 4 次成组读取、2 次检查和 1 次恢复。起草得到 19 条变体。模拟每组首行自然量增加 1，保留 16 行、预演变更 3 行、涉及 23 个单元格，定额合价差额 330.23 元。导出的计划通过原生 3 行预检，未写量。

另用四分部的 11 个请求派生 21 条候选，双读分两批核对 487 行资源，两批各 43 和 5 次原生调用，构建记录中 SDK 摘要一致。两条同主材定额导致整批禁止导出，明确其中一条的完整备注后，沿用原明细得到 11 条保留。两次任务后预算、分部工料机汇总、选区和磁盘摘要与开始时一致。复制候选用合成数据测试，未在本轮实机粘贴。

## 旧版单行核查

`quota-reuse-plan --capture 预算.json --request 计划.json` 只读取 `native-inspect` 输出和准备好的材料计划。适合整理已有预算中可能需要保留、改量或复制的行。输出中的 `review_existing_rows` 提示应先确认同码行的主材和数量。

```json
{
  "quota": {"code": "3-199", "name": "现场回读的定额完整名称", "unit": "个"},
  "source_material_code": "现场主材编码",
  "variants": [{
    "parent_sections": ["实际一级分部名称"],
    "material_code": "已核定的材料编码",
    "material_name": "已核定的材料名称",
    "material_spec": "",
    "material_unit": "个",
    "quantity": "2"
  }]
}
```
