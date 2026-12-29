# 保存回执迟到的只读核对

适用于普通 GPB7 预算书 project-save 在原回执读取 PermissionError 后保持 armed_unknown 的特定场景。保留原账本、原运行目录、保存后原路径文件，并在独立新进程用相同组件打开相同字节的副本，对同一单位执行 read-open --unit-budget 留存 JSON。

```
gccp command-status --state ORIGINAL_STATE --command-id ORIGINAL_SAVE_ID --audit-late-save REOPEN_JSON
```

只读 SQLite mode=ro，不初始化 Ledger，不绑定窗口、不派发。核对原命令摘要、存储证据哈希及会话、原 save.check 与唯一 save、意图、nonce、进程、窗口、组件、时间、原厂一次派发、文件变更、异进程预算书全行投影。结果 late_save_evidence_correlated 仅为证据符合，不能证明所有单位工程或隐藏字段，也不能证明其他进程从未改过磁盘。不更新账本，不允许自动重放或继续在原未决绑定中写入。工作副本或证据已经变更时不要伪造或搬移文件以消除差异。

## 已有非零调价门槛

price-apply --native-direct 对单条已审报价支持 expected_current 的旧价、数量和来源；历史试价入口限制与此不同。原报价、税价、单位和身份须逐项复核，不能由改价需求生成虚假市场依据。保存前若汇总页 project-save --check-only --price-summary 提示 save_action_not_unique，须确认仅预检且派发数为零，记录实际 enabled_save_action_count。确认价格已核、无未决命令且文件未变后，可用 price-view --view 预算书 回到预算，重新预检普通 project-save。已派发或结果不明时禁止走第二条保存路径。重开后核对全表与原价源。
