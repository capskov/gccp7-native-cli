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

## 先守住执行范围

- 确认授权的工程、单位工程、预算书、目标分部和当前行。未要求业务写入时保持只读；实机验证只使用授权测试工程。首次执行先核对 `gccp --version`、`gccp doctor` 和实际命令帮助；安装路径优先查同级 `references/local-installation.md`（如有）。不同版本或不明确的能力不猜。
- 写入沿用绑定身份、运行目录和账本，每个动作保留原命令号及前后读回。对象不唯一、现场不符或结果未知时停止当前写入，按诊断核对；不绕过保护、不重发。保存与写入分开，以实际回执为准。
- 填量、改含量、改价是不同字段。填量前查数量规则；不能把定额显示量当作自然量传入。界面只用于查看、取证或操作手册明确要求的原生步骤，不用连续点屏替代 CLI。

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
