# 同单位跨分部套项和计价核对

在已绑定的同一单位工程中，把 1 至 5 条新定额按审核顺序追加到一个或多个已有分部。先读完整预算，确认用途、工程量和已有变体。批次只支持最后一条直系子目为非空定额的分部，不能跨单位、覆盖已有子目或替代主材换型。

用 `quota-candidates --vendor-ids` 一次取齐去重后的原厂 ID，核对实机候选、专业和单位。以下是合成的 items.json 示例，数量用自然单位十进制字符串。

```json
[
  {"section":["甲"],"vendor_id":6621,"expect_unit":"个","quantity":"1","item_label":"甲段管件"},
  {"section":["乙","井室"],"vendor_id":6622,"expect_unit":"个","quantity":"2","item_label":"乙段井室管件"}
]
```

`$common` 使用当前 `--state`、`--project-id`、`--runtime-root` 参数。指向原账本、当前 inspector 和当前磁盘摘要。仅在隔离开发版中使用。

```powershell
$batch = @('--inspector',$inspector,'--candidate-evidence',$candidateEvidence,
  '--expected-sha256',$sha,'--section-items','items.json','--item-sections',
  '--selected-anchor','--navigate-anchor','--no-save','--command-id',$newId)
gccp runtime-prepare @common @batch
# 逐项审核 plan，另行填写该计划的 plan_sha256
gccp quota-run @common @batch --review-sha256 $reviewedSha
gccp command-status --state $state --command-id $newId --audit-section
```

同一分部也可统一给 `--parent-section`，从顶层逐级重复，此时 JSON 每项省略 section。每项在当前分部独立分配末尾位置。同一分部同定额同用途拒绝重复。每个子命令单独校验当前预算、控件、会话和磁盘，再由原生桥核对候选、零量插入、填量、重算和工料机。成组执行没有事务回滚。前一步核验失败立即停止。用原账本查看 child_phases 和 verified，核对现场，禁止重放父命令或单独提交子命令。

## 保存与复核

同一批含多项时只预编译一次 Windows 和 Qt 公共头文件。每项的工程、候选、路径、命令号、编译产物与回执单独核验。公共编译输入在本次进程内临时使用，摘要保留在各项的 build-provenance.json。插入新行的行数、位置、身份和空备注在备注操作内一起核验，随后独立读取零量行。单条运行仍走独立编译。

- 需要保存时，在切页前用 `project-save @common --after-section $newId --check-only --command-id $checkId` 做预检。预检不会保存。预算、视图或磁盘身份发生变化都会拒绝。自动保存后重新核对绑定和文件，勿强行复用原计划。
- 套项前保留 `read-open --estimate-review` 的完整输出。套项后按 [概算核查](estimate-check.md) 用 `read-open --recheck-estimate` 联查一次，再运行 `estimate-report --snapshot after.json --compare-with before.json --state $state --section-id $newId`。要求原文件路径、套项前磁盘摘要和唯一匹配的单位预算。不同分部增量分别汇总，工料机按完整五列身份核对汇总增量。百分比、拆行或无法识别的数量保留待核。
- 历史回执通过不代表当前预算匹配。分别看 target_matches、other_budget_changes、价格与取费变化。新增定额合价不包含全部造价变化。切页可能重建控件，离线核验不能授权保存。

## 跨单位一次取价

直接复用联查快照，不需要重新切换每个单位的汇总页。先看 `estimate-report` 中的 `price_targets`。每条记录保留单位路径、汇总行、五列材料身份、数量、原价和价源。主材再列出用到它的分部、定额、备注和用量。空规格、同一材料关联多个无法区分的汇总行、明细合计不符、锁定、未输出等情况留待复核。定额名称里的口径不能直接当作材料规格。

```powershell
gccp price-plan --estimate after.json --period 2026-10 --cache-root $originalPackages --tax-basis ex_tax
```

示例税价口径为除税价，实际以工程为准。使用已有的原厂包、可选市场库和审核过的同单位别名。全工程按五列身份去重查价，再按单位分别保留数量、价源和原价。无可查项目时跳过价库解读，返回 `catalogs_read=false`。输出的 `units[].unresolved` 说明缺价或暂缓原因，`units[].batches` 每组最多 8 项，`references` 与 `items` 逐行对应。

这些结果仅供审核。快照反映采集时的工程，不能代替现场绑定。任何后续调价须核对工程、单位、规格、原报价、期次与税价口径，按[调价流程](agent-commands.md)在对应单位使用现有 CLI 预检，不跨单位合并请求。
