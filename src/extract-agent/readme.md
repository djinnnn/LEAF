语义提取阶段改成一个受控的 retrieval agent：
# iterative semantic extraction with on-demand context retrieval
PrimaryNode - >LLM判断当前信息是否足够 -> 必要时调用检索工具 -> 补上下文 -> 继续语义提取

LLM/Agent负责判断：当前语义是否缺上下文、缺什么上下文、是否需要继续检索。
工具负责确定性取数：section、node、xref、definition、邻接 block 等。
LLM不负责“猜引用目标”

# Input
S0 的 `rfc-parser.py` 生成 `DocumentGraph`，candidate selection 从目标 RFC
中逐个选择 `BCP14Anchor`。每个 anchor 是一次独立 extraction task 的边界。
上下文不在预处理阶段固化，由 Agent 根据 `block_id` 从 DocumentGraph
开始按需检索。

# Output：SemanticUnit

# 工具：Agent 可以调用的工具
get_section(rfc_id, section_id)
get_block(block_id)
get_neighbors(block_id)
get_references(block_id)
resolve_reference(reference)
get_definition(term)
get_rfc_section(rfc_id, section_id) #跨 rfc_section
通过确定性工具检索，但是让 llm 来判断这部分是否要用做语义提取的上下文

# 策略：
1. 检索策略：当缺少上下文会导致某个核心语义字段无法确定、可能错误或不完整时，才检索；
2. reference 的处理策略：但是不是所有检索到的 reference 都应该展开，只有影响核心字段的部分才被采用，来提取核心语义
3. 迭代控制：需要定：
- max_rounds
- max_context_nodes
- 重复 retrieval 去重
- 防止循环引用
- token budget

## 单轮决策的结构设计：
```
{
  "decision": "accept_context",
  "candidate_id": "block-5.2-p3",
  "affects_fields": ["action", "condition"],
  "reason": "This block defines when and how the packet must be discarded."
}
```
