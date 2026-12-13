# 广联达原生桥与北京 2025 定额库

## 从图纸到现场定额

安装时自动带入北京 2025 概算子目索引，共 12,244 条，默认离线查项。如需直接使用已安装的库，传入 --library-root。

```powershell
& $gccp catalog inspect
& $gccp catalog search --code '4-102' --specialty '轨道'
& $gccp catalog search --text '钢筋格栅 竖井' --specialty '轨道'
```

搜索返回原厂子目 ID、编码、完整名称、专业和分类 ID。索引不含计量单位和消耗量。单位以软件现场回读为准，工程量规则、工作内容和系数查正式定额文件。输入资料保留设计量、暂估量和待核项，现场定额单位用于核对计价口径和显示量。普通定额 CLI 数量参数的输入单位以[数量输入](quantity-input.md)为准，不将显示量直接作为输入。

## 套项与读回

1. `gccp doctor` 检查本机版本。对当前已打开、经授权的工程运行 `gccp bind`，登记当前磁盘文件的 SHA-256，记录状态目录、工程 ID 和观察器路径。
2. `gccp native-inspect --runtime <观察器>` 读取预算树。确认目标父项、已有定额及数量，避免重复套项。
3. 用 `gccp catalog search` 按编号、名称及专业找候选。多个专业出现相同编号时，比较专业和完整名称。需要确认现场单位时，用 `quota-candidates --vendor-id` 读取匹配候选。
4. 从原厂索引取得 `vendor_id` 后，用 `quota-run --vendor-id` 一次完成现场查项、校验和套入。命令要求现场库名、编码、完整名称及专业匹配唯一，读取现场单位。图纸计量单位明确时加 `--expect-unit`，单位不同会在派发前停止。

```powershell
& $gccp quota-candidates --state $state --runtime-root $runtime `
  --project-id $projectId --vendor-id 10411
```

原厂 ID 套项示例

```powershell
& $gccp quota-run --state $state --runtime-root $runtime --inspector $inspector `
  --project-id $projectId --parent-section '顶管工程（D2000，50 m）' `
  --parent-section '02 接收井（H=7.5 m）' --selected-anchor --navigate-anchor `
  --vendor-id 10411 --expect-unit t --quantity 11.325 `
  --command-id 'rev14-receiving-rebar-lattice-4-100-20261108'
```

原厂 ID 随来源库管理，回执保留子目身份和来源文件指纹。相同参数重跑同一命令号只读原回执。历史操作可用 `command-status` 查询原账本。显式 `--db` 为自备数据库的旧脚本保留兼容，默认流程只使用原厂导出。

`quota-run` 使用完整候选、正数工程量和唯一命令号。顶层分部用业务 ID 并加 `--no-save`，二级分部用完整名称路径和 `--selected-anchor`，需要切换子分部时加 `--navigate-anchor`。回执 `native_insert_quantity_readback_verified_not_saved` 且 `save_dispatches=0` 表示 CLI 完成读回，保存由操作者或广联达安排。见[命令地图](agent-commands.md)。

## 成组查项与套后复核

适用于隔离环境的 0.4 系列。新版入口沿用原账本、运行目录和观察器。先核对当前工程、单位预算、磁盘摘要和授权范围。命令均需检查退出码和 JSON 外层 status。不要在现场同时编辑、切页。例中 ID 用来演示查项，不表示适用于具体工程。

~~~powershell
$ctx = @('--state',$state,'--runtime-root',$runtime,'--project-id',$projectId)
$raw = & $gccp quota-candidates @ctx --vendor-ids 6612 6613 6614 6618 6619 6620
if ($LASTEXITCODE -ne 0) { throw ($raw -join "`n") }
$checked = $raw | ConvertFrom-Json
if ($checked.status -ne 'ok') { throw '检查查询回执' }
$checked.data.entries
$evidence = $checked.data.candidate_evidence
~~~

一次可给 1 至 20 个不同 ID，最多 12 组搜索。只打开一次查询窗。相同编码、可合并前缀的相邻编码共享搜索。搜索框已更新时，结果表仍可能是上一组。每个目标完整编码下的所有名称和专业须与原厂索引逐项相符，目标行须唯一且有单位。结果不全、控件身份变化、预算变化或无法确认关窗时停止，不签发批查证据。大范围搜索未获完整结果时先检查原查询状态。确认已关闭后可缩小查项范围，或沿用单项查询。

按输入顺序查看每个 matched_candidate 和 review_existing_rows。已有行按编码、原名和单位匹配，包含分部、备注、原表达式、显示量、合价与主材。预算本身不能证明所属专业，也不能决定复用、改量或新增。先排除重复和用途冲突。

确需新增时，在原 `runtime-prepare` 或 `quota-run` 的单条 `--vendor-id` 命令上加 `--candidate-evidence $evidence --expect-unit $unit`。仅限随包索引、原工程和同一绑定会话。批查证据用于提取已核单位，免去为每条定额另开查询窗预查。同一条命令仍执行当前预算检查及插入前的原生实时查询、精确选行和读回。每项使用独立命令号。更换绑定、定额索引或工程后重新核查。

仅在免保存套项时可加 `--audit`。落账后复核插入前、零量插入、填量后三份回执。核对未涉及的预算行、主材含量与数量、各级合价增量和工料机对应关系。audit.budget_delta 是定额显示合价变化，项目总价另见[费用联查](estimate-check.md)。resource_review.review 单列有量缺价等提示，不能据此自行填价。复杂换算和非比例主材可能无法通过这套算术核验。

遇到 INSERT_COMMITTED_AUDIT_FAILED 表明套项已落账。保留原命令号和现场，禁止重发。可用下列只读命令核实。历史证据可在现场变化后复查，不能当作当前工程快照。未决命令按[诊断与恢复](diagnostics.md)处理。

~~~powershell
& $gccp command-status --state $state --command-id $commandId --audit-insert
~~~
