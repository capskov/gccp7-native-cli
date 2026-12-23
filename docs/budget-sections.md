# 建立一级、二级预算分部并套定额

预算分部是预算书里的“部”行。

### 0.5.2.dev1 空概算建第一个分部

先核实 GPB7 副本、单位工程树完整路径和当前预算模型。仅允许预算书为“整个项目”与一条零金额空白定额的情况。不同单位可能复用同一模型标识，须同时核对工程树路径。用当前观察器的 model_id_session_only 作为 $model，$base 沿用当前项目绑定，$newId 为单次操作号。

~~~powershell
$first = @('--path','/0','--expected','整个项目','--first-section-model',$model,
           '--first-unit-path',$projectTitle,'--first-unit-path',$singleTitle,
           '--first-unit-path',$unitTitle,'--command-id',$newId)
gccp section-insert @base @first --check-only
# 核对目标单位和空行后再执行
gccp section-insert @base @first
~~~

核对新分部及空行所在位置，再用 section-rename 命名。继续创建下一级且要移入现有空行时，使用 --child --wrap-existing。首条定额用单条模式，不走批量套项。

## 在预算书中用 CLI 建分部

用 `native-inspect` 找到一个已命名的一级分部，记录其行路径和完整名称。以下 PowerShell 命令使用当前绑定返回的值。

~~~powershell
$base = @('--state', $state, '--runtime-root', $runtimeRoot, '--project-id', $projectId)
$anchor = @('--path', $anchorPath, '--expected', $anchorName)
& $gccp section-insert @base @anchor --command-id 'section-create-001' --check-only
& $gccp section-insert @base @anchor --command-id 'section-create-001'
& $gccp section-rename @base --path $newPath --expected '' --value $newName --command-id 'section-name-001'
~~~

若回执为 `NEEDS_RECONCILIATION`，不要再插入。在同一工程、同一单位预算书恢复“整个项目”视图，然后用原账本和原命令号执行 `section-insert-reconcile --state <原账本> --command-id <原命令号>`。它只核对原始派发和完整预算变化，不重新派发；成功后才可按返回的 `target_path` 命名。若整个预算有额外差异或原进程已变化，仍待核，不能强行继续。

`$newPath` 取自插入回执的 `target_path`。插入一级分部调用原厂 InsertTitle。需要把新分部建在锚点下时，在两条插入命令后加 `--child`，调用 InsertSubTitle。 对已有直接定额的一级分部，原厂会把既有定额包入首个子分部。明确要这样重排时再加 --wrap-existing。对新建且完全空白的一级分部，可用其路径和名称运行 `section-insert --quota-anchor`，再通过 CLI 套首条定额。每次派发后回读实际层级和名称。

## 用 CLI 套进分部

先核对广联达当前库中的真实定额候选。下面以 6-12 为例，编号和专业最终以设计内容及现场候选为准。

~~~powershell
$base = @('--state', $state, '--runtime-root', $runtimeRoot, '--project-id', $projectId)
& $gccp quota-candidates @base --code '6-12'
~~~

在目标分部选中最后一个直接定额行，或实际存在的空白定额尾行。先准备运行，核对父路径、定额编号、完整名称、专业、单位和用量。已有独立计价用途时用备注区分。下列变量用现场值。

~~~powershell
$target = @('--parent-section', '道路破除', '--parent-section', '拆除子项')
$quota = @('--candidate-code', '6-12', '--candidate-name', $candidateName,
           '--candidate-unit', $candidateUnit, '--candidate-specialty', $candidateSpecialty)
$run = @('--inspector', $inspector, '--quantity', '88', '--command-id', $newCommandId,
         '--selected-anchor', '--no-save')
& $gccp runtime-prepare @base @target @quota @run
& $gccp quota-run @base @target @quota @run
~~~

一级直接套项时只传一级名称。只有预检成功、现场尚无该用途的定额，才执行第二条。88 平方米对应 100m2 定额，表达式仍传 88，计价量应为 0.88。

每条套项后回读分部、编号、表达式、计价量及合价。确认原账本无待核命令后，再用新的保存命令号执行 project-save --check-only 和正式保存。更多参数见 [命令参考](command-reference.md)。

## 跨分部移动

quota-move 处理一级分部下的直接定额或补项。先保存，再用 native-inspect 查看源行及目标分部。目标分部须有直接子目。操作期间保持剪贴板可供广联达使用。

~~~powershell
$move = @('--state', $state, '--runtime-root', $runtimeRoot, '--project-id', $projectId,
    '--path', $sourcePath, '--destination', $destinationName, '--code', $sourceCode,
    '--kind', $sourceKind, '--name', $sourceName, '--unit', $sourceUnit,
    '--expression', $sourceExpression, '--note', $sourceNote, '--command-id', 'quota-move-001')
& $gccp quota-move @move --check-only
& $gccp quota-move @move
~~~

正式命令在原生预算表剪切，核对中间预算和剪贴板，再为目标锚点打开菜单并调用粘贴。回读移入子树、两边分部金额和项目总额。成功后可继续保存。出现超时查 [移动恢复](diagnostics.md#跨分部移动恢复)。
