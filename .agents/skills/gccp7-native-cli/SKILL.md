---
name: gccp7-native-cli
description: 使用 Windows 本机 gccp 查、编、审、改广联达 GCCP7 概算或预算书：查定额、套项、复用、改主材与工程量、补项、载价、回读和保存。用户说原生桥、中间桥或用 CLI 操作广联达时使用。
---

# GCCP7 原生桥 CLI

先辨认任务是只读、预算编审、单项写入、效率优化还是故障恢复。以下路径在源码仓库按仓库根目录解析；独立安装时在本技能目录的 `references/` 下解析，整次任务使用同一套参考文件。

If Windows shell output garbles Chinese, read the exact Markdown file with PowerShell
`Get-Content -LiteralPath <path> -Raw -Encoding UTF8 | ConvertTo-Json -EscapeHandling EscapeNonAscii`
and interpret the JSON escapes. Keep the pipeline output directly; do not use `[Console]` methods, recursive search, or `rg`.
For example, do this for this SKILL.md first if its headings are unreadable.

## 新机器先查兼容性

已装 CLI 用 `gccp compatibility`，未安装用发行包内的 `check-compatibility.ps1`。如果返回 `unsupported_or_incomplete` 或 `components_missing`，不要尝试现场绑定或写入；可以继续使用离线命令，并请用户检查和分享脱敏兼容报告。

## 先分清预算与概算

统一用正式包的 `gccp`，先用 `gccp --version` 核对版本。GPB6/GPB7 走概算；GBQ7 仅走北京 BJ2021 预算兼容流程，先读 `docs/bj2021-budget-pilot.md`，不从旧实验目录启动，不套用概算的批量写入或调价。

## 先守住执行范围

- 确认授权的工程、单位工程、预算书、目标分部和当前行。未要求业务写入时保持只读；实机验证只使用授权测试工程。首次执行先核对 `gccp --version`、`gccp doctor` 和实际命令帮助；安装路径优先查同级 `references/local-installation.md`（如有）。不同版本或不明确的能力不猜。
- 真实任务入口或概算/预算对照前，优先用单次只读 `gccp bind --check-only` 核验版本化入口身份（`entry_contract_version="gccp.entry-identity.v1"`）：必须同时核对 `identity_verified=true`、`readonly_entry_ready=true`、`authorizes_actions=false`、`write_ready=false`、`blocking_reasons=[]` 以及 `target_identity` 中的精确窗口标题/HWND、PID、`created_filetime`、`document_fingerprint`、`project_fingerprint` 与会话关联；仅凭 `bound=true` 或 `window=open` 不得判为就绪，也不得在身份不全、错宿主、歧义、未决命令或账本漂移时继续读取无关窗口或放行动作。
- 写入沿用绑定身份、运行目录和账本，每个动作保留原命令号及前后读回。对象不唯一、现场不符或结果未知时停止当前写入，按诊断核对；不绕过保护、不重发。保存与写入分开，以实际回执为准。
- 填量、改含量、改价是不同字段。填量前查数量规则；不能把定额显示量当作自然量传入。在用户明确限定使用 CLI 的任务中，工程修改只走已验证原生 CLI，缺少写入或保存能力时指出具体缺口并保留现场。独立兼容研究、研发探索或用户允许其他手段的工作，不强制使用 CLI，可采用合法且已授权的其他工具。不得把未核验的试验宣称为生产写入。

## 先选操作范围

- 已有完整外部对接 JSON：先用 handoff-preflight 一次性列出候选批次、精度/补充/费率阻塞。候选批查可显式 --allow-partial 保留已核验组，未核验组不得写入。详见 docs/field-readiness.md。默认含量精度不变。源值高于四位时先 --native-content-round4 --check-only 查看原值、有效值与量价差，经接受后才写；高精度探索入口仅测试版。E/F/G/H 费率及零价补项后的三类直接费用分摊已通过原厂保存重开验收，参照 docs/field-readiness.md。

