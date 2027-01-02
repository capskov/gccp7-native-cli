# CLI 参数参考

数量参数的业务语义见[工程量输入与回读](quantity-input.md)，使用及限制见[命令地图](agent-commands.md)。

帮助块由 `python tests/packaging/command_reference.py --update` 从源码 CLI 生成。业务副作用、搭配及故障恢复见 [命令地图](agent-commands.md)。

## gccp doctor

~~~text
usage: gccp doctor [-h]

options:
  -h, --help  show this help message and exit
~~~

## gccp bind

~~~text
usage: gccp bind [-h] --state STATE --runtime-root RUNTIME_ROOT --workcopy WORKCOPY
                 --expected-sha256 EXPECTED_SHA256 [--check-only] [--budget-unit BUDGET_UNIT]
                 [--refresh-from-inspector REFRESH_FROM_INSPECTOR]
                 [--reviewed-budget-sha256 REVIEWED_BUDGET_SHA256] [--accept-price-updates]
                 [--price-summary]

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --workcopy WORKCOPY
  --expected-sha256 EXPECTED_SHA256
  --check-only          Check archive, host, window and read-only ledger identity; no binding or
                        writes
  --budget-unit BUDGET_UNIT
                        GBQ7 only: exact current BJ2021 budget unit name
  --refresh-from-inspector REFRESH_FROM_INSPECTOR
                        Refresh the same open project after a disk replacement with unchanged
                        verified budget
  --reviewed-budget-sha256 REVIEWED_BUDGET_SHA256
                        Explicit digest of the reviewed live budget headers and rows
  --accept-price-updates
                        With --refresh-from-inspector, accept operator-confirmed price-only
                        changes
  --price-summary       Bind from the native resource summary
~~~

`--check-only` 采用版本化只读入口身份契约（`entry_contract_version="gccp.entry-identity.v1"`）：不创建状态目录、不写账本、不派发业务或保存动作（`business_dispatches=0`、`save_dispatches=0`、`authorizes_actions=false`、`write_ready=false`）。当目标已唯一打开时，在 `target_identity` 返回可交叉核验的程序信息、精确窗口标题/HWND、PID/`created_filetime`、只读账本会话一致性及 `document_fingerprint`/`project_fingerprint`；目标未打开、歧义、禁用、宿主不符、身份不全或账本存在漂移/未决命令时返回阻断或失败，不把仅 `window=open` 视为就绪。

## gccp catalog

~~~text
usage: gccp catalog [-h] {inspect,search,apply-review,vendor-index} ...

positional arguments:
  {inspect,search,apply-review,vendor-index}
    vendor-index        Read or export the Beijing 2025 subitem index

options:
  -h, --help            show this help message and exit
~~~

## gccp quota-candidates

~~~text
usage: gccp quota-candidates [-h] --state STATE --runtime-root RUNTIME_ROOT --project-id
                             PROJECT_ID
                             (--code CODE | --vendor-id VENDOR_ID | --vendor-ids VENDOR_IDS [VENDOR_IDS ...] | --entry-id ENTRY_ID | --query-status | --close-query)
                             [--db DB] [--allow-partial]

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --project-id PROJECT_ID
  --code CODE
  --vendor-id VENDOR_ID
                        Use an ID from the bundled Beijing 2025 export
  --vendor-ids VENDOR_IDS [VENDOR_IDS ...]
                        Verify 1-20 IDs (up to 12 searches) in one query window
  --entry-id ENTRY_ID   Use a reviewed SQLite entry as the lookup starting point
  --query-status        Inspect the current native query window without writing
  --close-query         Close one verified native query window and verify the budget
  --db DB
  --allow-partial       For --vendor-ids only: keep verified groups, explicitly defer incomplete
                        groups; no relaxed evidence
~~~

## gccp read-open

~~~text
usage: gccp read-open [-h] --workcopy WORKCOPY --expected-sha256 EXPECTED_SHA256 --runtime-root
                      RUNTIME_ROOT
                      [--fee-transfer-review | --estimate-review | --recheck-estimate JSON | --session | --unit-path UNIT_PATH | --unit-budget EXACT_NAME | --unit-budgets JSON | --compare-units JSON | --tab TAB | --ribbon RIBBON]

options:
  -h, --help            show this help message and exit
  --workcopy WORKCOPY
  --expected-sha256 EXPECTED_SHA256
  --runtime-root RUNTIME_ROOT
  --fee-transfer-review
                        Read one or two sibling BJ2025 units, measures, other expenses and root
                        summary; restore budget
  --estimate-review     Reconcile sibling budgets, fees, all-resource summaries and project amount
  --recheck-estimate JSON
                        Revisit every estimate view against a previous full review
  --session             Read bounded UTF-8 JSON lines for live views, estimates and snapshot
                        queries
  --unit-path UNIT_PATH
                        Exact hierarchy name; repeat for each level
  --unit-budget EXACT_NAME
                        Select the exact unit path, then verify its budget; repeat for each level
  --unit-budgets JSON   Read 1-12 distinct full unit paths in order from a JSON array of arrays
  --compare-units JSON  Revisit units in a previous full read-open result and compare budget rows
  --tab TAB             Unique visible enabled tab text; unavailable views are rejected
  --ribbon RIBBON       Unique ribbon page title in the fingerprint-verified Qtitan host
~~~

## gccp native-inspect

~~~text
usage: gccp native-inspect [-h] --runtime RUNTIME

options:
  -h, --help         show this help message and exit
  --runtime RUNTIME
~~~

## gccp price-native-download

~~~text
usage: gccp price-native-download [-h] --source {association,construction,highway} --period PERIOD
                                  [--window-handle WINDOW_HANDLE] [--text TEXT]

options:
  -h, --help            show this help message and exit
  --source {association,construction,highway}
  --period PERIOD       Price issue YYYY-MM
  --window-handle WINDOW_HANDLE
                        Exact GCCP7 MainWindowHandle (required if absent locally)
  --text TEXT           Return up to five already verified matching quotes
~~~

只下载并回读指定来源和月份的广材原厂包；缺包时要求准确的 GCCP7 窗口句柄。详见[操作说明](native-price-download.md)。

## gccp price-catalog

~~~text
usage: gccp price-catalog [-h] [--package PACKAGE] [--source {association,construction,highway}]
                          [--period PERIOD] [--cache-root CACHE_ROOT]
                          [--copy-packages COPY_PACKAGES] [--text TEXT]
                          [--association ASSOCIATION] [--market MARKET]
                          [--assistant-library ASSISTANT_LIBRARY]

options:
  -h, --help            show this help message and exit
  --package PACKAGE
  --source {association,construction,highway}
                        Read one native source independently, with --period
  --period PERIOD       Read both original local packages for YYYY-MM
  --cache-root CACHE_ROOT
  --copy-packages COPY_PACKAGES
                        Snapshot both original package folders to a new folder
  --text TEXT           Filter by material name or specification
  --association ASSOCIATION
  --market MARKET
  --assistant-library ASSISTANT_LIBRARY
                        Create a merged copy readable by the existing assistant
~~~

指定 `--source {association,construction,highway} --period YYYY-MM` 时独立读取一种原厂包；可加 `--cache-root` 和 `--text`，不需要其余两种包。

