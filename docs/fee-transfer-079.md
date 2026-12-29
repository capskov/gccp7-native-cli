# LC-M1M2-A5-079 · 先核迁移条件，再采集原厂证据

使用匹配的私有源码候选，原厂操作仅限合法授权隔离试件。不向生产安装引入 LiteCost 依赖。使用前先看版本、doctor、compatibility 和帮助。命令行示例里的 gccp 指当前候选的 python -m gccp_foundation。PYTHONPATH 指向受信任的 LiteCost 仓根及 Native 仓 src。

## 源稿和受方核对

在匿名证据目录内可执行以下只读命令。旧预检不带新参数时输出保持不变。费率、工程树及同码多项的适用范围见配对仓 FEE-TRANSFER.md。

```text
gccp handoff-preflight --handoff earth.json --source synthetic.lcwork --fee-target final.GPB7 --fee-target-sha256 6dcfe71a8d8b3bda5a6d24d251f3413efa70fa09a401e2e478f64e9ed430c093
```

来源整包必须与同 SHA 工作稿按本版重新导出的内容相符，允许文件基名脱敏。检查 data.fee_transfer 的 profile、graph、additions、projection、project、inventory、audit.blockers。该命令不会修改工程。合法取得独立后档和新指纹后追加 --fee-after 及 --fee-after-sha256。只给后档或沿用前档拒绝。此入口不核准正式取费。

## 同一进程的结构化观察

```text
gccp read-open --workcopy COPY --runtime-root RUNTIME --expected-sha256 SHA256 --fee-transfer-review
```

限北京概算 7.5000.2.4，初始要求选中完整的单单位预算书，工程树为根、一个单项、一个单位。使用既有只读导航操作，联查预算书、费用汇总、全部人材机和单项造价，采集措施页，再到根节点采集建设其他费和概算汇总，最后核回原预算与资源表。导航会更换选中视图，失败时可能停在最后一个已观察页面。遇身份变化、弹窗、歧义或未知结果，保留运行目录并先核对当前现场。未在本轮实体原厂执行组合采集。建设其他费保留原表和可见动作列表，未核对界面明细结构。

如已在措施页选中待观察的行，可在原有 read-open 上不指定导航目标。measure_context 仅返回当前选中路径和 GBEMeasureGridFrame 下的动作状态。注意同名“插入”动作存在于多种视图。Measure_InsertMeasureItem 在安全分支可用也不能证明其他总价措施分支可用。无动作触发，无业务写入。

## 保存重开验证

已持有真实已成功的保存回执、原回执列出的三个 IPC 文件和新进程的组合联查时，下面入口重放只读检查。短横线表示用同一联查内的措施和根页。分开采集时仍支持 078 命令。

```text
python -m gccp_foundation.application.native_transfer_evidence FILE SAVED_JSON COMBINED_JSON - CHECK_RESULT SAVE_RESULT INSPECT_RESULT --inspection
```

18 列读数先逐项核综合单价和综合合价，再按实际列名读取措施类别。16 列单独按该布局核对。compare_columns 不补列、不伪造专业名称。profile_observation 将已知的四处分组专业与档内配置分开核对。专业空白和矛盾均不授予任何写入权限。当前只有前后档、同指纹回执、跨进程证据三者一起才能确认已观察范围。

[广联达旧版建设其他费帮助](https://aecore.glodon.com/doc/GCCP5/b878274f407d48b69f0ac864b946c511)提及 Excel 导入。未证实北京 2025 概算当前版本支持相同字段、公式和父子关系，不将旧版操作作为 7.0 能力。