- 有未决命令先用 `command-status` 查原账本，按 `docs/diagnostics.md` 核对。缺少证据时停止写入，不用新命令号重试。
- 整份编审先用 `docs/estimate-check.md` 联查预算、取费和人材机。连续读现场见 `docs/read-session.md`。在同一快照上用 `estimate-report --template-review` 认清已有价源，再按 `docs/template-plan.md` 用 `template-plan` 统一规划。先检查 skipped、guidance 和覆盖范围。只有已复核的首批可转入执行。重套对比不授权清旧行。
- 已有变更表先按 `docs/estimate-workflow.md` 核对差异。只涉及一个单位的明确改量见 `docs/quantity-workflow.md`。只补新行见 `docs/section-run.md`。同号多规格或需复制时先按 `docs/quota-reuse.md` 用 `quota-reuse-plan` 和当前工料机消歧。0.5 系列已有完整联查且只需判断现有变体时，先用 `--estimate` 预筛。同一视图已有多次扫描时可重复给 `--resources`，另核主材当前含量、原始含量和锁量。改量和复制仍需明细，预筛不授权写入。不把材料变体当作普通缺项再套一次。
- 每批核原回执与新快照，换页后重新取当前上下文。优先处理 next_action 中的阻塞和资源待核。数量已达标仍要核价源、取费、保存结果及范围。旧版缺少相应命令时报告版本和缺口，不跨版本套用参数。

## 按任务读

先走最贴近当前目标的一条路线，不把表格当必读清单。已核定适用性的单项操作无需重做编审。回执未知时先查诊断和对应命令，不先读效率或数量手册。只做方案或模拟不必读取本机安装配置，也不启动程序。

遇到计价疑问，先按下表查项目资料、适用定额和对应指南，再决定是否请示。已确认的习惯和授权范围内可判断的事项不重复问；证据不足、口径未定或可能影响方案时，带上依据、备选和影响再问。授权与目标不清时不得写入。

| 任务 | 先读什么 |
| --- | --- |
| 安装、升级或首次绑定 | `docs/first-install.md`；然后 `docs/agent-commands.md` 的相应入口 |
| 只读查价、查定额、看预算、单项操作 | `docs/agent-commands.md` 对应小节；精确参数查本机帮助或 `docs/command-reference.md`。按需读其链接，不必读全部专业资料 |
| 编制、模板改造、定额适用性审核 | 先读项目确认的数量、计价和交接资料，再读 `docs/estimating/professional-decisions.md`、`docs/estimating/office-practices.md` 对应部分。要设或复核分部时看单位手册的分部速查，不照抄组数和顺序。新做或改编整份概算、开工路线未定时，读 `docs/estimating/efficiency.md` 的开工选择。若分不清任务目标、需写哪一份文件或是否允许清旧行，先问；仍可只读盘点，不必急着开写 |
| 同类重复搜索、成组复制、集中载价 | 需要提速时读 `docs/estimating/efficiency.md`。复制填量读 `docs/quota-reuse.md` 和 `docs/quantity-input.md` |
| 查缺价、收尾补价、以相近报价补缺 | 补价前读 `docs/estimating/professional-decisions.md` 的收尾缺价段及 `docs/estimating/office-practices.md` 的补价参考线；再按 `docs/agent-commands.md` 查价源、载价。 |
| 填量、公式、变量 | 写前读 `docs/quantity-input.md`；变量另读 `docs/quantity-variables.md` |
| 主材与独立子目难区分、补项、综合拍价、非标构筑物、跨专业借套、含量调整 | 做判断或写入前先读 `docs/estimating/special-topics.md` 中对应主题。资料缺失只列待核，不补造计价规则 |
| 特殊工程、判断不确定或已有相似故障 | 先按主题查 `docs/estimating/cases.md`；回执异常、未知结果或恢复操作先读 `docs/diagnostics.md` |

仓库知识维护与验收在 `docs/skill-knowledge.md`。索引提供阅读时机，不是固定的专业决策树。