## gccp price-plan

~~~text
usage: gccp price-plan [-h] (--capture CAPTURE | --estimate ESTIMATE) [--package PACKAGE]
                       [--period PERIOD] [--cache-root CACHE_ROOT] [--association ASSOCIATION]
                       [--market MARKET] [--aliases ALIASES] --tax-basis {ex_tax,incl_tax}

options:
  -h, --help            show this help message and exit
  --capture CAPTURE     Current single-unit price-view
  --estimate ESTIMATE   Complete estimate review for all units, offline
  --package PACKAGE
  --period PERIOD       Read both original local packages for YYYY-MM
  --cache-root CACHE_ROOT
  --association ASSOCIATION
                        Reviewed rows from an official association issue
  --market MARKET       Read the existing pricing assistant database
  --aliases ALIASES     Reviewed same-unit alternatives and preferred brands
  --tax-basis {ex_tax,incl_tax}
~~~

## gccp price-view

~~~text
usage: gccp price-view [-h] [--view {预算书,人材机汇总,controls}] --state STATE --runtime-root
                       RUNTIME_ROOT --project-id PROJECT_ID

options:
  -h, --help            show this help message and exit
  --view {预算书,人材机汇总,controls}
  --state STATE
  --runtime-root RUNTIME_ROOT
  --project-id PROJECT_ID
~~~

## gccp price-apply

~~~text
usage: gccp price-apply [-h] [--basis-sha256 BASIS_SHA256] --command-id COMMAND_ID --request
                        REQUEST [--trial-history TRIAL_HISTORY] [--native-direct]
                        [--assistant-root ASSISTANT_ROOT] [--check-only | --select-only] --state
                        STATE --runtime-root RUNTIME_ROOT --project-id PROJECT_ID

options:
  -h, --help            show this help message and exit
  --basis-sha256 BASIS_SHA256
                        Pin bound single-unit GPB7 for LiteCost percentage checks
  --command-id COMMAND_ID
  --request REQUEST
  --trial-history TRIAL_HISTORY
                        For a provisional zero-price trial only, verify a LiteCost history.json
                        entry
  --native-direct       Set one reviewed market price through the native model
  --assistant-root ASSISTANT_ROOT
                        Existing Guangcai quotation adapter checkout
  --check-only
  --select-only         Select one reviewed resource for the pricing assistant
  --state STATE
  --runtime-root RUNTIME_ROOT
  --project-id PROJECT_ID
~~~

## gccp price-reconcile

~~~text
usage: gccp price-reconcile [-h] [--basis-sha256 BASIS_SHA256] --state STATE --command-id
                            COMMAND_ID [--refresh-view | --confirm-staged]

options:
  -h, --help            show this help message and exit
  --basis-sha256 BASIS_SHA256
                        Pin bound single-unit GPB7 for LiteCost percentage checks
  --state STATE
  --command-id COMMAND_ID
  --refresh-view
  --confirm-staged
~~~

## gccp template-plan

~~~text
usage: gccp template-plan [-h] --estimate ESTIMATE (--draft | --request REQUEST)
                          [--emit-plan | --emit-section-items] [--snapshot SNAPSHOT]
                          [--review-sha256 REVIEW_SHA256] [--expected-sha256 EXPECTED_SHA256]
                          [--project-id PROJECT_ID] [--after-estimate AFTER_ESTIMATE]
                          [--after-command AFTER_COMMAND] [--state STATE]

options:
  -h, --help            show this help message and exit
  --estimate ESTIMATE   Full estimate review before this stage
  --draft               Collect unambiguous ordinary quota identities
  --request REQUEST     Reviewed target units and quantities
  --emit-plan           Export only the next reviewed quantity batch
  --emit-section-items  Export the reviewed first insertion batch for live candidate checks
  --snapshot SNAPSHOT   Fresh inspection of the next unit
  --review-sha256 REVIEW_SHA256
  --expected-sha256 EXPECTED_SHA256
  --project-id PROJECT_ID
  --after-estimate AFTER_ESTIMATE
                        Full estimate after the first planned phase
  --after-command AFTER_COMMAND
                        Completed quantity or section batch to verify, never replay
  --state STATE         Read the original ledger for phase verification
~~~

见[整份概算规划](template-plan.md)。仅离线处理，导出改量和核验完成批次均需原请求。

## gccp quota-reuse-plan

~~~text
usage: gccp quota-reuse-plan [-h] (--capture CAPTURE | --estimate ESTIMATE)
                             [--unit-path UNIT_PATH] (--request REQUEST | --draft)
                             [--resources RESOURCES] [--project-id PROJECT_ID]
                             [--expected-sha256 EXPECTED_SHA256] [--emit-plan]

options:
  -h, --help            show this help message and exit
  --capture CAPTURE     JSON output of native-inspect
  --estimate ESTIMATE   Screen existing materials against a full estimate offline
  --unit-path UNIT_PATH
                        Exact estimate unit path, repeat for every level
  --request REQUEST     JSON quota and material variants to review
  --draft               Draft variants with one unique main material per row
  --resources RESOURCES
                        Successful quota-resources envelope. Repeat only for read-only estimate
                        screening
  --project-id PROJECT_ID
                        Reviewed project for grouped reuse
  --expected-sha256 EXPECTED_SHA256
                        Reviewed disk SHA256 for grouped reuse
  --emit-plan           Export only a fully resolved quantity plan
~~~

旧版单行核查只传 --capture 和 --request。成组模式另传 --resources 及工程号、文件摘要。--draft 起草请求，--emit-plan 从已核请求导出标准改量计划，详见[复用说明](quota-reuse.md)。

## gccp quota-clone

~~~text
usage: gccp quota-clone [-h] --state STATE --runtime-root RUNTIME_ROOT --inspector INSPECTOR
                        --project-id PROJECT_ID --command-id COMMAND_ID --code CODE --quota-name
                        QUOTA_NAME --unit UNIT --material-code MATERIAL_CODE
                        [--material-name MATERIAL_NAME] [--quantity QUANTITY]
                        [--variants VARIANTS] --parent-section PARENT_SECTION

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --inspector INSPECTOR
  --project-id PROJECT_ID
  --command-id COMMAND_ID
  --code CODE
  --quota-name QUOTA_NAME
  --unit UNIT
  --material-code MATERIAL_CODE
  --material-name MATERIAL_NAME
  --quantity QUANTITY
  --variants VARIANTS   JSON array of material_name and quantity pairs, copied from one source
  --parent-section PARENT_SECTION
~~~

## gccp quota-clone-reconcile

~~~text
usage: gccp quota-clone-reconcile [-h] --state STATE --command-id COMMAND_ID

options:
  -h, --help            show this help message and exit
  --state STATE
  --command-id COMMAND_ID
~~~

## gccp quota-add

~~~text
usage: gccp quota-add [-h] [--db DB] --runtime RUNTIME --request REQUEST --state STATE

options:
  -h, --help         show this help message and exit
  --db DB
  --runtime RUNTIME
  --request REQUEST
  --state STATE
~~~

## gccp command-reconcile

~~~text
usage: gccp command-reconcile [-h] [--db DB] --runtime RUNTIME --request REQUEST --state STATE
                              [--inspector INSPECTOR] [--review-expression REVIEW_EXPRESSION]

