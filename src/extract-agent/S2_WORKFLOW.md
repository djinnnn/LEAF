# S2：基于按需检索的 RFC 规范语义提取

## 1. 阶段目标

S2 以预处理阶段生成的 `DocumentGraph` 为知识来源，针对目标 RFC 中的每个
BCP 14 Anchor 独立执行一次语义提取任务，输出带确定性 provenance 的
`SemanticUnit`。

S2 只提取 RFC 明确表达的局部规范语义，不构造 EFSM，不推断隐藏状态、状态
迁移、因果关系或协议通常行为。全局实体归一化、跨需求组合和形式模型构造属于
后续阶段。

整体流程如下：

```text
# 每个 Anchor 都是独立任务；上下文不会在 Anchor 之间共享。
DocumentGraph JSON
  -> BCP14 candidate selection
  -> target.anchor + target.block
  -> LLM 判断当前证据是否充分
       -> 充分：返回 extraction JSON
       -> 不充分：调用确定性检索工具，再次判断
  -> 本地 JSON 与 provenance 校验
  -> 补充确定性 ID
  -> SemanticUnit
  -> S2 batch JSON
```

设计上的核心分工是：

- LLM 判断是否缺少上下文、需要什么上下文，以及如何提取语义；
- 工具只从既有 `DocumentGraph` 确定性取数；
- LLM 不猜测引用目标，也不修改图；
- 本地程序负责输出结构、ID 和 provenance 的最终校验。

## 2. 输入边界

### 2.1 DocumentGraph

图由 RFC 预处理阶段生成并保存为 JSON，包含：

- `Document`：RFC 文档及来源；
- `Section`：章节层级；
- `Block`：paragraph、list item、definition、table 等原子文本块；
- `BCP14Anchor`：Block 中一个规范性关键词的位置；
- `Reference`：Block 发出的显式引用及其确定性解析结果。

主 RFC 的 Anchor 是候选任务，第一层外部 RFC 只作为可检索上下文，不进入主
RFC 的 Anchor 遍历。

### 2.2 BCP14Anchor

一个 Anchor 对应一次独立 extraction task：

```text
# offset 使用左闭右开区间 [start_offset, end_offset)。
BCP14Anchor
  id
  block_id
  keyword
  start_offset
  end_offset
```

同一 Block 中的多个 BCP 14 关键词分别形成多个任务。目标 Anchor 是唯一规范
提取边界；同一 Block 内的其他 Anchor 只能作为解释证据，不能自动成为新的提取
目标。

Candidate selection 会排除 BCP 14 boilerplate，并可按 `document_id` 限定目标
RFC。它不提前展开引用或固化上下文。

### 2.3 Block

Agent 的初始输入始终包含目标 Anchor 和完整来源 Block。Block 是最低解释上下
文，不计作工具检索上下文。

```text
# position 同时表达顺序与结构层级，例如 (2, 3, 1)。
Block
  id
  document_id
  section_id
  kind
  text
  position
  xml_pn
  xml_anchor
  structural_group_id
```

## 3. 多轮 Extraction Agent

每个 Anchor 创建全新的消息历史，避免其他 Anchor 的上下文污染。第一轮只提供：

- `target.anchor`；
- `target.block`。

模型可以直接提交最终 JSON，也可以调用一个或多个检索工具。工具结果加入同一
任务的消息历史后进入下一轮。`max_rounds=8` 表示一个 Anchor 最多允许 8 次
模型响应，不表示最多 8 次工具调用；一次模型响应可以包含多个 tool calls。

Agent 会拒绝：

- 重复的 tool call ID；
- 工具名称或参数不符合白名单 schema；
- 同一任务内参数完全相同的重复检索；
- 超过 `max_rounds`；
- 非法或字段不完整的最终 JSON；
- `used_context_ids` 声明了本轮未检索到的实体 ID。

## 4. 确定性检索工具

