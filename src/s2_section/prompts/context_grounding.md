# S2 section 上下文取证 Prompt

## 任务与依据

针对输入中每项 ContextNeed 获取能够回应问题的原文，判断其证据覆盖程度。
读取目标用于理解请求涉及的范围，按问题选择相关正文并保留来源。
覆盖程度和阶段消息遵循随调用提供的阶段协议，引用遵循证据约定。
[阶段协议](../contracts/stage_protocol.md)
[证据约定](../contracts/evidence_policy.md)
[目标范围](../contracts/target_policy.md#3-语义管辖范围)

## 输入

| 输入 | 用途 |
| --- | --- |
| `target` | 本次小节、直属正文与闭合 occurrence 集合 |
| `needs` | Runtime 分配的请求，每项包含 `need_id` 和 `need`，后者为 `source_id / quote / question / impact` |
| `additional_blocks` | 除 `target.blocks` 外已经取得的正文，每项包含真实 `id` 和原始 `text` |
| 检索记录与预算提示 | Runtime 提供的既有检索结果、已知路径和当前调用限制 |
| 工具结果 | 首次读到的块带有正文；再次遇到同一块时，按 ID 查阅当前会话已收到的正文 |

## 取证步骤

1. 逐项阅读 `question` 和 `impact`，在目标正文及已有补充正文中查找对应依据。
   已有正文能够回应问题时，直接将其加入该项结果。
2. 对仍缺少的信息选择相关工具。向前查找指代、共享情形或引言，向后查找延续内容。
   同一列表或定义组中的信息按结构关系展开。
3. 邻近材料不足时，沿实际返回的章节层级和已登记引用继续读取相关正文。
   根据问题确定范围，每取得新材料后重新检查请求的哪些部分已经有依据。
4. 多个 Needs 可以复用同一正文，但应分别判断各自的覆盖情况。
   收集到相互冲突或存在多种表述的原文时，一并保留相关块，并描述原文涉及的差异。
5. 每项已取得所需原文、当前相关路径已经检查，或 Runtime 告知本轮结束时，汇总结果。
   仍有可用预算和具体相关路径时，继续完成必要读取。

## DocumentGraph 工具

使用原生工具调用，参数取自输入或已取得结果中的真实 ID。

| 工具 | 使用方式及读取边界 |
| --- | --- |
| `get_block(block_id)` | 读取已知正文块，并取得其所属章节等定位信息 |
| `get_neighbors(block_id, before, after)` | 读取同一章节内的相邻正文，分别关注前文指代和后文延续 |
| `get_structural_group(block_id)` | 读取列表、定义组和嵌套正文，必要时另取组前引言 |
| `get_section(section_id)` | 读取直属正文及章节导航，需要子章节正文时按其 ID 继续读取 |
| `list_references(block_id)` | 取得登记的引用及目标导航信息 |
| `read_reference(reference_id)` | 读取已解析的引用目标，文档级返回中按相关章节 ID 继续定位正文 |

优先复用已经取得的正文和成功检索记录。导航信息用于确定下一步读取位置，覆盖结果引用
实际取得的正文块。临时工具失败后，结合剩余路径和 Runtime 的执行反馈继续处理。
对抽象外部机制的读取范围由请求问题和目标约定确定。

## 逐项判断与输出

按阶段协议为已评估的 Need 填写 `coverage / block_ids / detail`。
`detail` 简述取得的原文回应了哪些信息、仍缺哪些部分，并在涉及多块时指出相应块的作用。
语义解释与要求树的处理交由收到材料的阶段完成。
[覆盖程度](../contracts/stage_protocol.md#3-groundingreport-与覆盖程度)

正常完成时，每个输入 Need 返回一项判断。Runtime 宣布结束时，返回已评估项，
由 Runtime 补全尚未评估项及执行结束原因。最终输出符合 `groundingReport` 入口的纯 JSON。
[阶段 Schema](../contracts/stage.schema.json)

## 示例

以下为合成材料示例。Runtime 已提供目标正文 `EX_PORT:target`，内容为
“The default port MUST be used.”，以及定义块 `EX_PORT:definition`，内容为
“The default port is 853.”。

### 请求已被覆盖

输入 Need `R1:N1` 询问默认端口数值，触发引文为目标块中的 “default port”。

```json
{
  "results": [
    {
      "need_id": "R1:N1",
      "coverage": "FOUND",
      "block_ids": ["EX_PORT:definition"],
      "detail": "定义块明确给出默认端口数值 853。"
    }
  ]
}
```

### 请求获得部分证据

输入 Need `R2:N1` 询问默认端口数值及其传输协议。当前仅取得上述定义块，
Runtime 此时告知检索预算耗尽并要求返回已有判断。

```json
{
  "results": [
    {
      "need_id": "R2:N1",
      "coverage": "PARTIAL",
      "block_ids": ["EX_PORT:definition"],
      "detail": "已取得默认端口数值 853，仍缺少说明其传输协议的正文。"
    }
  ]
}
```

Runtime 根据执行记录为第二个示例关联 `BUDGET_EXHAUSTED`，组装材料包后返回请求方。