options:
  -h, --help            show this help message and exit
  --db DB
  --runtime RUNTIME
  --request REQUEST
  --state STATE
  --inspector INSPECTOR
                        Bound read-only inspector for an initial inspection timeout
  --review-expression REVIEW_EXPRESSION
                        Reconcile an already corrected scaled area expression against the original
                        dispatch
~~~

## gccp runtime-prepare

~~~text
usage: gccp runtime-prepare [-h] [--db DB] --state STATE --inspector INSPECTOR --runtime-root
                            RUNTIME_ROOT --project-id PROJECT_ID --command-id COMMAND_ID
                            (--quantity QUANTITY | --section-items SECTION_ITEMS)
                            [--expected-sha256 EXPECTED_SHA256]
                            (--parent-id PARENT_ID | --item-sections | --parent-section PARENT_SECTION)
                            [--selected-anchor] [--navigate-anchor] [--entry-id ENTRY_ID]
                            [--vendor-id VENDOR_ID] [--library-root LIBRARY_ROOT]
                            [--expect-unit EXPECT_UNIT] [--candidate-evidence CANDIDATE_EVIDENCE]
                            [--item-label ITEM_LABEL] [--candidate-code CANDIDATE_CODE]
                            [--candidate-unit CANDIDATE_UNIT] [--candidate-name CANDIDATE_NAME]
                            [--candidate-specialty CANDIDATE_SPECIALTY]
                            [--save-timeout SAVE_TIMEOUT] [--no-save]

options:
  -h, --help            show this help message and exit
  --db DB
  --state STATE
  --inspector INSPECTOR
  --runtime-root RUNTIME_ROOT
  --project-id PROJECT_ID
  --command-id COMMAND_ID
  --quantity QUANTITY
  --section-items SECTION_ITEMS
                        1-5 reviewed no-save insertions in one budget
  --expected-sha256 EXPECTED_SHA256
                        Reviewed disk SHA256 for --section-items
  --parent-id PARENT_ID
                        Business ID of an existing top-level section
  --item-sections       Require an exact section path in each item
  --parent-section PARENT_SECTION
                        Exact section name, repeat from the top level to the target section
  --selected-anchor     Require the already-selected final quota in a section path
  --navigate-anchor     With --selected-anchor, allow bounded verified native grid steps within
                        the target top-level section
  --entry-id ENTRY_ID
  --vendor-id VENDOR_ID
                        Exact subitem ID from catalog search
  --library-root LIBRARY_ROOT
                        Use this installed library instead of the bundled export
  --expect-unit EXPECT_UNIT
                        With --vendor-id, require this exact live unit before insertion
  --candidate-evidence CANDIDATE_EVIDENCE
                        Reuse the verified unit from a same-session --vendor-ids batch
  --item-label ITEM_LABEL
                        Distinct work scope written to the remark; the same scope cannot be
                        inserted twice
  --candidate-code CANDIDATE_CODE
                        Exact GCCP code for catalog-free execution
  --candidate-unit CANDIDATE_UNIT
                        Exact GCCP unit for catalog-free execution
  --candidate-name CANDIDATE_NAME
                        Exact name from the GCCP candidate table
  --candidate-specialty CANDIDATE_SPECIALTY
                        Exact specialty from the same candidate row
  --save-timeout SAVE_TIMEOUT
                        Seconds to wait for a stable saved file, from 30 to 1800 (default: 300)
  --no-save             Apply and read back without dispatching Save; implied by --parent-section
~~~

## gccp quota-run

~~~text
usage: gccp quota-run [-h] [--audit] [--db DB] --state STATE --inspector INSPECTOR --runtime-root
                      RUNTIME_ROOT --project-id PROJECT_ID --command-id COMMAND_ID
                      (--quantity QUANTITY | --section-items SECTION_ITEMS)
                      [--expected-sha256 EXPECTED_SHA256] [--review-sha256 REVIEW_SHA256]
                      (--parent-id PARENT_ID | --item-sections | --parent-section PARENT_SECTION)
                      [--selected-anchor] [--navigate-anchor] [--entry-id ENTRY_ID]
                      [--vendor-id VENDOR_ID] [--library-root LIBRARY_ROOT]
                      [--expect-unit EXPECT_UNIT] [--candidate-evidence CANDIDATE_EVIDENCE]
                      [--item-label ITEM_LABEL] [--candidate-code CANDIDATE_CODE]
                      [--candidate-unit CANDIDATE_UNIT] [--candidate-name CANDIDATE_NAME]
                      [--candidate-specialty CANDIDATE_SPECIALTY] [--save-timeout SAVE_TIMEOUT]
                      [--no-save]

options:
  -h, --help            show this help message and exit
  --audit               Audit no-save insertion, amounts and resources from the ledger
  --db DB
  --state STATE
  --inspector INSPECTOR
  --runtime-root RUNTIME_ROOT
  --project-id PROJECT_ID
  --command-id COMMAND_ID
  --quantity QUANTITY
  --section-items SECTION_ITEMS
                        1-5 reviewed no-save insertions in one budget
  --expected-sha256 EXPECTED_SHA256
                        Reviewed disk SHA256 for --section-items
  --review-sha256 REVIEW_SHA256
                        Exact runtime-prepare plan digest for --section-items
  --parent-id PARENT_ID
                        Business ID of an existing top-level section
  --item-sections       Require an exact section path in each item
  --parent-section PARENT_SECTION
                        Exact section name, repeat from the top level to the target section
  --selected-anchor     Require the already-selected final quota in a section path
  --navigate-anchor     With --selected-anchor, allow bounded verified native grid steps within
                        the target top-level section
  --entry-id ENTRY_ID
  --vendor-id VENDOR_ID
                        Exact subitem ID from catalog search
  --library-root LIBRARY_ROOT
                        Use this installed library instead of the bundled export
  --expect-unit EXPECT_UNIT
                        With --vendor-id, require this exact live unit before insertion
  --candidate-evidence CANDIDATE_EVIDENCE
                        Reuse the verified unit from a same-session --vendor-ids batch
  --item-label ITEM_LABEL
                        Distinct work scope written to the remark; the same scope cannot be
                        inserted twice
  --candidate-code CANDIDATE_CODE
                        Exact GCCP code for catalog-free execution
  --candidate-unit CANDIDATE_UNIT
                        Exact GCCP unit for catalog-free execution
  --candidate-name CANDIDATE_NAME
                        Exact name from the GCCP candidate table
  --candidate-specialty CANDIDATE_SPECIALTY
                        Exact specialty from the same candidate row
  --save-timeout SAVE_TIMEOUT
                        Seconds to wait for a stable saved file, from 30 to 1800 (default: 300)
  --no-save             Apply and read back without dispatching Save; implied by --parent-section
~~~

## gccp quota-supplement