| 工具 | 返回内容 | 典型使用场景 |
|---|---|---|
| `get_block(block_id)` | 一个指定 Block | 已知精确 Block ID |
| `get_neighbors(block_id, before, after)` | 同 Section 的前后 Blocks | 主语、指代或附近限定条件 |
| `get_section(section_id)` | Section、直属 Blocks、直接子 Section | section-level scope |
| `get_structural_group(block_id)` | 同组 Blocks 及目标项的嵌套 Blocks | 列表引导句、嵌套列表、definition |
| `list_references(block_id)` | 引用描述，不展开目标正文 | 判断引用是否值得读取 |
| `read_reference(reference_id)` | 已解析 Section 内容或 Document 导航 | 引用内容可能影响核心字段 |

引用处理分为两步：先用 `list_references` 查看显式引用，再由模型判断是否调用
`read_reference`。Document 目标只提供顶层 Section 导航，不会一次展开全文。

检索必须遵循最小充分原则。额外内容只用于解释原始 Anchor，不能产生新的
SemanticUnit。

## 5. 输出数据结构

### 5.1 条件表达式

`precondition`、`trigger`、`guard` 和 `result` 使用
`ConditionExpression`：

```text
# NOT 必须有一个 operand；AND/OR 至少有两个 operands。
ConditionAtom
  text

ConditionGroup
  operator: AND | OR | NOT
  operands: list[ConditionExpression]
```

### 5.2 动作表达式

`action` 和 `variable_update` 使用 `ActionExpression`：

```text
# ALL 不声明顺序；SEQUENCE 必须由 RFC 明确支持顺序关系。
ActionAtom
  text

ActionGroup
  operator: ALL | SEQUENCE | CHOICE
  operands: list[ActionExpression]
```

### 5.3 SemanticCore

```text
# 不受 RFC 证据支持的字段必须为 null。
SemanticCore
  subject
  precondition
  trigger
  guard
  action
  variable_update
  result
```

字段含义：

- `subject`：被规范直接约束的协议实体，不一定是未来模型中的 actor；
- `precondition`：要求被考虑前已经成立的协议事实；
- `trigger`：激活要求的离散事件；
- `guard`：要求被考虑时决定其是否适用的逻辑条件；
- `action`：Anchor 直接约束的行为；
- `variable_update`：RFC 明确表达的内部数据修改；
- `result`：RFC 明确声明在行为或事件之后成立的事实。

动作的通常效果不能自动写入 `result`。例如 `close the connection` 不自动推出
`the connection is closed`。

### 5.4 ReviewInfo

```text
# rationale 只能来自 RFC；ambiguities 只记录影响形式化的未决问题。
ReviewInfo
  rationale: list[str]
  ambiguities: list[str]
```

`ambiguities` 应在必要检索完成后再报告。缺少可获取的上下文不是协议歧义；确定
性工具仍无法消除、且会影响后续形式化的区别才属于 ambiguity。

### 5.5 Provenance 与 SemanticUnit

```text
# semantic_unit_id 和 Provenance 均由本地程序确定性生成。
Provenance
  anchor_id
  source_block_id
  source_section_id
  normative_keyword
  used_context_ids

SemanticUnit
  semantic_unit_id
  provenance
  semantic_core
  semantic_review
```

`used_context_ids` 与“检索到的上下文”不同。它只记录实际影响最终语义的额外
Block 或 Section：

- 不包含初始 `target.block`；
- 不包含只用于导航的 Document 或 Reference ID；
- 不包含 `structural_group_id` 或任何 `:group:` ID；
- 不包含检索后未实际使用的内容。

一个 Anchor 可以输出零个、一个或多个 SemanticUnit，但只有多个规范约束能够
独立满足或违反、且无法由表达式结构忠实表示时，才应拆成多个单元。

## 6. 批次 JSON

全量脚本持续原子写入 S2 JSON，每完成一个 Anchor 保存一次检查点。顶层字段为：

