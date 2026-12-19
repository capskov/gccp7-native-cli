# 北京 BJ2021 预算兼容实验

基于 207c92c 的 GCCP7 Native CLI 0.3.4，在单独目录开发 0.3.4+budget.1。未替换默认 gccp。功能状态如下。

|环节|实测状态|
|---|---|
|GBQ7 归档及主程序识别|北京模板 7.5000.2.3、文件类型 2500、GYS64 及六组件校验通过|
|概算兼容|GPB7 文件类型 1000、GBE64 预检通过，原 0.3.4 仍独立部署|
|预算现场绑定|授权错误 -516 后没有可用的目标窗口，现场绑定未完成|
|改量、保存、重开|仅有开发代码和离线校验，未在 GYS64 实机通过|

## 本地预检

在项目目录运行。仅对可信、经授权的测试副本操作。示例不建立会话、不修改工程，不会启动广联达。请用原件创建副本时记录的 SHA-256，若文件升级而发生变化，必须另行核对实际版本、备份和造价。不要将当前摘要直接当作已核对的原始摘要。

~~~powershell
$env:PYTHONPATH = (Resolve-Path -LiteralPath '.\src').Path
$py = (Resolve-Path -LiteralPath '..\gccp7-native-cli-inputs\cli-env\Scripts\python.exe').Path
& $py -B -m gccp_foundation --version
& $py -B -m unittest discover -s tests/application
& $py -B -m gccp_foundation bind --check-only --workcopy $copy --expected-sha256 $reviewedHash --state $state --runtime-root $runtime
~~~

PYTHONPATH 仅限该开发终端，结束后关闭此终端，不更改用户环境变量。在新的普通终端运行 gccp --version 应仍为 0.3.4。

## 恢复授权后的实机顺序

1. 在已授权的广联达预算计价程序中打开指定测试副本。用开发版 read-open 核查当前单位、预算书列和整表。先确认当前选中的工程树叶节点和表结构。缺少任何字段即停止，不将概算表结构假定为预算表结构。
2. 对应的 bind 增加 --budget-unit 参数，值为当前单位工程的完整名称。绑定先以独立只读观察核对选中单位及完整表，再用原有绑定读回同一进程、同一预算。预算实验不支持刷新已有基准、价格汇总或复用已注册副本。
3. 仅测试一条唯一的普通 m3 数字自然量。沿用 quota-quantity 的原路径、编号、名称、备注、原表达式和唯一命令号先预检。以已有 CLI 执行改量，验证单次派发及整表。单位变化或预算表变化将阻止继续操作。失败或未知回执先核对 command-status，不能重发。
4. 通过原厂费用视图复核单位工程和项目级费用。project-save 预检要求存在同会话已核验的改量结果及相同预算快照。保存后核对原路径、文件结构和回执，另用 LiteCost 核对预算副本，再由原厂重开复核。任一环节失败均不交付。

本分支不包含授权服务变更、原厂组件或工程样本。未对其它版本的预算程序、倍率单位、批量写入或资源调价开放入口。