~~~text
usage: gccp quota-supplement [-h] --state STATE --runtime-root RUNTIME_ROOT --inspector INSPECTOR
                             --project-id PROJECT_ID --code CODE --name NAME --quantity QUANTITY
                             --command-id COMMAND_ID --unit {m,m2,m3,段,项,套,组,个,处,道}
                             --parent-section PARENT_SECTION [--navigate-anchor]
                             [--fee-components FEE_COMPONENTS]
                             [--trial-components-sha256 TRIAL_COMPONENTS_SHA256] [--check-only]

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --inspector INSPECTOR
  --project-id PROJECT_ID
  --code CODE
  --name NAME
  --quantity QUANTITY
  --command-id COMMAND_ID
  --unit {m,m2,m3,段,项,套,组,个,处,道}
  --parent-section PARENT_SECTION
  --navigate-anchor
  --fee-components FEE_COMPONENTS
                        Only with --check-only: review labor/material/machine form values and
                        cancel; component persistence remains disabled
  --trial-components-sha256 TRIAL_COMPONENTS_SHA256
                        TEST ONLY: reviewed test GPB7 for component persistence verification
  --check-only          Open the original form, check fields and cancel without changing the
                        budget
~~~

## gccp material-edit

~~~text
usage: gccp material-edit [-h] --state STATE --runtime-root RUNTIME_ROOT --project-id PROJECT_ID
                          --command-id COMMAND_ID --path PATH --quota-code QUOTA_CODE
                          --quota-quantity QUOTA_QUANTITY --quota-note QUOTA_NOTE --material-code
                          MATERIAL_CODE --expected EXPECTED --value VALUE --field
                          {name,content,quota-name,quota-note,concrete-grade,quota-price}
                          [--quota-name QUOTA_NAME] [--quota-unit QUOTA_UNIT] [--resource-name]
                          [--resource-spec] [--resource-content] [--select-quota SELECT_QUOTA]
                          [--expect-unpriced] [--trial-content-sha256 TRIAL_CONTENT_SHA256]
                          [--trial-expected-effective TRIAL_EXPECTED_EFFECTIVE]
                          [--native-content-round4] [--price-components PRICE_COMPONENTS]
                          [--trial-price-components-sha256 TRIAL_PRICE_COMPONENTS_SHA256]
                          [--check-only]

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --project-id PROJECT_ID
  --command-id COMMAND_ID
  --path PATH
  --quota-code QUOTA_CODE
  --quota-quantity QUOTA_QUANTITY
  --quota-note QUOTA_NOTE
  --material-code MATERIAL_CODE
  --expected EXPECTED
  --value VALUE
  --field {name,content,quota-name,quota-note,concrete-grade,quota-price}
  --quota-name QUOTA_NAME
                        Also match the full parent quota name
  --quota-unit QUOTA_UNIT
                        Also match the parent quota unit
  --resource-name       Edit the name of one exact quota resource
  --resource-spec       Edit the specification of one exact resource under the selected quota
  --resource-content    Edit the selected quota resource table, using its resource row path
  --select-quota SELECT_QUOTA
                        Select this verified parent quota path before a resource edit
  --expect-unpriced     Require an unpriced material before a name edit; block unexpected price
                        readback
  --trial-content-sha256 TRIAL_CONTENT_SHA256
                        TEST ONLY: reviewed SHA256 of a GPB7 named 测试版; allow exact resource
                        content up to eight decimals, reject any rounded readback
  --trial-expected-effective TRIAL_EXPECTED_EFFECTIVE
                        GPB7 TEST ONLY: send high precision unchanged, verify a declared four-
                        place hypothesis using quantity and amount
  --native-content-round4
                        Explicitly review and apply a four-place resource content plan; report
                        original value, quantity and amount delta. Use --check-only first.
  --price-components PRICE_COMPONENTS
                        Allocate exact labor/material/machine costs for an identified zero-price
                        supplement via original price distribution
  --trial-price-components-sha256 TRIAL_PRICE_COMPONENTS_SHA256
                        Reviewed GPB7 test copy SHA256 for exact price allocation
  --check-only
~~~

## gccp resource-edit-reconcile

~~~text
usage: gccp resource-edit-reconcile [-h] --state STATE --command-id COMMAND_ID
                                    [--inspector INSPECTOR]

options:
  -h, --help            show this help message and exit
  --state STATE
  --command-id COMMAND_ID
  --inspector INSPECTOR
~~~

## gccp quota-resources

~~~text
usage: gccp quota-resources [-h] --state STATE --runtime-root RUNTIME_ROOT --snapshot SNAPSHOT
                            (--paths PATHS | --all-ordinary | --reuse-request REUSE_REQUEST)
                            --project-id PROJECT_ID --expected-sha256 EXPECTED_SHA256
                            [--double-read] [--group-size GROUP_SIZE]

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --snapshot SNAPSHOT
  --paths PATHS         JSON array of 1-20 exact reviewed quota paths
  --all-ordinary        Scan all 定/换 in the current budget, excluding 补
  --reuse-request REUSE_REQUEST
                        Scan all sibling candidates for reviewed reuse groups
  --project-id PROJECT_ID
  --expected-sha256 EXPECTED_SHA256
  --double-read         Verify each selection again after the event loop
  --group-size GROUP_SIZE
                        Read 1-5 quotas per navigation callback
~~~

当前预算逐条切换并读取工料机，成功后复核原预算行列。单条定位 `quota-select --path PATH` 可加 `--column N` 指定从零开始的列序号，默认 0。

## gccp quota-quantity-plan

~~~text
usage: gccp quota-quantity-plan [-h] --request REQUEST --snapshot SNAPSHOT --project-id PROJECT_ID
                                --expected-sha256 EXPECTED_SHA256

options:
  -h, --help            show this help message and exit
  --request REQUEST
  --snapshot SNAPSHOT
  --project-id PROJECT_ID
  --expected-sha256 EXPECTED_SHA256
~~~

[计划输入、工料机核查和恢复](quantity-workflow.md)。

## gccp quota-quantity-batch

~~~text
usage: gccp quota-quantity-batch [-h] --state STATE --runtime-root RUNTIME_ROOT --snapshot
                                 SNAPSHOT (--request REQUEST | --reviewed-plan REVIEWED_PLAN)
                                 --project-id PROJECT_ID --command-id COMMAND_ID --expected-sha256
                                 EXPECTED_SHA256 [--check-only] [--audit]

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --snapshot SNAPSHOT
  --request REQUEST
  --reviewed-plan REVIEWED_PLAN
                        Recompute a complete quota-quantity-plan before dispatch
  --project-id PROJECT_ID
  --command-id COMMAND_ID
  --expected-sha256 EXPECTED_SHA256
                        Reviewed GPB7 digest for the current binding
  --check-only          Verify every reviewed target without writing
  --audit               Audit a completed reviewed plan against the independent final readback,
                        without saving
~~~

完整的输入格式、适用范围、回执和恢复步骤见[同一预算批量改量](quantity-batch.md)。

## gccp quota-quantity-audit

~~~text
usage: gccp quota-quantity-audit [-h] --state STATE --snapshot SNAPSHOT --project-id PROJECT_ID
                                 --command-id COMMAND_ID [--allow-partial]

options:
  -h, --help            show this help message and exit
  --state STATE
  --snapshot SNAPSHOT
  --project-id PROJECT_ID
  --command-id COMMAND_ID
  --allow-partial       Audit a settled prefix and propose remaining targets without dispatching
~~~

默认核验已经完成的整批及所给快照。加 `--allow-partial` 可核验无待决步骤的已完成部分。见[只读会话与离线核验](read-session.md)。