| 字段 | 含义 |
|---|---|
| `schema_version` | 当前为 1 |
| `stage` | `S2` |
| `status` | `running`、`retrying` 或 `completed` |
| `document_id` | 候选 Anchor 所属主 RFC |
| `source_graph` | 输入图路径 |
| `provider` | LLM provider |
| `semantic_units` | 全部成功提取结果 |
| `anchor_runs` | 每个成功 Anchor 的运行统计 |
| `failed_anchors` | 失败 Anchor 与错误信息 |
| `statistics` | 从上述记录重新推导的汇总统计 |

`status=completed` 表示所有候选均已尝试，不代表 `failed_anchor_count=0`。

`anchor_runs` 保存：

- model；
- rounds；
- tool call count；
- retrieved context IDs；
- used context IDs；
- 对应 SemanticUnit IDs。

当前批次不保存每一轮的具体工具调用顺序，因此可以比较每个 Anchor 的总轮数和
总调用数，但不能从批次 JSON 还原逐轮 tool-call trace。

## 7. 运行准备

以下命令均从仓库根目录执行。先激活虚拟环境，并确保 provider 所需 API key
已经存在于当前 shell 环境；不要把密钥写入仓库或命令历史。

```bash
# 激活项目虚拟环境。
source .venv/bin/activate
```

当前实验使用旧项目中已有的 LLM 配置：

```text
# 配置文件只提供 backend/provider 参数；密钥仍来自环境变量。
/data/wuyue/Project/formalize/LEAF-DoE/workflow/src/llm/llm.toml
```

## 8. 生成 S2 输入图

如需从 RFC9250 重新生成第一层引用图，写入新路径，不覆盖已有实验输入：

```bash
# samples=0 关闭终端样例，只输出汇总并保存完整 JSON 图。
python3 scripts/inspect_rfc_graph.py \
  corpus/rfcxml/doq/rfc9250.xml \
  --samples 0 \
  --json artifacts/v2/rfc9250-depth1.json
```

该命令会解析 RFC9250，并加载其第一层外部 RFC。外部 RFC 的 Anchor 不参与
RFC9250 批次候选选择，但其 Section 和 Block 可供检索工具读取。

## 9. 运行单个 Anchor

单 Anchor 命令适合调试 prompt、工具和特定结构案例：

```bash
# stdout 是模型最终 JSON；运行统计写到 stderr。
python3 scripts/run_extraction_agent.py \
  artifacts/v2/rfc9250-depth1.json \
  RFC9250:section-5.7-2.3:A1 \
  --config /data/wuyue/Project/formalize/LEAF-DoE/workflow/src/llm/llm.toml \
  --provider relay \
  --max-rounds 8
```

这个脚本不修改批次文件。

## 10. 全量运行 RFC9250

```bash
# 输出目录必须已存在；默认拒绝覆盖已有文件。
python3 scripts/run_extraction_batch.py \
  artifacts/v2/rfc9250-depth1.json \
  artifacts/v2/rfc9250-s2.json \
  --document-id RFC9250 \
  --config /data/wuyue/Project/formalize/LEAF-DoE/workflow/src/llm/llm.toml \
  --provider relay \
  --max-rounds 8
```

除非明确希望丢弃旧结果，否则不要使用 `--overwrite`。

## 11. 重试失败 Anchor

失败重试读取原批次，只遍历 `failed_anchors`，并写入一份新的完整批次：

```bash
# 原始批次保持不变，重试结果写到新文件。
python3 scripts/retry_failed_extractions.py \
  artifacts/v2/rfc9250-depth1.json \
  artifacts/v2/rfc9250-s2.json \
  artifacts/v2/rfc9250-s2-complete.json \
  --config /data/wuyue/Project/formalize/LEAF-DoE/workflow/src/llm/llm.toml \
  --provider relay \
  --max-rounds 8
```

如果批次没有失败 Anchor，该脚本会拒绝运行。

## 12. 替换一个已经成功的 Anchor

当解析、检索或 prompt 修复后需要重跑一个原本成功的 Anchor，使用选择性替换
脚本，不重新运行全部 91 个任务：

