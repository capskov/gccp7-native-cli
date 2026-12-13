# 预算核查、工程量预演和恢复

适用 0.4 系列。以下 `gccp` 指独立候选环境的命令。先核对版本和 doctor。项目、运行目录、账本、观察器来自当前授权副本的原绑定，文件摘要来自已复核的当前 GPB7。沿用[数量限制和中断规则](quantity-batch.md)。

## 核对工料机

要求预算书和工料机显示可见。预算选区可位于具有工料机明细的定额，候选 .14 也支持带八列工料机汇总的分部。成功时恢复进入命令时的预算行列，复核预算和原明细。分部汇总只用于复核恢复，不能充当定额工料机。筛选、滚动位置及资源表光标不在恢复保证内。执行期间请保持当前单位和选区稳定。

~~~powershell
gccp native-inspect --runtime $inspector | Set-Content -Encoding utf8 .\before.json
$inputs = @('--project-id',$projectId,'--expected-sha256',$sha,'--snapshot','.\before.json')
$context = @('--state',$state,'--runtime-root',$runtime)
gccp quota-resources @context @inputs --all-ordinary --double-read |
    Set-Content -Encoding utf8 .\resources.json
~~~

- `--all-ordinary` 依预算顺序检查当前完整快照中的“定”和“换”。补充子目只统计排除条数。需要抽查时改用 `--paths .\paths.json`，值形如 `["/0/0/1","/0/2/3"]`，限 1 至 20 条互异路径。
- 已有[定额主材变体请求](quota-reuse.md)可用 `--reuse-request .\groups.json`。按完整分部和定额编号派生所有同组候选，去重后按预算顺序分批读取。缺项、换算行或近似名称的判定留给离线复核。
- 已验证的现场可将 `--double-read` 换为 `--group-size 5`。每次应用线程回调按序定位并分别读取 1 到 5 条定额，整组返回后逐条核对。检测到身份变化会停止，组内可能已发生数次选区切换。用量与价差复核要求更高或切换明细有延迟时，保留双读模式。两种选项不能同时使用大于 1 的组宽。
- 每个观察器最多 48 次原生调用。预留初读、恢复和终读三次，普通读取每批最多 45 组，双读每批 20 条。每批成功时独立恢复并核对初始预算选区。全量模式只覆盖当前完整预算视图。
- 候选 .14 起结果带有工程、磁盘、进程和预算控件身份及原始明细摘要，供[批量复用核查](quota-reuse.md)使用。相对运行目录会在生成原生桥时解析为绝对路径，避免宿主从其他工作目录寻找请求文件。
- 默认在原生选区切换回调内带回整表。双读再独立获取每一条的现场明细，核对两次所有行。两种方式均检查选中行路径、完整预算、可见直接主材、资源结构和磁盘身份。缺表、无资源、歧义或中断即停。出错时可能停在最后访问行，先重新观察选区和预算。单行定位可使用原 `quota-select`，`--column` 接受 0 到 12。
- `data.items` 保留每条定额及全部原始工料机行。`summary.groups` 按编码、类别、名称、规格和单位完全一致分组，保留使用路径与不同市场价。相同身份多价标记 price_conflict，使用者结合价源和计价口径复核。数量为各明细显示数量的十进制加总，百分比、缺单位、不可解析或不计价组不提供数量汇总。
- `summary.review` 提示非零数量零市场价、锁定、未计价及无法解析的数量或价格。结果仅用于定位核查。既不改价也不替代原厂汇总表或完整工程计价。

## 按身份生成计划

请求仍可用[原路径格式](quantity-batch.md)。也可提供完整分部名称数组、精确编码、单位、旧表达式、新自然量，选填原厂全名 name、备注 note 或直接主材全名 material。以下为合成示例。

~~~json
{"items":[{"section":["管件安装"],"quota_code":"3-194","unit":"个","material":"示例三通 DN150","expected":"1","value":"2"}]}
~~~

先按身份唯一匹配，再检查旧量。匹配多条时不会用旧量、顺序或近似文字猜选。计划在本地对快照计算，未访问现场，`live_revalidated=false`。project_id 和磁盘摘要在这个阶段只是输入声明。

~~~powershell
gccp quota-quantity-plan @inputs --request .\changes.json | Set-Content -Encoding utf8 .\plan.json
~~~

核对成功信封的 `data.request`、`steps` 和 `cells`。steps 含每步变动和整表摘要，cells 为净变化。quota_delta 只累计目标定额显示合价差额，主材与上级汇总不重复计入。该差额不能当作工程总价变化。保持完整计划 JSON，勿只截取 data 或重排列表。

~~~powershell
$planned = @('quota-quantity-batch','--command-id',$batchId,'--reviewed-plan','.\plan.json')
gccp @planned @context @inputs --check-only
~~~

确认授权、审核结果及待执行清单后，使用相同参数去掉 `--check-only` 执行。执行命令总会进行原生全批预检。计划模式还重新计算并比对整份输入，每行实测预算必须与对应预测一致。摘要检查只证明内容一致，不代替人为审批。旧版 `--request` 路径模式保留。均不主动保存。

## 中断后

1. 先用 `command-status` 查父子记录。出现 armed_unknown 时不得重发。原生受理证据充分且现场仍与原操作一致时，用原 `resource-edit-reconcile` 和原观察器核销活动子命令。父子进度同一事务更新。末行核销可完成整批，中途核销不会继续下一行。
2. 重新取现场完整快照。使用 `quota-quantity-audit --state $state --project-id $projectId --command-id $batchId --snapshot .\after.json --allow-partial`。缺失原始运行文件、尚有待决命令或预算不连续时停止。
3. `quantity_prefix_verified` 表示只验证了连续完成的前几行。remaining_request 为从未发出的剩余行，reverse_request 仅覆盖已完成部分。二者是不同选择，须重新审查现场后以新命令号执行其中一种。无法精确还原表达式时不生成反向建议。无活动子命令时旧批次保留历史进度，不续发旧命令号。
4. 完成批次仍返回 `quantity_evidence_verified`。后续保存使用原 project-save。文件自动替换时先核对归档及现场，再按[诊断](diagnostics.md)刷新绑定。