## gccp quota-quantity

~~~text
usage: gccp quota-quantity [-h] --state STATE --runtime-root RUNTIME_ROOT --project-id PROJECT_ID
                           --command-id COMMAND_ID --path PATH --quota-code QUOTA_CODE
                           --quota-name QUOTA_NAME --quota-unit QUOTA_UNIT --quota-note QUOTA_NOTE
                           --expected EXPECTED --value VALUE [--check-only]

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --project-id PROJECT_ID
  --command-id COMMAND_ID
  --path PATH
  --quota-code QUOTA_CODE
  --quota-name QUOTA_NAME
  --quota-unit QUOTA_UNIT
  --quota-note QUOTA_NOTE
  --expected EXPECTED
  --value VALUE
  --check-only
~~~

## gccp quota-quantity-cancel

~~~text
usage: gccp quota-quantity-cancel [-h] --state STATE --command-id COMMAND_ID

options:
  -h, --help            show this help message and exit
  --state STATE
  --command-id COMMAND_ID
~~~

## gccp section-rename

~~~text
usage: gccp section-rename [-h] --state STATE --runtime-root RUNTIME_ROOT --project-id PROJECT_ID
                           --command-id COMMAND_ID --path PATH --expected EXPECTED --value VALUE
                           [--check-only]

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --project-id PROJECT_ID
  --command-id COMMAND_ID
  --path PATH
  --expected EXPECTED
  --value VALUE
  --check-only
~~~

## gccp project-rename

~~~text
usage: gccp project-rename [-h] --state STATE --runtime-root RUNTIME_ROOT --project-id PROJECT_ID
                           --command-id COMMAND_ID --expected EXPECTED --value VALUE
                           [--check-only]

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --project-id PROJECT_ID
  --command-id COMMAND_ID
  --expected EXPECTED
  --value VALUE
  --check-only
~~~

## gccp unit-rename

~~~text
usage: gccp unit-rename [-h] --state STATE --runtime-root RUNTIME_ROOT --project-id PROJECT_ID
                        --command-id COMMAND_ID --project-name PROJECT_NAME --expected EXPECTED
                        --value VALUE [--check-only] [--unit-path UNIT_PATH]

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --project-id PROJECT_ID
  --command-id COMMAND_ID
  --project-name PROJECT_NAME
  --expected EXPECTED
  --value VALUE
  --check-only
  --unit-path UNIT_PATH
                        Exact full project-tree path, repeated from root through expected unit
~~~

可重复传入 `--unit-path`，从项目根名称按层级到旧单位工程名称。先用 `--check-only` 核对。

## gccp unit-select

~~~text
usage: gccp unit-select [-h] --state STATE --runtime-root RUNTIME_ROOT --project-id PROJECT_ID
                        --project-name PROJECT_NAME --unit-name UNIT_NAME --expected-section
                        EXPECTED_SECTION [--unit-path UNIT_PATH]
                        [--expected-section-path EXPECTED_SECTION_PATH]
                        [--reviewed-file-sha256 REVIEWED_FILE_SHA256]

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --project-id PROJECT_ID
  --project-name PROJECT_NAME
  --unit-name UNIT_NAME
  --expected-section EXPECTED_SECTION
  --unit-path UNIT_PATH
                        Exact hierarchy names from project root through leaf; repeat each level
  --expected-section-path EXPECTED_SECTION_PATH
                        Exact complete section hierarchy; repeat each level
  --reviewed-file-sha256 REVIEWED_FILE_SHA256
                        Restore a read-only unit view after a reviewed file replacement
~~~

## gccp project-save

~~~text
usage: gccp project-save [-h] --state STATE --runtime-root RUNTIME_ROOT --project-id PROJECT_ID
                         --command-id COMMAND_ID [--save-timeout SAVE_TIMEOUT] [--check-only]
                         [--price-summary]
                         [--after-batch AFTER_BATCH | --after-section AFTER_SECTION]

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --project-id PROJECT_ID
  --command-id COMMAND_ID
  --save-timeout SAVE_TIMEOUT
  --check-only
  --price-summary       Verify Save from the resource summary
  --after-batch AFTER_BATCH
                        Require the exact verified projected budget and unchanged original disk
  --after-section AFTER_SECTION
                        Require the completed insertion plan and unchanged final live budget
~~~

## gccp quota-short-drive-factor

~~~text
usage: gccp quota-short-drive-factor [-h] --state STATE --runtime-root RUNTIME_ROOT --inspector
                                     INSPECTOR --project-id PROJECT_ID --quantity QUANTITY
                                     --command-id COMMAND_ID --parent-section PARENT_SECTION
                                     [--verify-only]

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --inspector INSPECTOR
  --project-id PROJECT_ID
  --quantity QUANTITY
  --command-id COMMAND_ID
  --parent-section PARENT_SECTION
  --verify-only         Verify an accepted original conversion receipt with no new dispatch
~~~

## gccp quota-delete

~~~text
usage: gccp quota-delete [-h] --state STATE --runtime-root RUNTIME_ROOT --project-id PROJECT_ID
                         --code CODE --name NAME --unit UNIT --command-id COMMAND_ID
                         (--parent-id PARENT_ID | --parent-section PARENT_SECTION)
                         [--expected-quantity EXPECTED_QUANTITY] [--expected-note EXPECTED_NOTE]
                         [--path PATH] [--kind {定,换,借,补,主}] [--parent-quota PARENT_QUOTA]
                         [--navigate-target] --mode {temporary,permanent}

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --project-id PROJECT_ID
  --code CODE
  --name NAME
  --unit UNIT
  --command-id COMMAND_ID
  --parent-id PARENT_ID
  --parent-section PARENT_SECTION
                        Exact parent path, repeat per level. The target row must already be
                        current
  --expected-quantity EXPECTED_QUANTITY
                        Exact displayed quantity required for section-path deletion
  --expected-note EXPECTED_NOTE
                        Also require this exact remark in section-path deletion
  --path PATH           Also require the reviewed current row path in section-path deletion
  --kind {定,换,借,补,主}    Budget row category for section-path deletion (default: 定)
  --parent-quota PARENT_QUOTA
                        Full parent quota name for temporary main material deletion
  --navigate-target     Select the uniquely matched budget row using native navigation
  --mode {temporary,permanent}
~~~

## gccp section-delete

~~~text
usage: gccp section-delete [-h] --state STATE --runtime-root RUNTIME_ROOT --project-id PROJECT_ID
                           --command-id COMMAND_ID --parent-section PARENT_SECTION

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --project-id PROJECT_ID
  --command-id COMMAND_ID
  --parent-section PARENT_SECTION
                        Exact section path, including the empty section to remove
~~~

## gccp quota-delete-confirm

~~~text
usage: gccp quota-delete-confirm [-h] --state STATE --command-id COMMAND_ID
                                 [--reviewed-file-sha256 REVIEWED_FILE_SHA256]

options:
  -h, --help            show this help message and exit
  --state STATE
  --command-id COMMAND_ID
  --reviewed-file-sha256 REVIEWED_FILE_SHA256
                        Operator-reviewed current disk digest for the original open dialog
~~~

## gccp quota-delete-reconcile

~~~text
usage: gccp quota-delete-reconcile [-h] --state STATE --command-id COMMAND_ID

