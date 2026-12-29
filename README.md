# 广联达 GCCP7 原生桥 CLI

**0.6.1.dev6 开发预览（Windows x64）**：从 0.5.2 更新，整合更可靠的批次事务与恢复、原厂只读身份校验、完整层级的取费与总投资联查、项目费用选择和设备台账试验、主材/数量和精度证据，以及新增离线迁移审查。完整变化见 [变更记录](CHANGELOG.md)，实机能力限制见 [适用范围](docs/field-readiness.md)。

这是开发预览源码，已验证的范围和试验功能区分明确；不自动安装或替换 0.5.2 稳定版，不承诺任意版本、完整导入导出或独立 GPB7 文件写入。所有原厂写入只允许正常授权的指定测试副本，保留文件指纹、目标身份、间隔校验和原命令证据。

本版原厂实机验证的 E/F/G/H 费率、零价补项后人工/材料/机械费用分摊及同父三级分部支持，均已保存和重新打开核验。

填写工程量先读[工程量输入与回读](docs/quantity-input.md)。操作范围和故障处理见[命令地图](docs/agent-commands.md)。

**面向 AI Agent 的广联达 GCCP7 原生操作底座。** Agent 可以用结构化命令查定额、套入并填写新行的工程量、补项、删除和读回验证。CLI 在 Windows 本机通过版本锁定的 Qt 桥调用 GCCP 自己的业务动作，并记录回执。

**GCCP7 Native CLI** provides native quota lookup, insertion with initial quantity, supplemental items, deletion and audited readback for Glodon GCCP7.

