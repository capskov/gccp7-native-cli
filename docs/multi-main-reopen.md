# 原厂多主材套项重开核对

用于一条原厂标准定额自带两条以上主材的场景。现有 quota-run 只按所选定额新增父项，material.confirm 确认此次套项带出的材料。它们都不能给原有父项加一行自定义主材。quota-clone 是复制整项，material-edit 是改已有行。不得在自动化中混用。

1. 用 quota-run --no-save --audit 留存经原生查询选定的套项与读回证据。核实分类、工程量、含量、旧价带入和旁项。另用普通 project-save 保存一次。
2. 关闭该试件。新进程从相同路径重新打开，用 read-open --unit-budget 保留该单位预算书 budget.json。重新绑定，精确定位本次套项，保存 native-inspect --runtime 的完整 detail.json。
3. 用原账本只读对账，命令的最后三个参数依次为保存命令号、预算书和已选父项的工料机快照。

```
gccp command-status --state ORIGINAL_STATE --command-id INSERT_ID --audit-multi-main SAVE_ID budget.json detail.json
```

按 UTF-8 保存输出供 LiteCost 的 main_insert_review 使用。只读 sqlite，不能执行保存、恢复写入、审批价格。原账本须可核验原先的套项与保存，存档仍在原位置。检查完整预算摘要、选中父项、资源读回、跨进程身份和时间。行路径仅在相同预算全表记录对齐后使用。当前仅接受完整列相同、主材完整编码互异的结果。新进程是调用方提供的读回快照，不提供文件来源认证。显示两条主材不能证明各自有独立资源号，须再核 GPB7 关联图。