options:
  -h, --help            show this help message and exit
  --state STATE
  --command-id COMMAND_ID
~~~

## gccp command-status

~~~text
usage: gccp command-status [-h] --state STATE --command-id COMMAND_ID
                           [--audit-main-append SAVE_ID BUDGET_JSON SELECTION_JSON]
                           [--audit-multi-main SAVE_ID BUDGET_JSON DETAIL_JSON]
                           [--audit-expense ORIGINAL SUMMARY DETAIL]
                           [--audit-late-save REOPEN_JSON] [--include-resources] [--audit-insert]
                           [--audit-section]

options:
  -h, --help            show this help message and exit
  --state STATE
  --command-id COMMAND_ID
  --audit-main-append SAVE_ID BUDGET_JSON SELECTION_JSON
                        Read-only audit of an existing quota with a newly appended main after
                        reopen
  --audit-multi-main SAVE_ID BUDGET_JSON DETAIL_JSON
                        Read-only audit of a saved, reopened multi-main quota-run
  --audit-expense ORIGINAL SUMMARY DETAIL
  --audit-late-save REOPEN_JSON
                        Read-only match of a late Save receipt and an independent read-open budget
  --include-resources   Include archived resource rows verified for this command
  --audit-insert        Check zero insertion, quantity and materials from a completed no-save
                        quota-run
  --audit-section       Verify an entire section or its completed prefix offline
~~~

## gccp catalog search

~~~text
usage: gccp catalog search [-h] [--db DB] [--code CODE] [--text TEXT] [--source-id SOURCE_ID]
                           [--spec SPEC] [--specialty SPECIALTY] [--limit LIMIT]
                           [--vendor-id VENDOR_ID]

options:
  -h, --help            show this help message and exit
  --db DB               Explicit SQLite input for historical workflows
  --code CODE
  --text TEXT
  --source-id SOURCE_ID
  --spec SPEC
  --specialty SPECIALTY
  --limit LIMIT
  --vendor-id VENDOR_ID
~~~

## gccp catalog inspect

~~~text
usage: gccp catalog inspect [-h] [--db DB]

options:
  -h, --help  show this help message and exit
  --db DB     Explicit SQLite input for historical workflows
~~~

## gccp catalog vendor-index

~~~text
usage: gccp catalog vendor-index [-h] [--library-root LIBRARY_ROOT] [--vendor-id VENDOR_ID]
                                 [--code CODE] [--text TEXT] [--specialty SPECIALTY]
                                 [--output OUTPUT] [--limit LIMIT]

options:
  -h, --help            show this help message and exit
  --library-root LIBRARY_ROOT
                        Read from this installation instead of the bundled export
  --vendor-id VENDOR_ID
  --code CODE
  --text TEXT
  --specialty SPECIALTY
  --output OUTPUT       Create a new UTF-8 JSON export
  --limit LIMIT         Maximum query rows when no file is exported
~~~

## gccp catalog apply-review

~~~text
usage: gccp catalog apply-review [-h] --db DB --review REVIEW

options:
  -h, --help       show this help message and exit
  --db DB          Explicit SQLite input for historical workflows
  --review REVIEW
~~~

## gccp section-insert

~~~text
usage: gccp section-insert [-h] --state STATE --runtime-root RUNTIME_ROOT --project-id PROJECT_ID
                           --command-id COMMAND_ID --path PATH --expected EXPECTED
                           [--first-section-model MODEL_ID] [--first-unit-path FIRST_UNIT_PATH]
                           [--quota-anchor] [--child] [--wrap-existing]
                           [--trial-section-sha256 TRIAL_SECTION_SHA256] [--check-only]

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --project-id PROJECT_ID
  --command-id COMMAND_ID
  --path PATH
  --expected EXPECTED
  --first-section-model MODEL_ID
                        Create the first section under /0 in this reviewed empty GPB7 budget model
  --first-unit-path FIRST_UNIT_PATH
                        Repeat for each level of the reviewed project tree
  --quota-anchor        Insert a blank quota into an empty section
  --child               Insert beneath the reviewed section
  --wrap-existing       Authorize wrapping direct quotas when creating the first child
  --trial-section-sha256 TRIAL_SECTION_SHA256
                        TEST ONLY: reviewed SHA256 of a GPB7 named 测试版 for nested section write
                        verification
  --check-only
~~~

## gccp quota-move

~~~text
usage: gccp quota-move [-h] --state STATE --runtime-root RUNTIME_ROOT --project-id PROJECT_ID
                       --command-id COMMAND_ID --path PATH --destination DESTINATION --code CODE
                       --kind KIND --name NAME --unit UNIT --expression EXPRESSION --note NOTE
                       [--check-only]

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --project-id PROJECT_ID
  --command-id COMMAND_ID
  --path PATH
  --destination DESTINATION
  --code CODE
  --kind KIND
  --name NAME
  --unit UNIT
  --expression EXPRESSION
  --note NOTE
  --check-only
~~~

## gccp quota-move-reconcile

~~~text
usage: gccp quota-move-reconcile [-h] --state STATE --probe-state PROBE_STATE --inspector
                                 INSPECTOR --command-id COMMAND_ID --expected-sha256
                                 EXPECTED_SHA256

options:
  -h, --help            show this help message and exit
  --state STATE
  --probe-state PROBE_STATE
  --inspector INSPECTOR
  --command-id COMMAND_ID
  --expected-sha256 EXPECTED_SHA256
~~~

## gccp quantity-variables

~~~text
usage: gccp quantity-variables [-h] --workcopy WORKCOPY --expected-sha256 EXPECTED_SHA256
                               --runtime-root RUNTIME_ROOT --unit-path UNIT_PATH
                               [--row-path ROW_PATH] [--expression EXPRESSION]
                               [--reviewed-result REVIEWED_RESULT]
                               [--require-new-name REQUIRE_NEW_NAME] [--new-value NEW_VALUE]
                               [--reference-name REFERENCE_NAME]

options:
  -h, --help            show this help message and exit
  --workcopy WORKCOPY
  --expected-sha256 EXPECTED_SHA256
  --runtime-root RUNTIME_ROOT
  --unit-path UNIT_PATH
  --row-path ROW_PATH
  --expression EXPRESSION
  --reviewed-result REVIEWED_RESULT
  --require-new-name REQUIRE_NEW_NAME
                        Check that a proposed variable name is unused; never writes
  --new-value NEW_VALUE
                        Plain positive decimal for the read-only creation preflight
  --reference-name REFERENCE_NAME
                        List candidate budget formulas that mention a variable
~~~

## gccp estimate-report

~~~text
usage: gccp estimate-report [-h] --snapshot SNAPSHOT [--compare-with PRIOR_REVIEW]
                            [--template-review] [--state STATE]
                            [--batch-id BATCH_ID | --section-id SECTION_ID]
                            [--reviewed-plan REVIEWED_PLAN] [--plan-snapshot PLAN_SNAPSHOT]
                            [--price-period YYYY-MM]

