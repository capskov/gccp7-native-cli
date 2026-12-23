# Agent 命令地图

## 外部工作稿接续（0.5.2）

见 [实战复盘与验收边界](field-readiness.md)。先运行 `gccp handoff-preflight --handoff <json> --source <工作稿>`，一次性核对数据结构、源摘要、定额候选与超范围操作。候选批查支持 `--allow-partial`，未核验条目不能写入。五至八位精度仅可使用明确的测试版和摘要开展验证，不是生产写入放行。


按操作查看本页对应条目。精确参数以本机 `--help` 为准，亦见[参数参考](command-reference.md)。写数量前读[数量输入与回读](quantity-input.md)，不要把定额显示量当输入。

整批任务先看[选路条件](estimating/efficiency.md)。命令受阻时核对[原回执](diagnostics.md)，不得改走界面写入。

**输入**为操作者确认的测试工程、定额身份、工程量或删除模式。**输出**为 UTF-8 JSON 和本地回执。Agent 可以选用命令并解释结果，CLI 负责真实操作、版本检查和防重复。

| 目标 | 命令 | 先决条件 | 工程影响 |
| --- | --- | --- | --- |
| 检查本机 | `gccp doctor` | 配置 MSVC、Windows SDK、Qt，已装匹配的 GCCP7 | 无 |
| 绑定项目 | `gccp bind` | 已打开测试副本、明确路径和 SHA256 | 加载只读观察器，写本地绑定和回执 |
| 查预算和工料机 | `gccp native-inspect` | 绑定返回的 inspector | 只读 |
| 按路径或全预算核查工料机 | [gccp quota-resources](quantity-workflow.md) | 同一绑定、完整快照及磁盘摘要、选中定额、工料机页已显示 | 只读导航并复原预算选区，汇总精确资源身份和价差 |
| 解析业务身份和预演合价 | [gccp quota-quantity-plan](quantity-workflow.md) | 预算快照、工程号、文件摘要、1 至 20 行请求 | 离线预测每步预算，生成可审清单 |
| 连续读现场、查询快照和核对变化 | [gccp read-open --session](read-session.md) | 明确文件、SHA256、运行目录和 UTF-8 请求流 | 只读，可按完整路径切换单位 |
| 跨单位复查 | [gccp read-open --compare-units](estimate-workflow.md) | 同一工作副本上一次多单位完整结果 | 只读，停在最后一个单位 |
| 核对概算总价、费用与缺价 | [gccp read-open --estimate-review 或 --recheck-estimate](estimate-check.md) | 单一单项下完整单位预算，汇总为所有人材机 | 只读切页会重建控件。先完成待保存批次 |
| 追溯造价变化 | [gccp estimate-report](estimate-check.md) | 一至两份完整核查结果，可附已审计划或原批次证据 | 离线复核，无现场操作 |
| 改编已有模板 | [gccp estimate-report --template-review](estimate-check.md) | 同一工作副本的完整联查快照，可用 --compare-with 指定改编前快照 | 追溯仅有一处引用的主材，对照显示取费设置、市场价、价源和新增缺价 |
| 按整份目标清单规划 | [gccp template-plan](template-plan.md) | 完整联查快照，目标请求或 --draft；核验已完成阶段时提供原账本 | 离线比较四条路线，编排改量和补套，核验首批后重算剩余任务。不会写入或删除 |
| 核对两版工程量清单 | [gccp quota-revision](estimate-workflow.md) | 两份六列 CSV，可选历史映射与快照 | 离线生成待审草稿、差异或预演计划 |
| 改量并审计，按批次另行保存 | [gccp quota-quantity-batch --audit 和 project-save --after-batch](estimate-workflow.md) | 同一预算、已审计划和原账本 | 批量改量，单独保存整个副本 |
| 复核已完成批次并生成恢复建议 | [gccp quota-quantity-audit](read-session.md) | 原账本、工程号、命令号、完整结果快照、原始运行文件 | 离线，无派发，无保存 |
| 查软件实际候选 | `gccp quota-candidates` | 已绑定工程、当前北京 2025 库、准确编号或 `--vendor-id` | 打开并关闭查询面板，无业务写入 |
| 成组查项、找已有变体 | [quota-candidates --vendor-ids](catalog-workflow.md#成组查项与套后复核) | 同一绑定，随包索引的 1 至 20 个不同原厂 ID | 一次开窗，按组查全专业，返回待复核已有行和账本证据号 |
| 同单位跨分部套项、填量和核价 | [runtime-prepare / quota-run --section-items](section-run.md) | 1 至 5 项、同一完整预算、候选证据、审核摘要 | 逐项核验后推进，默认不保存，可离线核验中断位置和造价变化 |
| 用批查证据套一项并核价 | [quota-run --candidate-evidence --audit](catalog-workflow.md#成组查项与套后复核) | 同一工程和会话，一个已审 ID，按免保存流程执行 | 仍独立核对锚点和现场候选。落账后用三份证据核量、合价及工料机 |
| 离线复核已套项 | `gccp command-status --audit-insert` | 原账本和已完成、免保存的套项命令号 | 只读历史证据，当前现场可能已变 |
| 查定额索引 | `gccp catalog search` | 随 CLI 安装的北京 2025 原厂索引 | 只读，可用 `catalog inspect` 核对来源与条数 |
| 重新导出原厂子目索引 | `gccp catalog vendor-index --library-root ... --output ...` | 本机安装的北京 2025 概算库目录 | 只读安装库，另建 JSON |
| 预检套项 | `gccp runtime-prepare` | 复用 `quota-run` 的工程、父项、候选、数量和命令号参数 | 生成原生运行包和请求，可查看 `anchor_check`，零定额业务派发 |
| 套入并填量 | `gccp quota-run` | 原厂 `--vendor-id` 或精确候选、父项 ID 或分部路径、数量和 command_id | 核对现场、插入、填量、读回。分部路径自动免主动保存，顶层常规套项请加 `--no-save` |
| 复用已套定额 | `gccp quota-clone` | 整个项目中选中普通定额父行，工料机显示开启，指定未定价且未锁量的主材 | 原生复制一次，在同一分部向下追加 1 至 5 条并逐条改名、填量、读回。见[定额复用](quota-reuse.md) |
| 用已有概算筛选待查主材 | [gccp quota-reuse-plan --estimate](quota-reuse.md) | 完整联查、单位全路径和变体请求，可给原工程号与多份绑定扫描 | 离线合并证据、缩小明细读取范围，不导出写入计划 |
| 核查复用候选 | [gccp quota-reuse-plan](quota-reuse.md) | 只读快照和计划 JSON，成组核查另给同一预算的 quota-resources、工程号和文件摘要 | 可起草多定额变体，精确核对主材，导出已有行的改量计划。复制候选另审，全程离线 |
| 核对费用及调整已审费率 | `gccp fee-review` / `gccp fee-rate-edit` | 唯一完整单位路径、E/F/G/H 编码名称公式、旧率新率 | 原厂费表、完整身份校验，逐级分精度复核，详见候选边界 |
| 补充费用组成 | `gccp material-edit --field quota-price --price-components` | 已核零价补项、完整身份、三个分类的已审直接单价 | 使用原厂单价分摊对话框，核预算价格及三类真实资源；未决用 supplement-price-verify，禁止重放 |
| 原厂四位含量显式方案 | `gccp material-edit --resource-content --native-content-round4` | 完整定额与资源身份、原始含量、先 --check-only | 保留原始值、四位方案、量价差；默认不静默舍入 |
| 补充零价子目 | `gccp quota-supplement` | 整个项目视图、选中目标分部内的直接子目，或用 `--navigate-anchor` | 打开原生表单、填写并提交一条补充子目，回读整份预算，无保存派发 |
| 短距离顶进换算 | `gccp quota-short-drive-factor` | 整个项目视图、准确选中 `11-34`、标准换算页、工程量至多 60 m | 勾选内置人工及机械系数 1.15，检查主材与整份预算，无保存派发 |
| 调价后刷新绑定 | `gccp bind --refresh-from-inspector ... --accept-price-updates` | 原进程和账本、操作者确认调价、整个项目视图、新保存文件的 SHA-256 | 核对同一预算，接受价格字段变化，保留新观察器 |
| 删除一条预算行 | `gccp quota-delete` | 精确父项、完整名称、编号、单位和模式 | 分部路径模式还需 `--expected-quantity`，可用 `--expected-note`、`--path` 区分同量行，`--kind` 指定类别，`--navigate-target` 请求原生定位 |
| 删除空分部 | `gccp section-delete` | 完整分部路径、唯一命令号、目标无子行 | 原生定位并移除空分部，读回层级和其余预算行 |
| 新建预算分部或空白锚点 | `gccp section-insert` | 一级锚点路径、原名、唯一命令号。可加 `--child` 或 `--quota-anchor` | 实际插入后回读新增行和既有预算。用 `section-rename` 命名 |
| 跨一级分部移动子目 | `gccp quota-move` | 原路径、编码、类别、原厂名称、单位、表达式、备注、唯一目标分部 | 当前版本先在 GPB7 副本上预检。出现待核命令时按原回执核对剪切、粘贴和总价 |
| 修改预算分部名称 | `gccp section-rename` | `native-inspect` 回读的分部行路径、原名称、新名称、唯一命令号 | 支持 `--check-only`。正式执行后核对目标名称和整棵预算树，保留待保存状态 |
| 修改工程名称 | `gccp project-rename` | 当前工程树中的完整原名称、新名称、唯一命令号 | 支持 `--check-only`。正式执行后核对工程树名称和当前预算，使用 `project-save` 保存到原路径 |
| 修改单位工程名称 | `gccp unit-rename` | 工程树的完整项目名称、当前单位工程名称、新名称、唯一命令号 | 支持 `--check-only`，核对单位工程名称和当前预算 |
| 切换单位工程预算 | `gccp unit-select` | 完整项目名称、单位工程名称和该预算内已知的一个顶层分部名称 | 切换后核对目标分部，业务写入为零 |
| 取消改量清空明细提示 | `gccp quota-quantity-cancel` | 原待核对的改量命令号和对应的广联达提示 | 只按提示中的“否”，回读原预算后关闭待核对状态 |
| 修改已有定额工程量 | `gccp quota-quantity` | 已绑定工程、行路径、编码、名称、单位、备注、原表达式、新工程量和命令号 | 修改表达式，读回工程量及其余预算行，可加 `--check-only`，无需保存 |
| 批量修改已有数字工程量 | [gccp quota-quantity-batch](quantity-batch.md) | 同一绑定、当前磁盘摘要、完整快照、1 至 20 行已审定的自然量或已审计划 | 一次编译，依次派发，逐行读回。出错即停，已完成行保留，不主动保存 |
| 核对或关闭原生查询窗 | `gccp quota-candidates --query-status`、`--close-query` | 原工程绑定 | 核对唯一查询窗，关闭后校验预算不变 |
| 保存当前工程 | `gccp project-save` | 已绑定、已完成预算复核、无未决命令，原生保存动作唯一可用 | 派发一次保存，核对原路径文件 SHA-256、CRC 和同进程预算，可先加 `--check-only` |
| 查执行结果 | `gccp command-status` | 原账本和原 command_id | 读本地回执 |
| 查已套定额的工料机 | `gccp command-status --include-resources` | 同一命令的完整工料机回执 | 读历史明细，无现场操作 |
| 续接永久删除确认 | `gccp quota-delete-confirm` | 原待确认命令和匹配的原生确认框 | 只继续原确认步骤 |
| 核对待定结果 | `gccp command-reconcile` 或 `quota-delete-reconcile` | 原命令、原证据及当前匹配的工程 | 只读核对，记录账本结果 |

定额适用性和成组提速判断分别见[专业判断](estimating/professional-decisions.md)、[效率方法](estimating/efficiency.md)。

安装及可复制示例见 [README](../README.md)。具体参数以对应命令的 `--help` 为准。首次调用先读版本范围，传入操作者授权的工程，避免用演示 ID 直接下单。

需要先建预算分部时，按 [分部创建与套项](budget-sections.md) 操作。

## 从费用汇总或项目层进入指定单位的预算书

先核对本机保存文件的完整路径与 SHA-256。以树从根到叶的真实层级重复提供 `--unit-budget`（不要用样例名代替在界面实际看到的名字）：

```powershell
gccp read-open --workcopy $estimate --expected-sha256 $sha --runtime-root $runtime --unit-budget '工程全名' --unit-budget '单项工程全名' --unit-budget '管网工程'
```

该入口先核对并选择唯一工程树路径，然后在必要时打开唯一可用的“预算书”，再次回读当前单位和预算表。重复标签、树路径不唯一或表结构未证实时停止，不猜选第一个标签。成功回执仍为 `write: false`；进入该视图并核对预算锚点后，才按既有流程绑定写入。原 `--tab` 还是明确、单独的导航动作。

### 一次核查多个单位

从同一工程的只读树清单取 1 至 12 条不同的完整路径，将 UTF-8 JSON 保存为 `units.json`。每条路径有 2 至 12 层。以下名称仅为示例。

```json
[["工程全名","单项工程全名","管网工程"],["工程全名","单项工程全名","顶管工程"]]
```

```powershell
gccp read-open --workcopy $estimate --expected-sha256 $sha --runtime-root $runtime --unit-budgets .\units.json
```

核对 `data.unit_count` 和按输入顺序返回的 `data.budgets[]`。每项含 `navigation.selected_path`、`capture.tables`、`live_context`、`ipc_records` 和本项毫秒耗时。总耗时见 `data.timing_ms`。批读没有顶层 `capture`，只读结果不能用于授权写入。已有只识别单份快照的流程继续使用 `--unit-budget`。

读取会改变当前选区，成功后停在最后一份预算。读取期间请勿并行切换工程、编辑或保存。各份快照按顺序取得，不保证同时点一致。失败后停止，检查报错序号、运行目录、当前视图和原文件身份，先前读到的部分不作为成功批次返回。

## 人材机载价

0.5.2 试算副本可对单条历史工程价使用 price-apply --native-direct --trial-history <LiteCost 的 history.json>。仅处理明确标注 historical_trial 的原单价，需核实项目来源、原库记录、资源五列、汇总量和零价状态。此模式不作税价推断，不可代替正式询价。普通报价仍须核对含税与除税价格。原生程序可能把价源归为自行询价，保留外部核对记录。

`price-view` 保留原完整 rows，并另返回 `missing_price_rows`（正用量且市场价为零或空白，包括锁价行）以及 `unclassified_price_rows`（字段异常需人工核对）。预算书补充子目的零单价不一定出现在人材机汇总，须另外核预算书；不把锁价、停计或无报价擅自改成有效报价。

已有完整概算联查时，用 [price-plan --estimate](section-run.md#跨单位一次取价) 在本地为全部单位准备候选。单单位现场取价时，在人材机汇总页选“全部”，用 `bind --price-summary` 绑定，再用 `price-view` 取完整清单。只为正用量、未锁定、市场价为零的行准备报价。

- `price-catalog --package <房建缓存目录> --association <京标价协缓存目录> --market <外挂库>` 读取三个本地价源。加 `--assistant-library <新的SQLite路径>` 可生成原助手能打开的合并库。
- `price-plan --capture <price-view的JSON> --package <房建目录> --association <京标价协目录> --market <外挂库> --tax-basis ex_tax` 按房建、京标价协、外挂顺序匹配。核对工程税价口径。用 `--aliases` 提供已审核的同单位近似候选，每条含 `target`、`quotes` 和 `reason`，可带 `preferred_brand`。选取可比报价原值，缺价项留空。
- `price-apply --request <审核后的JSON> --command-id <批次号>` 使用随 CLI 安装的助手。每批最多 8 项，每项含 `target`（编码、类别、名称、规格、单位）、`price`、`source`、`tax_basis` 和包含原价 `ex_tax`、`incl_tax` 的 `quote`。重新载价还须提供 `expected_current`，核对旧 `price`、`source` 和 `quantity`。可先加 `--check-only`，调试独立助手时可指定 `--assistant-root`。
- 中断后用 `command-status` 和 `price-reconcile` 核对原批次。报价已完整载入且尚未确认时可用 `price-reconcile --confirm-staged` 续接。自动保存替换文件后，用原工程、原账本、原 inspector 和新 SHA-256 执行 `bind --price-summary --refresh-from-inspector`。最终用 `project-save --price-summary` 保存并核对磁盘文件。

### 找库、核对来源和复制

1. 在广材助手的“信息价”选择所需月份，分别选择房建和京标价协。下载后查看 `%APPDATA%\GrandSoft\CMJGB\jgb-main`。例如十月房建目录是 `北京_XXJ_2026_10月`，同月京标价协目录是 `北京_XXJ_2026_10月京标价协`。CLI 用 `Chapter.dat` 核对发布机构，按 `TableStructDefine.txt` 解析 `Material.dat`，保留来源编号及含税、除税原值。
2. 外挂市场价库是外挂助手的 `data\材料市场价-*.sqlite`，也可显式指定助手中已选择的库。CLI 以只读方式读取 `quote` 和 `capture`，保留报价月份、品牌、型号及价格。先核对库的用途和条数，避免把专题库误当成通用库。
3. 在同一个 PowerShell 会话执行下列命令。合并时复制原外挂库，再将两个信息价期表写入新 SQLite。新库可在外挂助手用“打开数据库”选择。输出文件名必须是新路径。

```powershell
$cache = Join-Path $env:APPDATA 'GrandSoft\CMJGB\jgb-main'
$housing = Join-Path $cache '北京_XXJ_2026_10月'
$association = Join-Path $cache '北京_XXJ_2026_10月京标价协'
$market = (Resolve-Path 'GccpMaterialPriceAssistant\data\材料市场价-2026-11.sqlite').Path
$merged = Join-Path (Split-Path $market) '材料市场价-合并2026-11.sqlite'

gccp price-catalog --package $housing --association $association --market $market --text '圆钉'
gccp price-catalog --package $housing --association $association --market $market --assistant-library $merged
```

以后更新月份，用 `gccp price-catalog --period 2026-10 --copy-packages <新的原包存档目录> --market $market --assistant-library <新的SQLite路径>`。命令从广材助手下载目录同步两套完整原厂包并解读报价。重读存档时传 `--period 2026-10 --cache-root <原包存档目录>`，也可用于 `price-plan`。

市场价沿用 `InputAllResRate` 双击载价消息。报价名称、规格、品牌、供应商和原始含税、除税价送入对应字段，价格来源显示为 `市场价(年月)`，有日的保留到日。房建显示 `北京信息价(年月)`，京标价协使用 `北京信息价(年月京标价协)`。报价日期随原报价保存在回执，供应时间字段保留广联达原有用途。读回中 `metadata_unconfirmed` 标明应用未回显的字段，包括同价汇总行上丢失的来源。工程原材料的名称、规格和数量用于核对目标身份，借用型号记录在报价凭据。

### 给水项目：先定位独立市场价库，再搜型号

- **三类库分开。** 品牌阀门、球墨管件和伸缩节先查外挂助手独立库；一般土建材料、机械台班再按工程要求查房建与京标价协。不要把独立库的文件名月份当成材料报价月份，也不要为已经安装的本地库存反复下载信息价。
- **先验库。** 在当前研究目录找 `GccpMaterialPriceAssistant/data/材料市场价-*.sqlite`，或在外挂助手确认正在使用的数据库；`材料价格/data` 可能存有同名副本。优先查不带“合并”字样的独立原库。用 `price-catalog --market <独立库> --text '45°弯头'` 验证；本轮已验证的 2026-11 副本有 2,000 条抓取记录，含“闸阀 明杆 200”“球墨铸铁弯头 新兴 200”“双法兰松套限位补偿接头 200”专题。条数仅用于识别本轮副本，不作将来硬性规则。
- **把名称拆开搜。** 先搜功能和 DN（双法兰限位伸缩器、双法兰松套限位补偿接头等同类词），再看原报价品名、规格、材质、接口、品牌、单位、压力等级、报价日期及运费。工程行里的项目编号和完整描述只用于写入定位，不拿来做唯一搜索词。不同专题反复抓到的同一报价只算一次。排气阀、过滤器等不要假定每版独立库都收录；先验当前库，没有再查其他来源。
- **原规格和报价替代分开。** 精确价优先；已授权的同类借价记录报价原行及原因，不改工程规格、工程量和已有报价。某给水试例：DN200 小角度球墨弯头可借同 DN 的新兴 45° 价；双法兰限位接头按同 DN 同功能品牌报价。项目授权不是其他项目的默认政策。无可信可比价则单列；暂估不能冒充厂家精确报价。
- **一次匹配，成组回读。** 写入前确保在实际单位工程的人材机“全部”视图，不在项目级三材汇总表；用 `price-view` 获取零价清单，照上面载价命令写入、核对原有报价及数量没变，再保存和备份。

## 补项和单价能力边界

当前不派发 `quota-supplement --fee-components`；已验证流程是先插入零价补充子目，再按授权用 `material-edit --field quota-price` 定价。原生单价分摊提示按原命令续接，不重复设置；详见[诊断与恢复](diagnostics.md)。这仅说明软件能力，不构成补项或暂估的计价依据。

## 如何处理回执

正常返回的 `schema` 为 `gccp.native-cli.v0.1`。标准业务成功退出码为 0，`status` 为 `ok`，结果在 `data`。阻断退出码为 2，`status` 为 `blocked`，检查 `error.code`、`error.message` 和 `error.retry_allowed`。

- 有 `receipt_only=true` 时，结果是历史回执。需要当前状态就重新只读观察。
- 退出码异常、缺少回执或操作中断时，先查原命令和当前预算。保留同一账本和命令号，交由操作者判断如何继续。
- 单进程读回、保存证据和独立重开是不同的验证范围。按回执实际记录报告结果。

通用入口接受北京 2025 库中的精确现场候选，包括其他专业和单位。`--parent-id` 定位有业务 ID 的非空顶层分部。二级分部可用逐级重复的 `--parent-section` 配合 `--selected-anchor`，自动采用 `--no-save`。同一父项下每一级名称须唯一，目标分部须已有直接定额行。当前行应是末条定额，或紧邻自动生成空白尾行的上一条定额。旧的分部路径运行包不能用于写入。

新增定额保留原厂名称。`quota-run` 把与命令号对应的 `[CLI:xxxxxxxx]` 追踪码写入备注，用于读回定位和防重复。确有独立计量用途时，用 `--item-label` 将用途一并写入备注。同一分部的同用途重复新增会被阻止，已有旧格式的用途也会参与检查。

图纸给出管件、阀门等主材名称或型号时，按下方“修改已有主材”或[定额复制](quota-reuse.md)完善资料。现有流程通过名称更名时可写成“球墨铸铁全盘三通 DN250×100”。验收时读回每条主材的名称、型号及数量，供询价使用。

原厂库无适用子目时，先切到预算书的“整个项目”，选中目标分部的直接子目。用 `quota-supplement` 传入 `--state`、`--runtime-root`、绑定返回的 `--inspector` 和 `--project-id`、逐级 `--parent-section`、唯一 `--command-id` 及 `--code`、`--name`、`--unit`、`--quantity`。编号用 `补` 加字母、数字或连字符。命令通过广联达原生动作打开表单，也兼容已经打开的空白表单。提交后核对目标分部、数量、价格以及其余预算行。加 `--check-only` 可打开、填写、校验并取消，回读确认预算一致。意外退出时先查 `command-status` 和原工程，待定补项需人工核对原回执。

短距离顶进时，先选中 `11-34` 并打开“标准换算”，用 `quota-short-drive-factor` 传入 `--state`、`--runtime-root`、`--inspector`、`--project-id`、逐级 `--parent-section`、`--quantity` 和唯一 `--command-id`。命令只执行已验证的内置规则。若已接受但需重新核验，用同一组参数加 `--verify-only`，从原回执继续验证。

需要切换分部时，可加 `--navigate-anchor`。同一顶层分部内优先使用有逐行证据的网格方向操作，无法建立该路径时使用原生定点选择。两种方式都要求读回同一预算模型和目标锚点后才开放插入。出现 `anchor_navigation_step_mismatch` 时，先用 `command-status`，再用原运行包和请求执行 `command-reconcile`。只有零业务派发且同进程全预算行一致时，才关闭原命令。已关闭的命令号保留，不能重发。

`runtime-prepare` 用于单独检查范围。`anchor_check` 记录目标、光标是否匹配和允许的导航方式。复用运行包时返回原预检结果。常规套项可直接用 `quota-run` 完成预检和写入。见[诊断与恢复](diagnostics.md)。

### 修改已有主材

先用绑定的 inspector 执行 native-inspect。在预算表中确认主材行路径、父定额编码、工程量及备注。
material-edit 接收 --state、--runtime-root、--project-id、--command-id、--path、--quota-code、
--quota-quantity、--quota-note、--material-code、--field name|content、--expected 和 --value。
可用 --quota-name、--quota-unit 同时核对父定额全名与单位。成功回执包含目标预算行路径。
选中父定额并显示工料机后，带 `--resource-content --field content` 可改工料机表的单单位含量。用该表的行路径、资源编码和原含量，CLI 核对数量由广联达重新计算。若单次写入已接受但回执待核，用 `resource-edit-reconcile` 根据原命令只读核对。
临时删除预算树中的主材可以传入 `quota-delete --kind 主 --parent-quota <完整父定额名称> --mode temporary`，用读回的删除线、工程量和合价确认结果。
可加 --check-only 检查目标和可编辑性。一次修改一格，随后读回。改名后先读回主材编码再继续，
因为广联达可能为独立主材分配新编码。命令不会保存工程。

## 载价补充

房建和京标价协可来自不同月份。分别用 --package 与 --association 指定已解包目录，同月可用 --period。匹配前查规格、报价月、单位及工程税口径。零价以人材机汇总的锁定状态、原价和正用量为准。预算书里的直接补项按完整工作内容另行核价。

助手不可用时，price-apply --native-direct 处理一条审核过的资源。默认仅填零价。换型后已带旧价时，必须提供 expected_current 的旧价、价源和数量。广联达可能将手改价标为“自行询价”，原报价及来源随证据记录保存。批量助手模式仍按原生选中资源、接收报价、应用修改流程执行。

## 定额工料机换料

对于待补价主材，使用 `material-edit --field name --resource-spec --expect-unpriced` 并按原要求给完整父项、资源参数和 `--select-quota`（改预算书主材名称则不用 `--resource-spec`）。命令先核原行尚未计价，随后校验单价、合价及父定额回读。如果广联达带回了默认价，命令保留本次派发证据，返回 `MATERIAL_PRICE_STATE_CHANGED`，不保存、不重试、不擅自清除原有报价。人工在原工程确认并恢复这一行的待价状态，再以同一 command ID 对账。复制批次有同类价格回读保护，保留已确认变体及失败阶段回执，不重放整批。该约束不等于自动恢复广联达的停计标志，也无法限制广联达自行执行的自动保存。

用 native-inspect 回读完整父定额和工料机行。使用 material-edit 的 --field name、--select-quota、--path 和原资源编码。改规格用 --resource-spec，改品名用 --resource-name。每次写入只改一个字段，先以 --check-only 预检。换算可能生成带 @ 后缀的新资源编码。载价前重新读取人材机汇总，核对新身份、数量及旧价，并按相同税口径选择报价。遇到写入待核时沿用原命令号做 resource-edit-reconcile。


## 连续录入与中断后续做

- 开工锁定工程副本、单位工程、数量表和本批分部。填写方法与现有 CLI 对算式的限制见[数量输入](quantity-input.md)。
- 首条先核对定位、候选与计量。开跑前检查整批分部路径、候选编号、计量单位、自然量和用途标签；用途标签须唯一、去首尾空格、最多40字。需要逐条实机预检时用 `runtime-prepare`，它不派发写入。
- 每条固定一个命令号并保存回执。失败先用 `command-status` 区分未派发、结果未知和已核验；不要换命令号重放结果未知或已核验的条目。先回读取证，有未决状态时不要试写；只有原未决状态按诊断流程核销后才继续。
- 左侧单位工程不止一级时，`unit-rename` 可重复传 `--unit-path`，从项目根到原名称逐级填写。先用 `--check-only` 核对；歧义或回读不符就停止。

### 下载广材助手原厂信息价

`gccp price-native-download --source association|construction|highway --period YYYY-MM --window-handle <实例句柄>`。三个来源分别为京标价协、房建、公路；先查本地缓存，有包直接校验，不需要窗口句柄。没有包时将广联达概算窗口放在主屏幕并最大化，运行中不要操作鼠标。命令会识别广材自己的弹层，确认专业、年份、月份和下载页，再触发一次下载；以原包落盘和报价读回为准，不写概算。可加 `--text 弯头` 回读匹配样例；完整查询用 `gccp price-catalog --source association --period YYYY-MM --text 弯头`。源的区别与限制见[操作说明](native-price-download.md)。

### 京标价协官网下载备用路径

确实无法使用原厂包、并明确需要 PDF 时，可从协会发布页复制官方 PDF 附件链接，用 gccp price-association-download --url <官方附件链接> --output <新PDF路径> 下载。该命令校验来源、PDF 完整性标记并回报 SHA-256，不连接或修改概算，也不把 PDF 放入广材助手原厂包目录。核对期刊、品名、规格、单位和税价后，将审核过的条目按原 --association JSON 输入供 price-plan 使用。双原厂包仍走 --period；不要把网页 PDF 冒充原厂包。

### 顶管竖井类比工程量

`gccp shaft-quantity-plan --request <计量输入JSON>` 接受参考井和拟建井的长宽深、座数及原子目工程量。井壁支护、井壁格栅按侧壁面积，封底按底面积，锁口梁按周长；箱体体积只是外形体积指标，不代替实际土方断面。输出类比系数、自然工程量和四则表达式，不写概算。通过既有 `quota-quantity` 仅将审核结果填入指定测试子目；不提前做定额单位换算。若已有井土建综合指标，拆出的钢筋、封底等仅供核对，除非明确替换原综合子目，不能叠加。不同设计做法或明显超出参考尺寸时，重新核量，不把经验系数当施工图钢筋量。

资源报价确需按重量从元/t折到元/m时，`price-apply --native-direct` 支持显式 `unit_conversion`，给出 `kg_per_m` 和 `basis`（经核的规格和重量资料），保留原报价及税价。CLI 校核报价单位为t、待填单位为m并复算；不允许因此覆盖已有非零价。

### 公式写入：本机测试版
`quota-formula` 在本机验证了既有白色自定义变量的四则公式。只允许已绑定、文件名以“测试版”结尾并传入准确 `--trial-sha256` 的副本。每个变量用 `--variable NAME=VALUE` 提供复核值；先打开工程量明细，CLI 对照同一单位工程里的变量、原表达式、目标定额和结果。先用 `--check-only`；实写回读校验只改该行。测试发现部分实例的 `project-save` 仍可能报 `save_action_not_unique`，此时保留现场，核对原命令和磁盘摘要，报告 CLI 保存受阻。不能用界面代存或把写入回执当保存回执。自动新增变量、正式文件解除限制和其他版本未验收。
