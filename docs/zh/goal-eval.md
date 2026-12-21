# 目标评测任务

这组评测包含十项中文任务，涉及费用报表、车票筛选、会议简报、日历和文件归档。每项任务都在独立的模拟环境中执行。运行时的目标评估器会根据实际产生的数据和最终回答判断结果，而不是直接相信模型说「完成了」。

这里的运行时是执行智能体任务的程序；评估器是检查任务是否满足预设条件的组件。离线回放指重复使用已录制的模型回答，不向模型服务发起新请求。

## 离线回放 {#offline-replay}

CI（自动执行检查的持续集成流程）运行 `pytest -q -m "not live"`。测试会禁止联网，使用已录制的模型回答执行任务。

当前录制数据来自 2026 年 11 月 1 日的 `deepseek-flash`，只保存模型回答和服务商报告的用量，不包含发给模型的输入或模型的推理内容。如果修改了智能体的执行循环，可能需要重新录制，因为测试消耗的回答数量必须与录制数据完全一致。

## 使用自己的模型 {#run-with-your-model}

按[配置说明](configuration.md)设置服务商、模型和密钥，然后运行：

```sh
NANOMUSE_LIVE=1 NANOMUSE_GOAL_EVAL_OUTPUT=./goal-eval-output \
  python -m pytest -q -m live tests/test_goal_eval_tasks.py
```

测试会调用你配置的模型，关闭重试，并将每项任务限制在 50000 token 和 120 秒以内。token 是模型计算输入、输出和用量的文本单位，不等同于字数；这些调用可能产生服务商费用。

`NANOMUSE_GOAL_EVAL_OUTPUT` 指定结果保存目录。不设置时，文件写入 pytest 的临时目录。`report.json` 保存判定结果和可取得的用量，`recording.json` 保存模型回答。用新录制数据替换 `tests/fixtures/goal_eval/tasks_v1_recording.json` 前，先检查文件是否包含个人信息或密钥。替换后重新运行离线测试，逐项核对判据结果的变化。

结果中的 `verified` 表示这项任务的固定判据与实际观察结果相符。`partial`（部分满足）、`unknown`（无法确定）和 `contradicted`（观察结果与判据矛盾）也只描述这些判据，不能直接代表模型的整体能力。检查规则可能识别不了同义表达，也可能误读文本；这十项任务的表现不能推广到其他任务。live 测试只要求评测程序运行结束，不要求模型成功完成任务。

每条判据分为 `tier` 1 档或 2 档（默认 2 档）。当 1 档结果判据在有效证据下未达成（`not_met`）时，整项任务会判为 `contradicted`，不再记作 `partial`：未进入 `lost` 的 1 档结果未达成（含连续未达标）记入 `tier1_failed`，从先前 `met` 回退的判据仍记入 `lost`；证据缺失、过期或无效仍记 `unknown`，互相冲突仍记 `conflict`。这十项任务中，`EXP-C2`、`EXP-C4`、`TKT-C1` 和 `ARC-C5` 属于 1 档。

费用总额保留正负号和小数部分。如果出现互相矛盾的总额，或者数值无法在不损失精度的情况下表示，结果会保持 `unknown`，不会判为通过。

`tasks_v1.json` 中的预期结论对应仓库当前保存的模型回答。更新录制数据后，先人工逐项核对发生变化的结论，再更新预期值。

## 判据用例 {#criterion-cases}

`criteria_cases_v1.json` 用来衡量评估器本身。每条用例构造最终状态和回答，把一条判据
跑到结论，再和预期比对。来源为 `spec` 的用例由另一个模型只看规则、在空目录里写成；
来源为 `code` 的用例对着评估器代码写，专找它会判错的输入。每条判据至少有一条应通过
和一条应不通过的用例。

`expected` 按判据定义给出。`current` 固定评估器目前仍判错的结果，即已知漏判。判据
照规则判对了、仍达不到用户目标时，`truth` 记下用户目标：比如日历事件建对了，回答里
报的时间却是错的。补上这类缺口要新增判据，留到下一版任务。改动使某条用例的结果变化
时，在同一个提交里更新这条用例。

读取回答的判据不会猜测否定的意思。如果同一分句中既有结果或车次排除词，又有不、未、没、
无，且否定字不在该分句的任何状态词或排除词里，判据就记为 unknown。用例也记录了这条
规则的代价：例如如实说明“因无权限被拒”，也会转人工复核。

## 影子运行账本 {#shadow-run-ledger}

