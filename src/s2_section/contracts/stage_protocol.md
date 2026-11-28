# S2 section 阶段协议

本文件定义阶段消息的含义、字段归属和交接流程。字段形状由
[stage.schema.json](stage.schema.json) 定义。候选的要求树及其证据、Issues 使用
[output.schema.json](output.schema.json)，语义规则由相应契约定义。

## 1. 职责与消息入口

| 消息 | 产生方 | 接收方 | Schema 入口 |
| --- | --- | --- | --- |
| ContextRequest | Extraction 或 Repair 的 `request_context` 调用 | Runtime | `contextRequest` |
| GroundingReport | Context Grounding | Runtime | `groundingReport` |
| ContextPackage | Runtime | 运行记录 | `contextPackage` |
| ContextDelivery | Runtime | 当前提取、复核或修订会话 | `contextDelivery` |
| ReviewReport | Reviewer | Pipeline | `reviewReport` |

入口名称对应 `stage.schema.json` 的 `$defs`。验证某个阶段的消息时选定对应入口。
SemanticIssue 由生成候选的 Extraction 或 Repair 根据原文和 IR 判断，其含义引用证据契约。
[Issue 的含义](evidence_policy.md#4-issue-的含义)

Runtime 以小节直属正文及其闭合 occurrence 集合作为一次任务，关联目标身份、源文档快照、调用与候选版本，并负责预算、工具执行和检查点。
本协议中的材料和判断均限定到对应调用实际提供的来源。

## 2. ContextNeed 与请求

ContextNeed 描述一个需要原文支持的具体问题。

| 字段 | 含义 |
| --- | --- |
| `source_id` | 触发依赖的、当前已提供正文块的真实 ID |
| `quote` | 定位该依赖的连续原文片段 |
| `question` | 需要补齐的定义、指代、条件或关系 |
| `impact` | 缺失信息对当前目标解释的具体影响 |

`request_context` 的参数为包含非空 `needs` 数组的 ContextRequest。
Runtime 核对来源与引文，分配在当前目标处理过程中唯一的 `need_id`。

请求来源必须属于请求方已经收到的正文。引文匹配遵循证据契约的连续原文与空白规则。
参数或引用无效时，由 Runtime 返回工具参数校验反馈，供请求方纠正。
[来源与引文](evidence_policy.md#2-evidence-的含义)

同一调用可以请求多项相关证据。已有正文、已返回结果和执行记录用于判断是否仍有必要
继续请求。同一问题出现新的相关正文、新的检索线索或可重试的技术条件时，可以再次处理，
新的请求由 Runtime 另行编号并保留历史关联。

## 3. GroundingReport 与覆盖程度

覆盖程度采用下列定义。

| `coverage` | 含义 | `block_ids` |
| --- | --- | --- |
| `FOUND` | 已取得直接回应该项请求各部分的原文 | 至少一个 |
| `PARTIAL` | 已取得回应部分请求的原文，仍有具体信息缺失 | 至少一个 |
| `NONE` | 本轮检查取得的正文中，尚无可用于回应该项请求的证据 | 空列表 |

判断对象是具体的证据请求。Grounder 可以说明原文中存在多种表述、相互冲突的段落或
多个定义，并一并提供相关正文。请求方继续判断这些材料如何影响要求的语义。
`NONE` 的结论限定于本轮已检查和取得的材料。

## 4. ContextPackage 与执行结束原因

Runtime 根据有效报告和实际执行记录组装 ContextPackage。

| 字段 | 含义 |
| --- | --- |
| `blocks` | 当前目标、当前来源快照下累计实际提供的正文，包含 target.blocks 的全部初始正文，每项为 `id / text` |
| `results` | 累计请求的逐项结果，包含 `need_id / need / coverage / block_ids / detail / stop_reason` |

每个 `need_id` 在材料包内出现一次，保留对应的原始 ContextNeed。未完成的依赖通过该项
原始问题、覆盖程度及说明表达。Runtime 将原始正文从来源记录组装到 `blocks` 中。

执行结束原因由 Runtime 填写。

| `stop_reason` | 含义 |
| --- | --- |
| `COMPLETED` | 该项已正常结束本轮取证与评估，包括覆盖不足但相关路径已经检查的情况 |
| `BUDGET_EXHAUSTED` | 可用预算导致该项本轮处理结束 |
| `ERROR` | 技术故障导致该项本轮处理结束 |

覆盖程度与结束原因分别记录。例如，已经确认部分证据、随后预算用尽的项可以返回
`PARTIAL` 与 `BUDGET_EXHAUSTED`。单次工具失败后仍完成处理的项按实际完成情况记录，
单次失败保留在执行记录中。某项已正常完成时，其他项的失败或预算结束保持在各自记录上。

中断导致某项尚无有效覆盖判断时，Runtime 将该项 `coverage` 设为 `null`、`block_ids`
设为空列表，并在 `detail` 说明评估中断的事实。`stop_reason` 此时为预算耗尽或错误。
已经取得但尚未完成相关性判断的正文仍保存在 `blocks`，供请求方继续阅读。
正常结束的项具有明确的覆盖判断。Runtime 始终保留已经验证的覆盖结果及其依据。

Runtime 在检查点保存完整 ContextPackage，向模型投递 ContextDelivery。
`new_blocks` 只含该会话尚未收到的原文，可以为空。`results` 包含本次投递的逐项结果；
其中的来源和 `block_ids` 均可在目标正文、当前会话先前收到的正文或本次新增正文中核对。
即使没有新增正文，也返回各项覆盖判断和结束原因。

独立会话从完整 `target.blocks` 开始；已有取证快照时，在初始 `context_delivery` 中
一次补齐所有其他已取得的正文和累计结果。续接时只返回当前请求的结果。同一轮的多个
工具调用分别按原调用 ID 返回各自的结果，共享的新正文只发送一次。检索已读但尚未归入
任何结果的新增正文随最后一条回复交付。

## 5. 提取与补料的交接

1. 首轮 Extraction 接收 `target`，阅读 target.blocks，按 target.anchors 共同解析并开始构树。
2. 发现具体且影响语义的证据依赖时，通过原生工具调用 `request_context`。
3. Runtime 关联请求，调用 Grounder，并将 ContextDelivery 作为该工具调用的结果返回
   原 Extraction 会话。工具调用与返回由已有的 `tool_call_id` 关联。
4. Extraction 阅读实际原文，重新判断受影响的语义，继续当前候选的解析。
   对仍有必要且可继续处理的新依赖重复上述过程。
5. 完整候选覆盖本次小节的全部目标，按 `output.schema.json` 提交。Validator 完成结构、绑定、引用及来源检查后，
   再交给 Reviewer。需要纠正格式时，Runtime 将校验反馈交回当前生成阶段。

候选中的 SemanticIssue 记录提交时仍存在的语义缺口。执行结果用于说明本轮处理过程，
生成候选的阶段对正文的实际含义及其可表达程度作出判断。比如，取得回应问题的原文后，
仍可能存在实质歧义，也可能发现需要进一步澄清的具体问题。

## 6. ReviewReport 与复核结果

每个新候选版本在独立 Review 会话中复核。输入为 `target`、完整 `candidate` 及已有的
ContextDelivery，包含本次判断所需的补充正文。此前候选及其复核、修订历史归入 Repair
输入。Reviewer 根据当前原文与候选建立本轮判断。

ReviewReport 包含 `decision / issues / needs`。`needs` 使用第 2 节的 ContextNeed。
每项复核问题保留 `target_path / evidence / problem`，其中 `evidence` 是
`source_id / quote` 的列表，`problem` 说明原文含义、候选含义和具体差异或不确定性。

| `decision` | 含义 | 报告要求 |
| --- | --- | --- |
| `ACCEPT` | 复核完成，当前候选没有剩余实质问题 | `issues` 和 `needs` 均为空 |
| `NEED_CONTEXT` | 尚需具体证据以完成判断 | `needs` 非空，已确认的问题保留在 `issues` |
| `REVISE` | 已有证据支持明确的候选修正 | `issues` 非空，`needs` 为空 |
| `UNRESOLVED` | 当前证据和 IR 下仍有真实语义或表达缺口 | `issues` 非空，`needs` 为空 |

存在影响判断的具体补料需求时先返回 `NEED_CONTEXT`。证据足以支持修正时返回 `REVISE`，
同时说明仍存的不确定性。仅剩真实语义或表达缺口时返回 `UNRESOLVED`。

`target_path` 相对于当前完整候选集合，指向
`/semantic_units/<index>/requirement` 下的已有节点或字段。遗漏项指向最近的已有父位置，
包括空候选或整项遗漏时的 `/semantic_units`。路径转义遵循证据契约的 JSON Pointer 规则。

Pipeline 根据报告和执行记录决定路由。Review 通过报告中的 `needs` 提交补料需求，
Runtime 分配编号并调用 Grounder。补料后，Runtime 在同一候选的 Review 会话中通过
后续用户消息提供 `context_delivery`，Reviewer 阅读正文后重新提交完整 ReviewReport。
完成复核后再决定是否由 Repair 修订已有候选。
`ACCEPT` 的交付同时要求候选校验通过且候选 Issues 已清空。
`NEED_CONTEXT` 遇到预算或技术中断时保留报告及执行原因，后续处理依据实际材料决定。
`UNRESOLVED` 的后续处理可以结束本轮或等待新的外部材料。

## 7. 程序校验与语义判断

Schema 检查字段形状、枚举、覆盖程度与 `block_ids` 的数量关系、`null` 与结束原因的
组合，以及复核结果与列表的关系。以下关联由 Runtime 或 Validator 对照调用记录检查。

- 请求中的来源和引文属于请求方实际收到的正文。
- 分配的 Need 编号唯一，报告中的编号属于本轮输入，正常完成时逐项齐全。
- 材料包的编号与原始 Need 对应，同一编号及同一正文 ID 分别唯一。
- 所有 `block_ids` 都对应实际取得的原文，正文与源文档快照一致。
- 材料包包含本轮及先前实际提供的正文与请求记录，包括尚未评估的项。
- 结束原因符合执行记录，复核路径属于当前候选，复核引文符合证据契约。

Grounder 判断原文对 Need 的相关性与覆盖程度，Extraction 和 Repair 判断语义及 IR 表达，
Reviewer 判断候选的忠实性。程序验证完成后仍依赖这些各自有原文依据的判断。

## 8. Grounder 输入与报告交付

给 Grounder 的 `needs` 数组使用 `assignedNeed` 结构，每项为 `need_id` 与原始 `need`。
Runtime 提供完整 `target`、目标正文以外已取得的 `additional_blocks`、已执行检索记录及预算提示。

Grounder 针对每项 Need 的 `question` 查找原文，并返回 `results`。

| 字段 | 含义 |
| --- | --- |
| `need_id` | 输入中已分配的编号 |
| `coverage` | 对该项问题的证据覆盖判断 |
| `block_ids` | 本次实际提供或检索取得、支持覆盖判断的正文块 ID |
| `detail` | 已取得原文回应了哪些部分，以及仍缺哪些证据 |

正常完成时，每个输入 Need 恰好对应一项结果。Runtime 告知本轮结束时，Grounder 返回
已经完成评估的项，此时 `results` 可以是输入 Need 的子集，也可以为空。
未完成评估的项由 Runtime 按第 4 节处理。

## 9. 修订交接

### Repair 的输入与补料

已有候选的当前 ReviewReport 为 `REVISE` 时，Pipeline 可以调用 Repair。
输入包含同一小节任务、同一 occurrence 集合的 `target`、当前完整 `candidate` 和对应的 `review`，以及已有的
ContextDelivery。存在修订历史时，可提供按时间排序的 `history`，每项包含此前版本的
`candidate` 和对应 `review`，当前版本通过前述顶层字段提供。候选版本与来源关联由
Runtime 核对，历史材料的使用方式由 Repair Prompt 定义。

Repair 发现影响修订的证据依赖时，复用第 2 节的 `request_context`。
Runtime 将 ContextDelivery 通过该次 `tool_call_id` 返回原 Repair 会话，Repair 阅读
正文后继续当前修订。最终提交完整候选，经过 Validator 后进入新一轮独立 Review。
格式或可确定的结构错误由 Validator 反馈给当前生成会话，供其重新提交完整候选。

Runtime 保留已取得正文、完整工具消息及完整候选的检查点。异常中断保存技术状态和
可恢复材料，恢复策略由运行实现管理。
