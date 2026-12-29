# 双单位迁移预演

将本仓 src 和配对的 LiteCost 加入 PYTHONPATH。离线运行以下命令，不启动原厂程序。

```powershell
python -m gccp_foundation.application.native_migration_preview twin.lcwork before.GPB7 review.json decisions.json plan.json
```

plan.json 可以是 LiteCost --batch 的完整成功输出。重新从其余输入生成清单，比对摘要并校验报价来源、期次、含税与不含税、单位、完整身份、原价、现数量、锁定和 E/F/G/H 费表公式。输出每单位独立的单行请求候选和未决项。当前 native-direct 每次只接受一个目标，不能把整个清单当作一次派发，也不能自动续发结果未知的命令。

现场仍须核同一独立副本、完整单位路径、当前可编辑性和已批准范围。用安装版 gccp 的已有 price-apply、fee-rate-edit、project-save 门槛。原价来源可能转为自行询价，原报价须留存。若保存预检出现 save_action_not_unique，先查原回执及落盘指纹，仅在确认只是预检、业务派发为零、没有任何未决命令后，复读费用与预算视图再确定是否具备首次保存条件。QuickAccessSave 可见性只作提示，实际门槛仍为原生桥预检。重开后走 read-open --fee-transfer-review 比较项目和单位两种口径。

本预演没有原厂派发功能，不提供建设其他费写入、强制补充可选措施或自动审批。
