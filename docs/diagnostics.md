# 只读诊断和命令恢复

0.5.2.dev1 在初始只读检查结束后遇到副本被替换时，先核对 command-status 和完整预算。command-reconcile 加原 --runtime、--request、--state 和独立 --inspector 可验证是否只有一次检查、无任务或派发、前后模型与整表一致。仅 native_inspection_file_replaced_no_dispatch 表示该次检查已核销。原编号不可重发，另需核实磁盘副本并按下文刷新绑定。

0.5.2 对 insert_once_or_selection_guard 单独核查。用原 command-status、原状态库、原 --runtime、--request 和独立 --inspector 运行 command-reconcile。仅在原生记录明确拒绝排队、所有观察记录无写入、意图已过期、当前完整预算仍等于原账本的预检时返回 native_insert_guard_no_dispatch。原命令永久关闭。缺一项仍须保留现场，不可重发。

遇到 [批量改量](quantity-batch.md) 中断时，先查父命令的 `result.verified`、`result.active_command_id` 和 `child_phases`。父命令保留中断时记录，后续以各子命令实时状态为准。原子命令处于 `armed_unknown` 时只核对这一行，不能重复派发整批或该行。核对完成后重新读取当前预算，仅将仍未处理且再次审核的行纳入新批次。

多单位读取遇到 `READ_UNIT_BATCH_INVALID` 或 `READ_UNIT_PATH_INVALID` 时，检查路径数量、重复项、层级和空名称。原生导航失败时看 `READ_UNIT_OBSERVATION_FAILED` 的序号和运行目录。中断不保证回到原选区，需重新核对当前单位。

直载核销需要同一命令、意图、进程、目标整行、价格、来源和请求随机号。原运行目录中应保留客户端记录、`build/*.native.intent` 和对应原生结果。文件缺失或不一致时保留未决命令，不补造文件，不重发。只在原助手选择证据完整、整批暂存值符合且确认尚未发出时使用 `price-reconcile --confirm-staged`。直载不走助手确认。已记录确认意图时先只读核对，不能再次点击确认。

运行 `gccp doctor` 核对工具链、系统与目标软件指纹。它不加载原生桥。绑定后可运行 `gccp native-inspect --runtime <inspector/runtime.json>` 读取模型。一个观察器只对应一个进程和工程，达到读取次数上限时用同一账本重新绑定。操作前检查真实工程和对话框。

超时或进程退出后，先执行 `gccp command-status --state <原目录> --command-id <原命令号>`，用只读预算核对后交操作者判断。若已有完整保存证据，套项可用 `command-reconcile` 核对原运行清单与原请求。已记录派发回执的临时删除或永久删除确认之后可用 `quota-delete-reconcile` 做只读验证。结果未决时不得换命令号重发。

若跨分部导航返回 `anchor_navigation_step_mismatch`，准备阶段只派发了网格导航。用原命令的 `runtime.json` 和 `request.json` 执行 `command-reconcile`。CLI 核对原生准备回执、两条业务动作状态、进程身份及完整预算模型。证据相符时，返回 `native_navigation_blocked_no_dispatch` 并释放工程占用，原命令仍保留。运行目录 `build` 的 `prepare-*.stage` 文件可以区分展开、网格移动及回读前后的边界。

若在候选选择返回 `candidate_model_not_unique` 或 `candidate_row_bound_rejected`，先查原命令回执。`command-reconcile` 对已验证的二级分部流程检查候选选择以前的原生回执、两条业务动作状态和完整预算。原查询面板仍在时，验证其身份与内容后关闭并读回。只有零业务派发且预算一致才返回 `native_candidate_blocked_no_dispatch`。

若二级分部流程超时且只留下首个 `inspect` 请求，可将原运行包、原请求和已经绑定的只读观察器传给 `command-reconcile --inspector <观察器>`。CLI 核对原命令尚无业务任务或写入意图，观察器与原进程一致且完整预算未变时返回 `native_inspection_timeout_no_dispatch`。遇到操作者正在保存，先等保存结束，再核对磁盘身份及按下文刷新原绑定。

若永久删除停在原生的单行确认框，`quota-delete-confirm` 只续接同一个已记录动作。若工程文件身份发生变化，只有在操作者核对当前文件及原确认框后才传入 `--reviewed-file-sha256`。程序还会核对文件 CRC、原命令、当前选区和对话框。未识别的提示保持原样。应用重启后需要重新核实进程和工程身份。

如果已打开的工程仍在原进程，而 GPB7 在磁盘被替换，可用原账本和观察器调用 `gccp bind --refresh-from-inspector <原观察器> --expected-sha256 <当前文件指纹>`，同时传入常规绑定参数。命令校验文件 CRC、原进程和窗口、最新业务回执以及当前完整预算树。预算有变、存在未决动作或有待确认的保存时会停止。刷新只更新绑定并生成观察器。

