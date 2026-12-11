---
name: gccp7-native-cli
description: 当用户说“用 CLI 操作”“原生桥”“中间桥”，或要求在当前广联达 GCCP7 概算中查定额、套定额、填量、补项、删项时，使用 Windows 本机 gccp 命令执行和核对。Use for Glodon GCCP7 estimate operations through its native CLI.
---

**沿用 0.3.3 的实机验证范围：数字自然量入口可用；`quota-formula`及`quota-supplement --fee-components`均在派发前禁用。补项先以零价插入，再用已验证的`material-edit --field quota-price`填单价。原生单价分摊确认按原命令续接，不重复设置。**

故障事实、恢复边界与尚未验收项见[数量与定位复盘](references/docs/incident-quantity-selection.md)。

# GCCP7 原生桥 CLI · 0.3.5

**强制：先选左侧正确单位工程，再进预算书，核对工程、分部、定额行和【工程量公式／工程量表达式】栏。公式按实际基础单位填写，不预除10、100等定额倍数，由广联达自动换算。**

105㎡公式填`105`，10㎡定额显示10.5，100㎡定额显示1.05；10m缘石公式填`10`，10m定额显示1。每次保留公式输入、单位、显示量和合价的回读，核对非目标预算不变。原命令未知时只核对，不重发、不去掉选中定位或数量保护。

**建议：默认数字；换单位、合并同材料几行时，使用已验收的可选四则算式入口并与数量表逐项对应，小计可追溯。** 未验收功能不得冒称支持，也不阻塞正常数值报价。

`quota-run --quantity`及`quota-quantity --value`写预算公式栏；当前CLI数字参数尚不接受原算式字符串，软件原式保留于计量依据，不能声称已通过CLI输入原式。`--expected`传旧公式而非旧显示量。资源`content`是定额含量；补项`quota-supplement --quantity`走补充子目表单，均与普通定额公式栏不同。

**工程量变量：**在目标单位工程的「预算书 → 工程量明细」右侧白色自定义区新增变量，不修改系统或已有变量。输入原自然量乘系数，初值取 1，回读量价一致再调整；不同单位工程不假定共享。CLI 用 `quantity-variables --reference-name` 查找当前预算中的引用、用 `--require-new-name` 确认无重名并核回读；它不代写变量和表达式。详见随包文档 `references/docs/quantity-variables.md`。只调人工或机具时走资源换算，不乘整条工程量。
首次加载时向用户说明本技能对应 GCCP7 原生桥 CLI 0.3.5，并用实际执行的 gccp --version 核对，出现版本差异时明确说明。

## 首次接手

已有安装时直接运行安装说明中的 gccp.exe。没有安装时先读同级 `references/docs/first-install.md`，按 Windows Build 安装脚本安装。随后运行 `gccp --version` 和 `gccp doctor`。doctor 通过后，在广联达打开授权的 GPB7，切到预算书，按命令地图绑定并回读。一直复用这一份账本、项目 ID 和运行目录。

完整参数见 `command-reference.md`。优先读取命令地图的一条对应流程，遇到具体错误再查诊断。

在 Windows PowerShell 调用 `gccp`。若同级 `references/local-installation.md` 存在，优先用其中的本机可执行文件及工具链配置。运行 `gccp --version`，用各子命令的 `--help` 核实当前版本支持的参数。具体示例读命令地图和 README。独立安装时它们在本技能的 `references/docs/agent-commands.md` 和 `references/README.md`，仓库内见[命令地图](../../../docs/agent-commands.md)和[快速开始](../../../README.md#安装和绑定)。

单价用 `price-view` 读“人材机汇总”的全部正用量零价项。先离线比对广材助手本地的房建、京标价协，再查现有外挂报价。可比规格按品牌偏好及合理范围内的较高报价选取，保留报价原值。用 `price-apply` 连续载入，每批只确认一次。根据命令地图处理回读、自动保存后的重绑和 `project-save --price-summary`。更新信息价时按月份用 `price-catalog --period --copy-packages` 从广材助手本地缓存复制两份原包，并核对载价回执里的价源、型号、供应商及报价时间。

1. **确认工程。** 用 `doctor`、`bind` 连接用户指定且已打开的工程，复用原 `--state`，保留 `project_id` 和 `inspector`。用 `native-inspect` 确认预算树、父项和已有数量。用户授权当前工程时就在该工程操作。
2. **查定额。** 用 `catalog search` 查随包的北京 2025 原厂索引，按编号、完整名称和专业选 `vendor_id`。用 `quota-candidates --vendor-id` 核对现场单位。索引缺项时可用 `quota-candidates --code` 查现场精确候选。
3. **套项并填量。** 用一条 `quota-run --vendor-id … --expect-unit … --quantity … --command-id …`，带同一工程的 `--state`、`--runtime-root`、`--inspector`、`--project-id`。顶层传 `--parent-id`，按默认工作流加 `--no-save`。二级分部按真实名称逐级传 `--parent-section`，加 `--selected-anchor`，该模式自动在读回后结束。跨分部定位可用 `--navigate-anchor`。先检查同一用途是否已套；确有独立计量用途时用 `--item-label` 写入备注。常规套项保留原厂定额名称，CLI 追踪码写入备注。
4. **按业务选择已有命令。** 先用 `section-insert` 建分部，传 `--child` 建二级分部，再按返回路径用 `section-rename` 命名。空分部用 `section-insert --quota-anchor` 建首条锚点。找不到同做法或可明确换算的定额时，用 `quota-supplement`，在“整个项目”中选中分部内的直接子目，首次可用 `--check-only` 验证表单。单条删除用 `quota-delete`，核对完整身份和删除模式。特殊换算或调价后刷新绑定查命令地图。用 quota-quantity 修改存量工程量，用 section-delete 删除空分部。
5. **读回和收尾。** 核对回执里的分部、编号、单位、数量和工料机。图纸已明确型号的主材逐条回读品名、规格和用量。用户要求保存时用 project-save，核对原路径的保存回执、CRC 和 SHA-256。遇到超时、退出或意外对话框，停止继续写入，保留原账本和命令号，用 `command-status` 和只读快照核对，把结果和疑点交给操作者判断。

已有预算核查或同一定额有多种主材时，可加载同目录的 `gccp7-quota-reuse` 技能，用 `quota-clone` 整行复制、向下粘贴、改主材名称并填量。只读核查用 `quota-reuse-plan`。

业务动作优先使用上述 CLI。界面仅用来确认预算视图、定位选区、观察弹窗、取证或验证新增的原生动作。缺命令或遇到故障时，先核对 `--help` 和诊断文档，再补 CLI 入口或如实标明缺口。

首套后用 `material-edit --field name` 完善主材品名及型号，型号可随品名填写，例如“球墨铸铁全盘三通 DN250×100”。同类主材复用时为每个变体填写实际品名及型号。借套说明写在备注。先读回预算行和父定额身份，可用 `--check-only` 确认字段可编辑。
