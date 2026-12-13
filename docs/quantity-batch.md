# 同一预算批量改量

适用于已核对的同一单位工程预算，1 至 20 行已有数字工程量。首先确认 `gccp --version` 和 `gccp doctor` 实际指向隔离环境中的 0.4 系列，沿用 [bind](agent-commands.md) 的项目号、观察器、账本和运行目录。旧版默认安装没有该入口。

候选六至八增加[清单差异、草稿复用、随批核验与保存约束](estimate-workflow.md)。

候选四增加[按业务身份预演、工料机成批核查和中断恢复](quantity-workflow.md)。

候选三也接受[只读会话](read-session.md)的完整现场帧。每行在同一次业务回调中读取预算，最后另做一次独立读取。整批完成后可用 `quota-quantity-audit` 对照原始证据生成恢复建议。

## 准备

在授权测试副本中确认预算书、单位工程及分部。取完整观察器输出，保留外层状态和 data 字段。

```powershell
gccp native-inspect --runtime $inspector | Set-Content -Encoding utf8 .\before.json
```

逐行审核路径、类别、编号、名称、单位、备注、旧表达式和主材。以下为合成的 `changes.json`，编号和路径需换成本次实际快照中的值。所有数值写成字符串。按[数量规则](quantity-input.md)填自然量。例如 100m2 定额的 105 平方米填 `"105"`。

```json
{
  "items": [
    {"path": "/0/0/1", "quota_code": "3-101", "expected": "1", "value": "2"},
    {"path": "/0/0/2", "quota_code": "3-101", "expected": "3", "value": "5"}
  ]
}
```

- `expected` 精确对应原工程量表达式。每条路径只能出现一次。父级须为分部，类别须为“定”或“换”。旧值和新值均为正的数字字面量，最多四位小数，数值必须变化。
- 适用范围限于可由显示量、单价复核合价的行，直接主材数量能按父数量乘含量复核，上级金额随定额合价等额增减。遇到复杂费率、非比例主材、清空明细提示、未支持倍率或显示精度问题即停止。批量入口不处理公式、零量、空表达式、补充子目和主材含量修改。
- `--expected-sha256` 传当前绑定已核对的 GPB7 摘要。自动保存后先按[诊断](diagnostics.md)核对并刷新原绑定。不得自动采纳未审核的文件摘要。

## 预检和执行

下列变量来自已核对的绑定和本批审批。命令号不超过 92 个字符。使用唯一命令号，预检不会占用命令号。

```powershell
$params = @('quota-quantity-batch','--state',$state,'--runtime-root',$runtime,
            '--project-id',$projectId,'--command-id',$batchId,'--expected-sha256',$sha,
            '--snapshot','.\before.json','--request','.\changes.json')
gccp @params --check-only
```

确认 `checked`、行数及零业务派发。经审核后在相同现场执行以下命令。不要并行编辑、保存或切换单位。

```powershell
gccp @params
gccp command-status --state $state --command-id $batchId
```

命令首先检查整份已审预算与当前窗口、进程、表模型和预算行是否一致。原生侧一次预检所有目标，执行时每行再次检查。只有当前行、主材、上级金额、无关行和磁盘身份核验通过，才继续下一行。回执 `native_quantity_batch_verified_not_saved` 表示全部读回，`verified` 按行给出子命令号、前后量值、合价、证据和耗时。仍须独立复核预算，保存用单独的 `project-save`。

## 中断

**已核验的行会保留。** 中断时不自动撤销，也不自动继续。父命令号后缀 `.q01`、`.q02` 等为各子命令。使用父回执记录的子命令号，避免推测。

1. 查 `command-status` 的父命令及活动子命令。未开始的行标为 `not_started`。同号同请求完整成功后再次调用只返回历史回执，`new_business_dispatches` 为零，不能用作当前现场快照。
2. 已有原生受理回执但核验中断时，用 `resource-edit-reconcile --state <原账本> --command-id <子命令号> --inspector <原观察器>` 只读核对。缺失或冲突证据保留待核。若现场是原工程量明细清空确认，按原子命令及[诊断指南](diagnostics.md)处理，勿选择清空。
3. 重新取快照，逐项审定未完成部分后使用新命令号。需要恢复已完成行时，先核对最新实值和初始备份，再用新审核清单将实值改回，最后比较完整预算。
