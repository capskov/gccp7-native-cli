# 只读会话与离线核验

使用前核对候选的 `--version` 和 `doctor`。下文的 `gccp` 指向独立候选环境。保留原安装、账本和运行目录。

## 复用一次编译核对多轮概算

在 `read-open --session` 的同一个标准输入流逐行发送 UTF-8 JSON。每轮等回执后再决定下一步。

~~~json
{"id":"before","op":"estimate"}
{"id":"items","op":"query","base":"before","unit_path":["工程","单项","单位甲"],"code":"3-199"}
{"id":"after","op":"estimate","base":"before"}
~~~

从完整单位预算书开始。首份和最近一份联查保留在内存中，见 `retained_estimates`。指定 `base` 再次联查时仍逐页核对现场，`comparison.amounts` 分解费用变化，`price_targets` 列出缺价行和主材用途。精确单位查询读取指定快照，不切页。联查会使旧的单视图查询引用失效。将单条成功的 estimate 响应原样保存即可供 `estimate-report`、`price-plan --estimate` 或新会话外的 `--recheck-estimate` 使用。

不要在待保存批次中切页。只读会话不发业务命令，不能作为写入上下文。每次联查最多需要 6 × 单位数 + 5 次原厂请求，含恢复预算表。检查 `calls_remaining`，单桥上限 48 次。磁盘或宿主身份变化时停止，重新核对后建立新会话。

## 让一次打开服务多次读取

仅需查看已绑定工程一次时，可继续用 `native-inspect`。需要连续核查、按下一步结果决定读什么时，使用 `read-open --session`。要求原软件正常授权运行，工程窗口和目标视图可用。没有网络端口，无需启动常驻服务。命令只接收标准输入。以下示例用 PowerShell 7 和已核对的文件路径、文件 SHA256 与运行目录。

~~~powershell
$OutputEncoding = [Text.UTF8Encoding]::new($false)
@(
  '{"id":"a","op":"inspect"}'
  '{"id":"b","op":"query","base":"a","code":"3-101"}'
  '{"id":"c","op":"query","base":"a","path":"/0/0/1"}'
  '{"id":"d","op":"changes","base":"a"}'
) | gccp read-open --workcopy $workcopy --expected-sha256 $sha --runtime-root $runtime --session
~~~

交互调用方可以逐行写入、刷新、读取一行响应后再决定下一条。输入结束即退出。每行一个 UTF-8 JSON 对象。响应格式为 `gccp.read-session.v1`，检查 `id`、`status`、`data` 和 `error`。只接受 `ok`。出错返回 `blocked` 并退出 2，已完成的帧保留。解析或初始化失败时 id 可为空。操作系统管道中断时应按未知结果处理。

| 操作 | 输入 | 结果与范围 |
| --- | --- | --- |
| inspect | id、op | 重新读取当前视图，完整表在 data.capture.tables。刷新基准 |
| unit-budget | 另给 unit_path，例如 `["工程","单项","单位"]` | 使用现有只读导航，可能改变选区。逐级核对树和预算表后刷新基准 |
| estimate | 可选 base | 联查所有单位。若指定首份或最近一份联查的 id，还会核算变化 |
| query | base 及 code 或 path，二选一 | 指定 unit_path 时查询保留的联查，否则只查最近单视图快照。精确编号返回所有命中，路径返回本行及后代。不会接触软件或复核磁盘 |
| changes | base | 再次现场读取，返回预算按路径、列号、表头、前后值列出的差异，刷新基准。只比较预算表 |

单视图的 base 必须指向本会话最近的单视图现场响应 id，estimate 后需重新 inspect。query 不更新基准。只有 `data.source=live` 表示本次访问过软件。changes 遇到树选中路径、模型、控件、列或行路径序列变化即停止。路径只在当前视图内有效，同路径替换会表现为单元格变化，不能据此推断业务对象身份。切换单位后重新 inspect。

每条现场请求前后核对窗口、进程创建时间、文件标识、磁盘摘要和组件指纹。上限为 96 行、每行含换行 16384 字节、48 次原生调用。单位导航预留 4 次。id 使用 1 到 64 位英数字、点、下划线或连字符，不可重复。自初始化起超过十分钟后收到下一条请求会拒绝，等待输入期间不会自行退出。调用方应及时关闭输入。

## 核对批次和恢复建议

保留独立 `native-inspect` 输出或单条完整的 inspect、unit-budget 成功帧，勿用整份多行记录、query 或 changes 代替。批量操作仍须有独立的已核准绑定、原账本、磁盘摘要和完整请求，见[批量改量](quantity-batch.md)。

~~~powershell
$report = gccp quota-quantity-audit --state $state --project-id $projectId --command-id $batchId --snapshot $after | ConvertFrom-Json -Depth 90
if ($LASTEXITCODE -ne 0 -or $report.data.status -ne 'quantity_evidence_verified') { throw '核验未通过' }
$report.data.reverse_request
~~~

该命令用只读 SQLite 事务校验父子命令、原生意图与回执、逐步证据哈希、连续预算、量价联动和最终快照。必须保留原 runtime 及证据。没有现场读取，故 `live_revalidated=false`。旧表达式无法精确按原字面形式恢复时，reverse_request 为空。中断批次按[诊断与恢复](diagnostics.md)处理。

需要恢复时，先人工核对反向清单、目标路径和原值，将非空 reverse_request 单独保存为 JSON。重新取得现场整表，以当前已核对的文件摘要和全新命令号走原批量入口的 `--check-only` 和授权执行。恢复后独立读取，并将预算摘要与第一次审计的 reviewed_sha256 比对。保存单独处理。不得覆盖工作中的工程文件或重放待核销命令。