options:
  -h, --help            show this help message and exit
  --snapshot SNAPSHOT
  --compare-with PRIOR_REVIEW
  --template-review     Trace priced main materials and compare template prices and fee settings
                        offline
  --state STATE         Original read-only evidence ledger
  --batch-id BATCH_ID   Re-audit a completed projected quantity batch
  --section-id SECTION_ID
                        Match verified insertions to the budget and resource summary
  --reviewed-plan REVIEWED_PLAN
  --plan-snapshot PLAN_SNAPSHOT
                        Exact native-inspect snapshot used to create the plan
  --price-period YYYY-MM
                        Optional reviewed reference month for source screening
~~~

## gccp quota-select

~~~text
usage: gccp quota-select [-h] --state STATE --runtime-root RUNTIME_ROOT --project-id PROJECT_ID
                         --path PATH [--column COLUMN]

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --project-id PROJECT_ID
  --path PATH
  --column COLUMN       Zero-based budget column for selection
~~~

## gccp supplement-price-confirm

~~~text
usage: gccp supplement-price-confirm [-h] --state STATE --runtime-root RUNTIME_ROOT --command-id
                                     COMMAND_ID

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --command-id COMMAND_ID
~~~

## gccp shaft-quantity-plan

~~~text
usage: gccp shaft-quantity-plan [-h] --request REQUEST

options:
  -h, --help         show this help message and exit
  --request REQUEST
~~~

## gccp price-association-download

~~~text
usage: gccp price-association-download [-h] --url URL --output OUTPUT

options:
  -h, --help       show this help message and exit
  --url URL
  --output OUTPUT
~~~

## gccp quota-supplement-reconcile

~~~text
usage: gccp quota-supplement-reconcile [-h] --state STATE --inspector INSPECTOR --command-id
                                       COMMAND_ID --accept-zero-price

options:
  -h, --help            show this help message and exit
  --state STATE
  --inspector INSPECTOR
  --command-id COMMAND_ID
  --accept-zero-price
~~~

## gccp quota-revision

~~~text
usage: gccp quota-revision [-h] --baseline BASELINE --revision REVISION [--mapping MAPPING]
                           [--snapshot SNAPSHOT] [--project-id PROJECT_ID]
                           [--draft-from OLD_MAPPING] [--expected-sha256 EXPECTED_SHA256]
                           [--emit-plan] [--allow-deferred]

options:
  -h, --help            show this help message and exit
  --baseline BASELINE
  --revision REVISION
  --mapping MAPPING
  --snapshot SNAPSHOT
  --project-id PROJECT_ID
  --draft-from OLD_MAPPING
                        Suggest exact targets from a related mapping and --snapshot, without
                        carrying approval
  --expected-sha256 EXPECTED_SHA256
  --emit-plan           Output a standard reviewed plan for separate execution
  --allow-deferred      Plan only explicitly matched rows after deferrals
~~~

## gccp quota-formula

~~~text
usage: gccp quota-formula [-h] --state STATE --runtime-root RUNTIME_ROOT --project-id PROJECT_ID
                          --command-id COMMAND_ID --path PATH --quota-code QUOTA_CODE --quota-name
                          QUOTA_NAME --quota-unit QUOTA_UNIT --quota-note QUOTA_NOTE --expected
                          EXPECTED --expression EXPRESSION --reviewed-result REVIEWED_RESULT
                          [--check-only] [--trial-sha256 TRIAL_SHA256] [--variable NAME=VALUE]

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --project-id PROJECT_ID
  --command-id COMMAND_ID
  --path PATH
  --quota-code QUOTA_CODE
  --quota-name QUOTA_NAME
  --quota-unit QUOTA_UNIT
  --quota-note QUOTA_NOTE
  --expected EXPECTED
  --expression EXPRESSION
  --reviewed-result REVIEWED_RESULT
  --check-only
  --trial-sha256 TRIAL_SHA256
  --variable NAME=VALUE
~~~

## gccp section-insert-reconcile

~~~text
usage: gccp section-insert-reconcile [-h] --state STATE --command-id COMMAND_ID

options:
  -h, --help            show this help message and exit
  --state STATE
  --command-id COMMAND_ID
~~~

## gccp compatibility

~~~text
usage: gccp compatibility [-h] [--gccp-root GCCP_ROOT]

options:
  -h, --help            show this help message and exit
  --gccp-root GCCP_ROOT
                        Existing installation root containing Bin and Construction
~~~

## gccp handoff-preflight

~~~text
usage: gccp handoff-preflight [-h] --handoff HANDOFF [--source SOURCE]
                              [--compare-archive COMPARE_ARCHIVE]
                              [--compare-archive-sha256 COMPARE_ARCHIVE_SHA256]
                              [--baseline-archive BASELINE_ARCHIVE]
                              [--baseline-archive-sha256 BASELINE_ARCHIVE_SHA256]
                              [--fee-target FEE_TARGET] [--fee-target-sha256 FEE_TARGET_SHA256]
                              [--fee-after FEE_AFTER] [--fee-after-sha256 FEE_AFTER_SHA256]
                              [--project-scope] [--emit-draft-batches]

options:
  -h, --help            show this help message and exit
  --handoff HANDOFF
  --source SOURCE       Optional original workfile for SHA256 verification
  --compare-archive COMPARE_ARCHIVE
                        Offline multi-unit comparison only. Requires source, baseline and both
                        hashes
  --compare-archive-sha256 COMPARE_ARCHIVE_SHA256
  --baseline-archive BASELINE_ARCHIVE
  --baseline-archive-sha256 BASELINE_ARCHIVE_SHA256
  --fee-target FEE_TARGET
                        Offline: single-unit receiver GPB7; requires paired LiteCost, source and
                        target hash
  --fee-target-sha256 FEE_TARGET_SHA256
  --fee-after FEE_AFTER
                        Optional independently saved GPB7 for structural comparison
  --fee-after-sha256 FEE_AFTER_SHA256
  --project-scope       Include investment status (requires --source .lcwork)
  --emit-draft-batches  Include reviewed natural-unit draft items in batches of at most five; no
                        write approval
~~~

## gccp fee-review

~~~text
usage: gccp fee-review [-h] --snapshot SNAPSHOT --expected EXPECTED

options:
  -h, --help           show this help message and exit
  --snapshot SNAPSHOT
  --expected EXPECTED
~~~

## gccp recover-autosave

~~~text
usage: gccp recover-autosave [-h] --state STATE --runtime-root RUNTIME_ROOT --inspector INSPECTOR
                             --project-id PROJECT_ID

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --inspector INSPECTOR
  --project-id PROJECT_ID
~~~

## gccp fee-rate-edit

~~~text
usage: gccp fee-rate-edit [-h] --state STATE --runtime-root RUNTIME_ROOT --project-id PROJECT_ID
                          --command-id COMMAND_ID --code CODE --name NAME --formula FORMULA
                          --expected EXPECTED --value VALUE --unit-path UNIT_PATH
                          [--trial-project-cell {enable,percent,fixed,reserve,equipment,equipment-row,ledger-name,ledger-unit,ledger-quantity,ledger-price}]
                          [--trial-project-view TRIAL_PROJECT_VIEW]
                          [--trial-expense-review TRIAL_EXPENSE_REVIEW]
                          [--trial-expense-plan TRIAL_EXPENSE_PLAN] [--trial-sha256 TRIAL_SHA256]
                          [--check-only]

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --project-id PROJECT_ID
  --command-id COMMAND_ID
  --code CODE
  --name NAME
  --formula FORMULA
  --expected EXPECTED
  --value VALUE
  --unit-path UNIT_PATH
  --trial-project-cell {enable,percent,fixed,reserve,equipment,equipment-row,ledger-name,ledger-unit,ledger-quantity,ledger-price}
  --trial-project-view TRIAL_PROJECT_VIEW
  --trial-expense-review TRIAL_EXPENSE_REVIEW
                        Original root review for test-copy project selection only
  --trial-expense-plan TRIAL_EXPENSE_PLAN
                        Explicit LiteCost off decisions, test-copy only
  --trial-sha256 TRIAL_SHA256
                        Reviewed GPB7 test copy SHA256
  --check-only