```bash
# 只替换指定 Anchor，并保存为新的 corrected 批次。
python3 scripts/rerun_extraction_anchor.py \
  artifacts/v2/rfc9250-depth1.json \
  artifacts/v2/rfc9250-s2.json \
  artifacts/v2/rfc9250-s2-corrected.json \
  RFC9250:section-5.7-2.3:A1 \
  --config /data/wuyue/Project/formalize/LEAF-DoE/workflow/src/llm/llm.toml \
  --provider relay \
  --max-rounds 8
```

该脚本在新结果成功前不会创建输出；它拒绝输入输出同路径，也拒绝覆盖已有文件。

## 13. Evaluation 统计

汇总上下文工具使用和 ambiguity：

```bash
# 使用 corrected 文件作为当前 S2 最终实验结果。
python3 evaluation/scripts/analyze_context_usage.py \
  artifacts/v2/rfc9250-s2-corrected.json
```

列出每一类对应的 Anchor：

```bash
# show-anchors 会列出 retrieval、used-context、ambiguity 等具体 ID。
python3 evaluation/scripts/analyze_context_usage.py \
  artifacts/v2/rfc9250-s2-corrected.json \
  --show-anchors
```

当前 RFC9250 v2 corrected 结果为：

| 指标 | 数值 |
|---|---:|
| Candidate Anchors | 91 |
| Successful Anchors | 91 |
| Failed Anchors | 0 |
| SemanticUnits | 91 |
| 调用上下文工具 | 36 / 91（39.56%） |
| 实际使用上下文 | 29 / 91（31.87%） |
| 检索但未使用 | 7 / 91 |
| 无检索 | 55 / 91 |
| Tool calls | 91 |
| 模型报告 ambiguity | 2 / 91（2.20%） |

其中 `model-reported ambiguity` 是一次运行的模型报告结果，不等同于 RFC9250
客观歧义总量。

## 14. 主要源码与脚本

| 文件 | 责任 |
|---|---|
| `candidate_selection.py` | 选择目标 RFC 的 BCP14 Anchor |
| `extraction_agent.py` | 管理单 Anchor 多轮对话与终止条件 |
| `retrieval_tools.py` | 从 DocumentGraph 确定性查询上下文 |
| `retrieval_tool_adapter.py` | 将查询暴露为原生 function tools |
| `extraction_output.py` | 定义并校验模型 JSON schema |
| `semantic_unit_builder.py` | 补充 ID 和 provenance，构造强类型对象 |
| `semantic_models.py` | 定义 SemanticUnit 相关数据结构 |
| `llm_backend.py` | 复用既有 LLM backend 配置和原生 tool calling |
| `prompts/semantic_extraction.txt` | 语义、检索和推理边界 |
| `scripts/run_extraction_agent.py` | 单 Anchor 调试入口 |
| `scripts/run_extraction_batch.py` | 全量批次入口 |
| `scripts/retry_failed_extractions.py` | 失败 Anchor 重试与合并 |
| `scripts/rerun_extraction_anchor.py` | 成功 Anchor 选择性重跑与替换 |
| `evaluation/scripts/analyze_context_usage.py` | 上下文和 ambiguity 统计 |

## 15. 复现与解释注意事项

1. 比较批次前先确认 `source_graph`、prompt、模型和 provider 是否一致。
2. v1 与 v2 的外部 RFC 结构不同，tool-call 变化不能只归因于模型随机性。
3. `retrieved_context_ids` 的数量不是 tool-call 数量；一次工具调用可以返回多个
   Block 或 Section ID。
4. 工具调用具有模型决策成分；即使输入相同，重复实验仍可能产生不同调用路径。
5. 原始批次、失败重试批次和 corrected 批次应分别保存，不要覆盖，以便论文中
   追踪系统修复带来的变化。
6. S3 应读取完成且经过检查的 S2 批次，并继续保留所有 SemanticUnit provenance
   和 ambiguity，不应重新解释为未经标记的模型事实。