广联达自动保存可能替换磁盘文件。遇到 `WORKCOPY_FILE_REPLACED` 时，先用原命令号查 `command-status`。已有派发的操作按原回执核对，结果不明时保留原命令和账本。当前单位工程与最后一次核对的预算不同时，可用 `unit-select --reviewed-file-sha256 <当前文件指纹>` 恢复视图，再刷新绑定。这个参数只授权切换视图，仍需完成绑定刷新后才继续写入。

0.5.2 增加 recover-autosave，提供原 state、runtime-root、project-id 和原 inspector 即可按原绑定取得当前路径及摘要，复用 CRC、原会话、无未决和完整预算不变验证。不会自动重发旧命令或触发保存；未核销、身份不符或费量变化继续阻断。首次绑定且尚未发生业务操作时，使用首个完整零派发预算基线。

### 区分原路径自动保存与另存为

- **同一原路径自动保存**：用原命令号判定是否已派发，再按上文的当前摘要和只读回读刷新。不能把未知结果当失败后再次运行。
- **另存为新路径**：先用新文件的完整路径、当前 SHA-256 和完整工程树路径执行 `read-open --unit-budget`，确认窗口确实对应副本；再为该副本用新账本、新工程身份做 `bind`。不要把原工程绑定刷新成新路径或复用原工程的未决命令。
- `read-open` 的 `timing_ms` 分别记录文件/进程核对、桥准备、导航及快照、身份及表头复核。它们是成功的单次调用耗时；被拦截的调用看错误及原始命令回执，不能把看不到的时间归成软件计算或人工等待。

定额查询残留时，用 `quota-candidates --query-status` 查看窗口和控件状态，再用 `quota-candidates --close-query` 关闭唯一可核实的查询面板。关闭后会核对原预算表。新查询有界等待原生控件就绪，遇到多个无法区分的窗口会停止。

操作者更新单价并保存后，可在预算书“整个项目”视图加 `--accept-price-updates`。命令核对同一预算结构、子目、数量和换算标记，只允许金额字段变化。保留 `changed_price_rows`、新 `inspector` 及原账本。

补充子目提交超时后，用 `command-status` 和当前只读预算核对原编号、分部、数量及对话框。当前这类待定结果需核对原回执，`command-reconcile` 的套项恢复流程与补充子目使用不同的证据。

对于已验证的 m³ 工程量显示精度，CLI 保留输入表达式，并按两位小数核对工程量显示。旧运行包如果在填量后因 `normal_up_context_guard` 停止，可用原命令调用 `command-reconcile`。该命令核对一次派发的原回执、原始表达式、显示值及完整预算差异，然后登记预算读回范围。此类恢复回执的 `resource_readback_verified` 为 `false`，原命令不会重发。

## 保存耗时较长时

常规套项在读回后结束，保存由操作者或广联达安排。若广联达正在保存，等操作者确认后再核对工程文件身份。

原生保存只排队一次。执行器默认最多等待五分钟，可用 `--save-timeout` 按工程调整，每四秒检查一次磁盘文件。文件内容有变化、连续两次摘要相同且 CRC 校验通过后，才向广联达发出预算及工料机读回，再复核一次摘要。等待磁盘期间没有新的广联达请求。任一步无法确认时，保留原保存记录和命令号供核对。传 `--no-save` 时直接在读回后结束。

`DELETE_PREFLIGHT_TIMEOUT_NO_DISPATCH` 表示尚未登记删除意图，亦未派发。先等软件恢复响应，再核对当前工程文件身份及预算。
`native_delete_no_effect_verified` 表示已核对删除后的目标及整表，均与原始快照一致。按新操作处理时先重新定位，已登记的原命令号只返回原回执。
`native_delete_blocked_no_dispatch` 表示 `quota-delete-reconcile` 已核对原生选区或菜单拦截回执与完整预算树，确认删除未排队。删除预检可安全关闭普通弹出菜单，遇到模态对话框仍会停止。

## 跨分部移动恢复

出现 NEEDS_RECONCILIATION 时用 command-status 读取原命令。剪切可能立即删行，广联达可能自动保存。查看剪切和粘贴的派发次数，同时回读源分部和目的分部。

若进程已经重启且确认剪切成功、粘贴零派发，在独立 probe 账本用 bind 绑定同一个已打开的 GPB7。保留原账本。

~~~powershell
& $gccp quota-move-reconcile --state $state --command-id $originalMoveCommand --probe-state $probeState --inspector $probeInspector --expected-sha256 $diskSha256
~~~

命令核对原剪切证据、重启后的完整预算和磁盘文件。证明只少了原剪切行时才更新原绑定。返回 replacement_required 时，按原回执所列定额、目标分部、数量、原价和主材恢复。原行含自定义换算或价量时，先核对恢复方案能否逐项保留。未知状态沿用同一命令号查证。
# 本次数量与选区故障

本轮故障事实、根因假设及未完成的发布验收见[故障复盘与验收清单](incident-quantity-selection.md)。零派发恢复通过，不等于定位本身已修复；组件自检通过，也不等于业务写入通过。