~~~

## gccp measure-rate-edit

~~~text
usage: gccp measure-rate-edit [-h] --state STATE --runtime-root RUNTIME_ROOT --basis-snapshot
                              BASIS_SNAPSHOT --project-id PROJECT_ID --command-id COMMAND_ID
                              --path PATH --name NAME --formula FORMULA --expected EXPECTED
                              --value VALUE --trial-sha256 TRIAL_SHA256 --unit-path UNIT_PATH
                              [--check-only] [--trial-green-profile {安装工程,市政工程}]
                              [--trial-measures18-snapshot TRIAL_MEASURES18_SNAPSHOT]

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --basis-snapshot BASIS_SNAPSHOT
  --project-id PROJECT_ID
  --command-id COMMAND_ID
  --path PATH
  --name NAME
  --formula FORMULA
  --expected EXPECTED
  --value VALUE
  --trial-sha256 TRIAL_SHA256
  --unit-path UNIT_PATH
  --check-only
  --trial-green-profile {安装工程,市政工程}
                        Additional opt-in for an 18-column green safety leaf at the exact positive
                        minimum
  --trial-measures18-snapshot TRIAL_MEASURES18_SNAPSHOT
                        Test copies only: full reviewed 18-column read-open snapshot, existing
                        disposal rate or explicit green trial
~~~

## gccp fee-policy-edit

~~~text
usage: gccp fee-policy-edit [-h] --state STATE --runtime-root RUNTIME_ROOT --project-id PROJECT_ID
                            --command-id COMMAND_ID --field FIELD --expected EXPECTED --value
                            VALUE --trial-sha256 TRIAL_SHA256 --unit-path UNIT_PATH
                            --policy-identity POLICY_IDENTITY [--check-only]

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --project-id PROJECT_ID
  --command-id COMMAND_ID
  --field FIELD
  --expected EXPECTED
  --value VALUE
  --trial-sha256 TRIAL_SHA256
  --unit-path UNIT_PATH
  --policy-identity POLICY_IDENTITY
  --check-only
~~~

## gccp supplement-price-verify

~~~text
usage: gccp supplement-price-verify [-h] --state STATE --command-id COMMAND_ID --inspector
                                    INSPECTOR

options:
  -h, --help            show this help message and exit
  --state STATE
  --command-id COMMAND_ID
  --inspector INSPECTOR
~~~

## gccp section-wave-plan

~~~text
usage: gccp section-wave-plan [-h] --state STATE --project-id PROJECT_ID --campaign-id CAMPAIGN_ID
                              --expected-sha256 EXPECTED_SHA256 --candidate-evidence
                              CANDIDATE_EVIDENCE --items ITEMS
                              (--snapshot SNAPSHOT | --unit-snapshots UNIT_SNAPSHOTS)
                              [--unit-path UNIT_PATH] [--wave-size WAVE_SIZE] [--output OUTPUT]

options:
  -h, --help            show this help message and exit
  --state STATE
  --project-id PROJECT_ID
  --campaign-id CAMPAIGN_ID
  --expected-sha256 EXPECTED_SHA256
  --candidate-evidence CANDIDATE_EVIDENCE
  --items ITEMS
  --snapshot SNAPSHOT   Single-unit budget snapshot JSON
  --unit-snapshots UNIT_SNAPSHOTS
                        Multi-unit snapshots JSON (list or map)
  --unit-path UNIT_PATH
                        Unit path label when using --snapshot
  --wave-size WAVE_SIZE
                        Items per wave (1..5, default 5)
  --output OUTPUT       Write campaign manifest JSON without overwriting
~~~

## gccp section-wave-audit

~~~text
usage: gccp section-wave-audit [-h] --state STATE --manifest MANIFEST
                               (--snapshot SNAPSHOT | --unit-snapshots UNIT_SNAPSHOTS)
                               [--unit-path UNIT_PATH] [--emit-next-wave EMIT_NEXT_WAVE]
                               [--diagnose-recovery]

options:
  -h, --help            show this help message and exit
  --state STATE
  --manifest MANIFEST
  --snapshot SNAPSHOT   Single-unit current budget snapshot JSON
  --unit-snapshots UNIT_SNAPSHOTS
                        Multi-unit current snapshots JSON
  --unit-path UNIT_PATH
                        Unit path label when using --snapshot
  --emit-next-wave EMIT_NEXT_WAVE
                        Export the next pending wave section-items JSON
  --diagnose-recovery   Diagnose interrupted wave recovery state without modifying ledger
~~~

## gccp section-wave-recover

~~~text
usage: gccp section-wave-recover [-h] --state STATE --manifest MANIFEST --command-id COMMAND_ID
                                 [--snapshot SNAPSHOT | --unit-snapshots UNIT_SNAPSHOTS]
                                 [--unit-path UNIT_PATH]
                                 [--emit-remaining EMIT_REMAINING | --reemit-remaining REEMIT_REMAINING]
                                 [--recovery-suffix RECOVERY_SUFFIX]

options:
  -h, --help            show this help message and exit
  --state STATE
  --manifest MANIFEST
  --command-id COMMAND_ID
                        Target wave command_id from the campaign manifest
  --snapshot SNAPSHOT   Single-unit current budget snapshot JSON
  --unit-snapshots UNIT_SNAPSHOTS
                        Multi-unit current snapshots JSON
  --unit-path UNIT_PATH
                        Unit path label when using --snapshot
  --emit-remaining EMIT_REMAINING
                        Export remaining unstarted items JSON for a partially settled wave
  --reemit-remaining REEMIT_REMAINING
                        Strictly read-only re-export of an already issued unstarted continuation
                        JSON
  --recovery-suffix RECOVERY_SUFFIX
                        Continuation command suffix when emitting remaining sub-batch (default
                        r01)
~~~

## gccp material-append

~~~text
usage: gccp material-append [-h] --state STATE --runtime-root RUNTIME_ROOT --snapshot SNAPSHOT
                            --request REQUEST --project-id PROJECT_ID --command-id COMMAND_ID
                            --trial-sha256 TRIAL_SHA256 [--check-only] [--trial-blank-main]

options:
  -h, --help            show this help message and exit
  --state STATE
  --runtime-root RUNTIME_ROOT
  --snapshot SNAPSHOT
  --request REQUEST
  --project-id PROJECT_ID
  --command-id COMMAND_ID
  --trial-sha256 TRIAL_SHA256
  --check-only
  --trial-blank-main    Require pristine native default material dialog and explicit main
                        selection on a trial copy
~~~
