# 新电脑安装与验收

## 新旧版本先做兼容检查

解压 Windows Build ZIP 后，在 PowerShell 先运行 `.\check-compatibility.ps1`，有 Python 3.12 就能查；不需要先装 CLI、Qt、C++ 工具链或 Skill。也可以传 `-GccpRoot` 指定目录，或传 `-Python` 指向已安装的 Python。已装 CLI 的可直接运行 `gccp compatibility`。两种入口都不打开广联达或工程。非默认安装目录用 `gccp compatibility --gccp-root 'D:\Glodon\GCCP\7.0-X64'`，目录应包含 Bin 和 Construction。可在 PowerShell 直接查看 JSON，或用 `gccp compatibility | Out-File -Encoding utf8 gccp-compatibility.json` 保存后自行检查并提交反馈。报告不包含本地绝对路径、工程内容或原始组件哈希。

`component_match_only` 只表示组件匹配，不代表授权、绑定或写入验收；`unsupported_or_incomplete` 和 `components_missing` 不阻止离线查定额或处理已有快照，但不能操作现场工程。

升级后一律用同一个 `gccp` 命令和随包 Skill；先核对 `gccp --version` 与 `gccp doctor`。GPB6/GPB7 走概算，GBQ7 先看 [北京 BJ2021 预算兼容](bj2021-budget-pilot.md)。不要将旧试验目录加入 PATH 或 PYTHONPATH。

从 [GitHub Releases](https://github.com/capskov/gccp7-native-cli/releases/latest) 下载 Windows Build ZIP 和 SHA256SUMS.txt，核对哈希后解压。ZIP 含 CLI、独立查价助手、统一的 GCCP7 Codex 技能和参考文档。安装需要 Windows x64、Python 3.12 x64、已激活的广联达 GCCP7 和 C++ 构建工具。

## 配置

1. 启动广联达，确认自己的概算文件能正常打开。已实机验证的版本为 GCCP7 7.5000.2.4、Qt 5.9.9、北京 2025 概算。不同安装路径可传 -GccpRoot 为包含 Bin 和 Construction 的目录。CLI 仍核验六个组件指纹。
2. 缺 Python 或工具链时，在管理员 PowerShell 执行下列命令。也可先在 Visual Studio Installer 选择 C++ 桌面生成工具、MSVC x64 和 Windows 11 SDK。

~~~powershell
winget install --id Python.Python.3.12 --exact
winget install --id Microsoft.VisualStudio.2022.BuildTools --exact --override "--wait --passive --add Microsoft.VisualStudio.Workload.VCTools --add Microsoft.VisualStudio.Component.VC.Tools.x86.x64 --add Microsoft.VisualStudio.Component.Windows11SDK.26100"
~~~

3. 在 ZIP 解压目录打开 PowerShell 并运行安装脚本。已有 Qt 5.9.9 MSVC 2015 x64 SDK 时可传 -QtRoot，省略 -DownloadQt。便携工具链可传 -MsvcRoot、-WindowsSdkRoot 和 -WindowsSdkVersion。

~~~powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\setup-windows.ps1 -DownloadQt
~~~

安装脚本在 CLI 能通过 doctor 后安装主技能，并写入实际 gccp.exe 路径。重开 PowerShell 和 Codex，让它们读取新的用户工具链变量和技能。

验证 ZIP 时可以用全新安装路径和独立技能目录，例如 `-InstallRoot C:\GccpCliSmoke\cli -SkillRoot C:\GccpCliSmoke\skills -NoPersist`。正常安装采用默认路径。

~~~powershell
$gccp = Join-Path $env:LOCALAPPDATA 'GCCP7-Native-CLI/venv/Scripts/gccp.exe'
& $gccp --version
& $gccp doctor
~~~

## 技能升级

安装脚本检测目标技能目录内的旧版 `gccp7-quota-reuse`。默认提示并停止，不静默删除。确认退役后，用原安装参数加 `-RemoveLegacySkill`：先安装并校验新主 Skill，再删除该目录内身份核实的旧 Skill，不创建归档。旧目录或其内容若含链接则停止，由操作者定位真实来源。

若曾手动在其他 Codex 扫描目录（例如项目级或自定义目录）复制旧技能，先查清来源，再手动移出相应扫描目录；安装器不接触其他工作区。重开 Codex，确认列表只出现主技能。若仅更新 CLI、不装技能，用 `-NoSkillInstall`，旧目录保持原状。

## 首次实机验收

1. 打开测试工程并进入预算书。按 [README](../README.md#安装和绑定) 绑定文件，保留固定 state 和 runtime，保存返回的 project_id 和 inspector。
2. 先用 native-inspect 完整回读，再用 quota-candidates 核实实际候选。用 runtime-prepare 验证目标分部和定额。成功后对单条套项核对名称、表达式、计价量、合价和工料机。
3. 关闭测试工程再打开，重跑回读并核对同一条数量和合价。预检失败见 [诊断与恢复](diagnostics.md)。按原命令号处理未决回执。另见 [逐条命令参数](command-reference.md) 和 [西王佐恢复](wangzuo-recovery.md)。

独立查价可打开 ZIP 中的 price-assistant/GCCP7-Price-Assistant.exe，选择自己的市场价 SQLite。工程、报价库和现场账本由使用者在本机保存。

## 启动、打开工程和弹窗

1. 开启广联达概算计价，打开目标 GPB7。等加载完成并进入需要处理的单位工程预算书。
2. 若打开过程中出现提示，先读窗口标题、提示正文和按钮。文件只读、工程冲突和定额库注册提示会影响后续能力。根据提示处理后再用 doctor、bind 和 native-inspect 核对窗口、单位工程及预算表。
3. 若提示出现在写操作后，先查 command-status 和原 IPC。待核、无派发、已派发及已保存由回执和回读共同判断。界面关闭提示后也要重新回读，沿用原命令的核销流程。
4. 人材机批量载价的“应用修改”确认由价格流程核对原生提示并操作。遇到含义不同的对话框，保留画面、原命令号和当前数据，按诊断说明处理。

已安装技能中的 references/local-installation.md 记录 gccp.exe 的完整路径。自检会输出实际加载模块、版本和组件指纹匹配数。Qt、MSVC 和 Windows SDK 采用安装时解析的路径。若使用自定义目录，可在安装脚本中传入相应参数，路径须指向真实的 x64 工具链。支持的应用构建以随包的完整指纹为准。