- **Agent 入口**：[命令地图](docs/agent-commands.md) · [主技能](.agents/skills/gccp7-native-cli/SKILL.md) · [llms.txt](llms.txt)
- **开发预览 v0.6.1.dev6**（Windows x64） · 源码更新；稳定版仍见 [下载与校验](https://github.com/capskov/gccp7-native-cli/releases) · [变更记录](CHANGELOG.md) · [诊断与恢复](docs/diagnostics.md)
- **同一入口，按文件类型分流：** 先运行 `gccp --version`（应显示 0.6.1.dev6）。`.GPB6/.GPB7` 走原概算流程；`.GBQ7` 走 [北京 BJ2021 预算兼容流程](docs/bj2021-budget-pilot.md)。预算仅限已验证构建、指定单位、可写测试副本及单条普通 m³ 数字工程量。

整份概算先看[开工路线与工具选择](docs/estimating/efficiency.md)。用[完整联查](docs/estimate-check.md)判断取费和价源能否沿用，再把目标汇成[分批计划](docs/template-plan.md)。单项已确定时直接查对应命令。

0.5 开发版可从已有联查结果[预筛主材变体](docs/quota-reuse.md)，按需读取工料机。

| 入口 | 当前范围 |
| --- | --- |
| `gccp doctor` / `gccp bind` | 检查工具链和六个组件指纹，绑定已经打开的测试工程，构建同进程只读观察器 |
| `gccp catalog search` | 只读检索随包的北京 2025 原厂索引，支持编号、名称、专业和原厂 ID |
| `gccp quota-candidates` | 从当前北京 2025 库按编号或原厂 ID 读取软件候选 |
| `gccp quota-run` | 精确套入、填写新增子目工程量并读回。二级分部按路径执行，自动在读回后结束 |
| `gccp quota-clone` | 复用已套的普通定额，复制一次并逐条向下追加，改零价主材名称、填量并读回 |
| `gccp quota-resources` / `quota-reuse-plan`（开发版） | [按分部成组读取工料机，核对主材变体，导出已有行的改量计划](docs/quota-reuse.md) |
| `gccp template-plan`（开发版） | [整份概算离线规划](docs/template-plan.md)，分单位比较修改与重套，按已核回执推进后续任务 |
| `gccp quota-quantity-batch`（开发版） | [按已审计划预检、批量改量、核验回执和生成回退建议](docs/quantity-workflow.md) |
| `gccp read-open --session`（开发版） | [复用只读会话，联查各单位预算、费用和待取价材料](docs/read-session.md) |
| `gccp quota-supplement` | 打开原生补充子目表单，提交零价工作量并回读，或用 `--check-only` 校验后取消 |
| `gccp quota-short-drive-factor` | 对已选北京 2025 管网 `11-34` 应用短距离标准换算并回读 |
| `gccp quota-delete` | 精确定位单条定额，临时删除或永久删除，识别原生单行确认框 |
| `gccp native-inspect` / `command-status` | 同进程只读快照、审计状态及失败定位 |

原生业务已在一套 GCCP7 x64、工程格式 7.5000.2.4、Qt 5.9.9 和北京 2025 概算环境中实机验证。使用前以 `doctor` 检查匹配的安装路径和组件指纹。当前主流程覆盖既有分部的查项、套入并填量、补项、指定换算、单行删除和回读。另已验证部分已有行改量、分部更名与空分部删除、批量载价和原生保存。新建分部、通用换算和保存后重开仍待扩展。项目独立开发。

## 价格助手

Windows Build 包包含 CLI wheel 和独立报价助手。双击 `price-assistant/GCCP7-Price-Assistant.exe` 可查价，首次打开时选择自己的 SQLite 报价库。安装时在独立环境使用包内实际 wheel 文件名，附加 `[assistant]` 安装报价助手依赖，也可用 `gccp-price-assistant` 启动。AI 通过 `gccp price-apply` 调用同一载价模块。见[价格命令说明](docs/agent-commands.md#人材机载价)。

## 安装和绑定

**新电脑请先走 [一站式安装与验收](docs/first-install.md)**。下载 Windows Build ZIP 后运行其中的安装脚本，无需本机旧底座或旧仓库。命令速查见 [命令地图](docs/agent-commands.md)，完整参数见 [命令参考](docs/command-reference.md)，历史倍数核查案例见 [恢复说明](docs/wangzuo-recovery.md)。

实机操作需要 Windows x64、Python 3.12、已安装且与配置指纹一致的 GCCP7、MSVC x64 工具链、Windows SDK、Qt 5.9.9 x64 MSVC SDK。安装包声明支持 Python 3.12 及以上，本次独立安装验证使用 3.12。北京 2025 原厂子目索引随 CLI 安装，可独立离线检索。用 PowerShell 建立独立环境，从源码安装时运行 `pip install .`。拿到 wheel 时，将该行的 `.` 换成 wheel 的实际路径。

```powershell
python -m venv .venv
$py = Join-Path $PWD '.venv\Scripts\python.exe'
& $py -m pip install .
$gccp = Join-Path $PWD '.venv\Scripts\gccp.exe'
$env:GCCP7_MSVC_ROOT = 'C:\path\to\MSVC\14.44.35207'
$env:GCCP7_WINDOWS_SDK_ROOT = 'C:\Program Files (x86)\Windows Kits\10'
$env:GCCP7_WINDOWS_SDK_VERSION = '10.0.26100.0'
$env:GCCP7_QT_ROOT = 'C:\path\to\Qt\5.9.9\msvc2015_64'
& $gccp doctor
```

在广联达中手工打开你准备的测试工程，进入预算表页面。确认当前文件路径和摘要，建立本地绑定：

```powershell
$workcopy = 'C:\work\test-estimate.GPB7'
$sha = (Get-FileHash -LiteralPath $workcopy -Algorithm SHA256).Hash.ToLowerInvariant()
$binding = (& $gccp bind --state .\state --runtime-root .\runtime --workcopy $workcopy --expected-sha256 $sha) | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw $binding.error.message }
$binding.data | Select-Object project_id, inspector, parents
& $gccp native-inspect --runtime $binding.data.inspector
```

绑定只对选定的已打开工程建立只读观察器。业务调用复用同一 `state` 目录。进程重建后重新绑定，未决命令先核对旧回执。若应用另存或后台保存改变了文件身份，先保留原账本和当前工程，按[诊断说明](docs/diagnostics.md)处理。

`parents` 只列有业务 ID 的顶层分部，可能为空。二级分部的完整名称从预算树读回，套项时从顶层开始逐级传入 `--parent-section`。

预算树从零开始时，先看 [建立一级、二级分部并套定额](docs/budget-sections.md)。

## 单条业务

遇到多种构件适用同一定额时，可先核对既有预算，再用 [定额复用](docs/quota-reuse.md) 批量追加主材变体。是否复用以专业、定额工作内容和计量单位为准。

### 用广联达现场候选套项

按编号读取软件当前库的结果。根据业务选定候选，把四项原样传给执行器。示例值需替换为实际回读值。

```powershell
& $gccp quota-candidates --state ./state --runtime-root ./runtime --project-id $binding.data.project_id --code '目标编号'
& $gccp quota-run --state ./state --runtime-root ./runtime --inspector $binding.data.inspector --project-id $binding.data.project_id --parent-id '实际父项ID' --no-save --quantity 2 --command-id 'live-add-001' --candidate-code '实际编号' --candidate-name '候选完整名称' --candidate-unit '候选单位' --candidate-specialty '候选专业'
```

候选来自广联达现场。套入前会再次核对当前库和唯一精确候选。遇到身份歧义、未知对话框或读回失败，程序阻断或保留原命令待核。北京 2025 管网、市政通用和轨道土建已有代表子目实机回读，具体范围见[实机验证记录](docs/architecture.md)。

### 用随包的原厂索引套项

先查原厂子目 ID，再用它套项。CLI 会核对现场唯一匹配的定额和实际计量单位。索引更新见[定额库工作流程](docs/catalog-workflow.md)。

```powershell
& $gccp catalog search --code 4-102 --specialty 轨道
# 在“整个项目”视图选中目标分部末尾的空白行或上一条定额。
# 将分部名、原厂 ID、数量、单位和命令号换成实际值。
& $gccp quota-run --state .\state --runtime-root .\runtime `
  --inspector $binding.data.inspector --project-id $binding.data.project_id `
  --parent-section '一级分部名称' --parent-section '二级分部名称' `
  --selected-anchor --vendor-id 10413 --expect-unit t --quantity 2 --command-id 'demo-add-001'
```

常规套项核对回执后，由操作者或广联达自身安排保存。二级分部路径自动采用 `--no-save`，旧命令仍可显式传入。使用 `--parent-id` 时显式加 `--no-save` 采用同一流程，省略时保留原有保存行为。目标工程量须为正数，最多四位小数。定额名称和单位以现场回读为准。

### 补充子目

在“整个项目”视图选中目标分部内的一条直接子目。第一次先用校验模式试通表单。确认工程、名称和数量后，正式调用去掉 `--check-only`。

```powershell
& $gccp quota-supplement --state .\state --runtime-root .\runtime `
  --inspector $binding.data.inspector --project-id $binding.data.project_id `
  --parent-section '一级分部名称' --parent-section '二级分部名称' `
  --code '补DEMO-01' --name '经核定的补充子目名称' --unit 套 --quantity 2 `
  --command-id 'demo-supplement-001' --check-only
```

正式调用用广联达原生动作打开表单、填入零价工作量并回读预算，由操作者安排保存。其他业务和回执见[命令地图](docs/agent-commands.md)。

### 单条删除

删除时输入精确父项、编号、名称和单位。示例用 `temporary`，永久删除用 `permanent`。删除命令返回同进程回读，工程保存由操作者安排。

临时删除预检超时会标记为未派发。若命令已派发但结果未确认，保留原命令号和回执，按[诊断与恢复](docs/diagnostics.md)只读核对删除线、预算和合价，再决定下一步。

```powershell
& $gccp quota-delete --state .\state --runtime-root .\runtime `
  --project-id $binding.data.project_id --parent-id 'TEST-PARENT' `
  --code 3-201 --name '实际回读中的完整名称' --unit 个 --mode temporary --command-id 'demo-del-001'
```

同一命令号再次提交相同参数只取回执。超时或返回未知时先查原命令号，不要用新命令号重做：

```powershell
& $gccp command-status --state .\state --command-id 'demo-add-001'
```

## 给智能体使用

Codex 在源码仓库发现唯一主技能 `gccp7-native-cli`。跨项目用 Windows Build 的安装脚本，技能与 CLI wheel 仍分别部署。可说“用 CLI 操作当前广联达概算”或显式选择 `$gccp7-native-cli`。已有旧复用技能时按[技能升级说明](docs/first-install.md#技能升级)移除后再使用新入口。

可以把仓库链接和这条任务交给 Agent：

> 使用 $gccp7-native-cli，在 Windows 本机先核对当前工程和匹配版本，只读检查北京2025管网定额 3-201（DN700）。返回候选身份、目标父项及计划使用的命令。等我确认工程和工程量后再执行套项。

[Skill 知识架构](docs/skill-knowledge.md)说明阅读路线、内容迁移与验收。

`AGENTS.md` 给仓库中的 Agent 提供导航，`llms.txt` 提供适合抓取的短索引。命令地图说明副作用、回执和异常恢复。技能使用本机 `gccp` CLI，运行前需要完成安装和绑定。

## 参与开发

从 [架构和验证记录](docs/architecture.md)了解执行路径。Agent 可使用[主技能](.agents/skills/gccp7-native-cli/SKILL.md)。运行 `python -m unittest discover -s tests/application` 可做离线回归，测试不打开或写入 GCCP。欢迎提交可复现问题、修正和 PR。请提交合成样例与脱敏回执。

本仓库按 **GPL-2.0-or-later** 发布。参见 [LICENSE](LICENSE) 和 [来源与依赖](THIRD-PARTY-NOTICES.md)。