`nanomuse/goals/shadow.py` 提供了默认关闭的 `ShadowGoalObserver` 与独立 SQLite 账本（默认位于
`data_dir/goal-shadow.db`，即 `Settings.goal_shadow_db`，由 `agent.goal_shadow_eval` 控制开关，默认为 `false`）。
常驻服务目标 worker、`nanomuse goals run` 与 `nanomuse daemon` 在 `begin_run` 和 `finish_run` 中分配
`run_id` 与 `attempt`。常驻服务启动时通过 `recover_stale_runs` 将已失活的运行记录记为中断，再重放未完成投递。CLI 目标运行也会在记录新尝试前恢复失活记录，同时保留仍在运行的 CLI 和服务实例。Windows 进程查询失败时保留原运行记录，直到能确认所属进程已经退出。
覆盖正常完成、执行失败、预算中止、用户停止与停机中断场景，同时排除普通聊天和 `goal_check` 问候提醒；影子观察器本身对 `GoalStore` 保持只读（正常的推进执行仍按原有流程更新目标步骤），遇到冲突时保留首份已提交终态并记录冲突，存储失败时隔离为 `observation_loss` 而不中断主流程；未挂载合约时记为 `contract_missing` 与 `unknown`，已挂载合约但暂无证据采集器时记为 `unknown` 与 `collect_evidence`。连续第三次 `unknown` 会记录为需要人工复核（`escalate`，原因为 `verification_budget_exhausted`），不会自动发起审批或改变目标状态。

当 `agent.goal_shadow_eval` 开启且服务运行挂载了已确认的合约时，目标在本次运行中转为 `done` 但结论不是 `verified`，会随投递完成在 `scheduled-deliveries.db` 中原子持久化一条待发的本地 `warn` 提示，并在投递结算后写入会话时间线并立即刷盘（进程若在两者之间退出，重启且开关仍开启时会按 `run_id` 去重补发；损坏的待发行会记录告警并清理）。若恢复时磁盘上已存在该条提示，旧内存时间线会从磁盘合并而不是覆盖磁盘；同一 `timeline.json` 的通用多进程并发写仍沿用原有单写进程模型。只有在结论为 `contradicted` 或存在 `not_met`/`conflict` 判据时提示与合约不符；其余情况（包括 `unknown`、其余判据仅处于 `unknown` 的 `partial`，以及影子账本收尾未返回记录）均提示证据不足未能核验。该提示仅保存在本地，不参与 Feed 后台任务归组，不进入模型历史，也不参与跨设备同步，并且不会改变目标状态。由于 `GoalStore` 尚未记录写入 `done` 状态的运行 ID，提示依据智能体运行前后的状态快照判断，不会把取证期间外部改成的 `done` 归因给本次运行。

`nanomuse goals shadow` 以只读方式读取账本，不会创建或修改文件。报告包含运行数与各结论计数、目标状态为完成且建议为 `replan`（排除 `unknown` 结论）的虚假完成数、`unknown` 结论数、`file.sha256.v1` 与 `file.bytes.v1` 证据数、冲突数、账本全局的 `observation_loss`、损坏的快照行数，以及最近未达到 `verified` 的已完成运行。可用 `--goal-id` 将运行与冲突计数限定到单个目标（冲突按首个认领该运行的 goal 统计，`observation_loss` 保持全局口径），用 `--limit` 指定最近记录条数，用 `--json` 输出机器可读结果。`goal-shadow.db` 不存在时报告零值，不创建文件或目录。

`NanoMuseApp` 默认从 `GoalStore`（`goals.db` 的 `goal_contracts` 附表，通过命令行 `nanomuse goals contract show | set | clear` 维护）读取宿主确认的评估合约，并为带合约的目标采集工作区只读文件证据（`file.sha256.v1` 用于校验已知期望的 `sha256`/`digest`，`file.bytes.v1` 用于校验 `size_bytes`/`bytes`；`workspace://` 与 `file://` 对象会在工作区内逐级检查并打开，POSIX 上通过目录描述符逐级锁定并禁止路径中的任何软链接，无目录描述符的平台（如 Windows）退化为逐级尽力检查，在流式读取过程中严格限制 16 MiB 上限，若读取期间文件被修改则丢弃该条证据；正常完成或普通失败路径的证据采集在后台工作线程执行，不阻塞事件循环）。硬链接也会被排除，避免读取工作区外文件的别名。发布证据前会重新打开路径，确认它仍然指向同一份未改变的文件；父目录被替换或移走时，该判据保持未知。工作区采集器核验的是本次运行结束后产物的当前状态，因此 `verified` 只表示工作区当前已满足合约条件，不代表该文件一定由这一次运行创建。对话侧的 `goals` 工具不提供写合约操作（通过 `shell` 执行命令仍受哨兵审批约束）；超出工作区、超过大小上限或通过软链接逃逸的目标不会产生证据，未挂载合约的目标仍按原有逻辑记为 `contract_missing` 与 `unknown`，调用方也可继续自行覆盖 `goal_contract_provider` 或 `goal_evidence_collector`。

观察器不结算排队任务，也不改变投递恢复策略。停止聊天后，尚未开始的持久任务仍保持待执行，原有恢复流程可在重启后继续投递。执行中若在回忆检索或工具调用阶段取消，运行时会重置智能体状态，并为未结束的工具调用补上取消结果，使后续轮次能够继续。
