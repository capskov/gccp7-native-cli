# 概算变更清单与跨单位复核

适用 0.4 系列。先核对隔离环境的 `gccp --version`、`gccp doctor` 和实际命令帮助。沿用[命令地图](agent-commands.md)的绑定、工作副本、账本和运行目录。每次都看退出码及 JSON 外层 status，遇到 blocked、输出中断或未决回执立即停下。示例分段供审核，不要串成无人值守写入脚本。

## 1　离线比较工程量表

只接受 UTF-8 CSV，可带 BOM。首行精确为 `分部,名称,规格,单位,数量,节点／说明`，分部空白沿用上一个非空分部。前四列去除首尾空白后构成唯一键。数量为非负十进制，不解析算式。每表最多 8 MiB 和一万行。行重排不影响匹配，增删、备注、数量变化分开标识。数量和说明同时变化时查看 note_changed。套管内外明确的两段米数与总数不符会标出差值，不能由程序定夺用哪个数。

~~~powershell
$sheets = @('quota-revision','--baseline','.\A.csv','--revision','.\B.csv')
gccp @sheets | Set-Content -Encoding utf8 .\diff.json
~~~

查看 data.records 的来源行、旧量、新量、差额与说明。把 data.mapping_template 整个对象单独保存成 map.json，保留两份文件摘要。每个变化项填写依据和目标，或仅保留 source 并写明 defer 的原因。示例中的目标表示同一自然量，来源和目标的单位不同时只允许显式确认件与个的一比一换用，或支持的原厂定额倍率。不要按倍率手工缩量。

~~~json
{"source":["管件","弯头","DN100","件"],"basis":"核对节点和主材规格，每件计一个","targets":[{"section":["管件安装"],"quota_code":"3-194","unit":"个","material":"示例弯头 DN100","unit_pair":["件","个"]}]}
~~~

示例为合成数据，编码仅用于演示。targets 可含多个需要同一自然量的分层子目。每个目标用完整分部名称数组、编码、单位，按需加 name、material、note 精确消歧。禁止用旧量挑选重名行、使用行号或把同一目标分配两次。注意一对多会将同一个数量完整应用到每个目标。拆分、换算、变更范围和新增套项另审。

## 2　复用已有对应关系

从观察器取本次单位工程完整预算。此前有同一基线或上一轮的修改稿恰为本次基线时，可用下列草稿替换空模板。只信任来自同一工程同一单位的已审对应表，程序检查清单摘要和预算匹配，不能独立证明图纸及工程归属。

~~~powershell
gccp native-inspect --runtime $inspector | Set-Content -Encoding utf8 .\before.json
gccp @sheets --draft-from .\previous-map.json --snapshot .\before.json |
    Set-Content -Encoding utf8 .\draft.json
~~~

只有精确身份、原量、单位、可预演条件均通过且说明没有变化的数量项才预填目标。其余检查 records 中的 blocked、unmapped、manual_review、previously_deferred。草稿不继承审批依据或暂缓决定。逐项复核后填写新的 basis 或 defer，单独保存 data.mapping_template 为 map.json。已变更说明需要先核清适用范围再决定是否映射。

## 3　预演和提交同一单位的已审改量

~~~powershell
$inputs = @('--project-id',$projectId,'--expected-sha256',$sha,'--snapshot','.\before.json')
gccp @sheets @inputs --mapping .\map.json | Set-Content -Encoding utf8 .\review.json
~~~

查看 decisions、paths、matched_targets 和 plan_available。拒绝缺少对应、旧量不符、重复或仍需另核的规则。仅明确暂缓的项目可以在复核范围后加 --allow-deferred 导出其余部分。保留源清单、对应表、审核报告和计划，计划本身不携带清单说明与暂缓决定。

~~~powershell
gccp @sheets @inputs --mapping .\map.json --emit-plan | Set-Content -Encoding utf8 .\plan.json
~~~

复核[逐步预演](quantity-workflow.md)和净变化，确认工程、当前单位、原始文件 SHA256 与窗口，保持现场不动。命令号用全新值。单批限同一预算 1 至 20 行。若只做现场预检，以下把 --audit 换成 --check-only。正式提交本身包含预检。

~~~powershell
$ctx = @('--state',$state,'--runtime-root',$runtime)
gccp quota-quantity-batch @ctx @inputs --reviewed-plan .\plan.json --command-id $batchId --audit
~~~

仅新提交成功时返回 audit。核对 verified_steps、projection_sha256 与审核报告的 plan_sha256、最终预算和 reverse_request。核验依据是最后一次独立读回。回执复查不会再次执行或产生新审计。若收到 QUANTITY_COMMITTED_AUDIT_FAILED，写入已落账，禁止重发。查 command-status、当前快照和 quota-quantity-audit。恢复须重新核对和审批，不会自动撤销。参见[中断处理](quantity-batch.md)。

## 4　单独保存

仅在获准保存整份工作副本且确认没有无关待保存修改时使用。--after-batch 要求同一账本和工程的完整预演批次、原始磁盘摘要与现场最终预算一致。它无法排除其他单位或未显示视图里存在无关改动。不能与 --price-summary 合用。

~~~powershell
$save = @('project-save','--project-id',$projectId,'--after-batch',$batchId,'--command-id',$saveId)
gccp @save @ctx --check-only
~~~

检查通过且决定保存后，单独执行 `gccp @save @ctx`。核对 native_project_save_verified、文件摘要、归档及预算。下一轮使用新摘要和新快照。自动保存或磁盘变更导致拒绝时，先查原账本与文件，不移除限制强行保存。

## 5　只读跨单位复查

若需同时核对预算、取费、价源和造价，见[概算联查](estimate-check.md)。切换前先完成待保存批次，切页可能使原批次所依赖的控件身份失效。

~~~powershell
$ro = @('read-open','--workcopy',$workcopy,'--expected-sha256',$sha,'--runtime-root',$runtime)
gccp @ro --unit-budgets .\units.json | Set-Content -Encoding utf8 .\units-before.json
~~~

units.json 为 1 至 12 条完整名称路径组成的数组，每条路径为字符串数组。复查时使用同一工作副本路径、当前已核对的磁盘摘要和上一次可信完整结果。

~~~powershell
gccp @ro --compare-units .\units-before.json | Set-Content -Encoding utf8 .\units-after.json
~~~

依次切换到各单位，停在末项。查看每个 budgets 元素的 navigation、capture、comparison。首次读或表内容不符时另取现场帧。inline_match 表示本次切换回调内全部表内容与唯一参照相符。comparison 只比较预算表，按当前行路径和列报告变化，不推断换行、重排或同一业务身份。structure_changed 需重新核对。相同预算内容、延迟刷新或来源不可信时，使用 --unit-budgets 独立重读。跨单位结果不授予写权限。
