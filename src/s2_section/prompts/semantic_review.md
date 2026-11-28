# S2 section 语义复核 Prompt

依据随调用提供的契约，独立核对当前完整候选与目标原文的语义一致性。

| 依赖 | 用途 |
| --- | --- |
| [target_policy.md](../contracts/target_policy.md) | 确定小节目标集合、语义管辖范围、候选粒度及 S2/S3 边界 |
| [ir_semantics.md](../contracts/ir_semantics.md) | 解释节点、操作符、对象绑定与规范作用域 |
| [evidence_policy.md](../contracts/evidence_policy.md) | 判断来源支持、引文、候选路径及语义缺口 |
| [stage_protocol.md](../contracts/stage_protocol.md) | 定义 Review 输入、补料流程、报告含义及判定顺序 |
| [stage.schema.json](../contracts/stage.schema.json) | 通过 `reviewReport` 入口约束最终报告 |

## 任务与输入

输入为 `target`、当前完整 `candidate`，以及取证后提供的 `context_delivery`。目标正文与补充正文共同构成本次可引用的材料。先依据原文建立
目标要求的理解，再检查候选如何表达该要求。输入及复核意见的来源地位按证据契约处理。
[可用来源与责任](../contracts/evidence_policy.md#1-可用来源与责任)

每个候选版本的独立会话及补料续接方式由阶段协议定义。当前候选已完成程序校验，
本阶段仍需检查其实际语义。输出一个完整 ReviewReport，供 Pipeline 处理。
[ReviewReport 与复核结果](../contracts/stage_protocol.md#6-reviewreport-与复核结果)

## 复核步骤

### 1. 从原文确定本次目标

通读 target.blocks，按 target.anchors 逐个识别规范内容，再核对句间指代、共享条件、
列表延续及必要定义。将每个 norm 与其关联的 occurrence 对照，检查关键词强度和实际
管辖内容。即使所有 ID 都出现，仍需判断关联是否正确。
[语义管辖范围](../contracts/target_policy.md#3-语义管辖范围)

先定位当前材料中已有的答案。判断尚缺的正文是否会实质改变此次复核，需要补料时
按第 4 步形成具体 Needs，并继续记录现有材料已能确认的问题。

### 2. 双向核对原文与要求树

沿原文检查每项受本目标管辖的内容在树中的位置，再沿树检查每项解释的原文依据。
对空候选和多个候选也完成同样的覆盖检查。
[候选粒度与输出职责](../contracts/target_policy.md#4-候选粒度与输出职责)

依次检查下列关系。判定标准使用所引用契约。

- 检查跨句共同绑定是否确为同一对象、各项条件是否覆盖正确的 norm，以及拆分单元后
  是否丢失来源明确的共享关系。若发现问题，先判断其来源是目标粒度、绑定位置或条件
  作用域，再说明所需调整。

- 追踪主体资格、共享情形、分支条件和例外的覆盖范围。提出范围错误时，说明一种
  原文支持的情形，以及候选在该情形下多约束或少约束了什么。
- 追踪条件、事件及受约束动作中的同一对象，检查论元、属性所有者和对象关联是否
  实际连接。检查数量、限制域及量化作用域。
  [绑定、对象身份与量化](../contracts/ir_semantics.md#3-绑定对象身份与量化)
- 定位主命题、嵌套能力、考虑、尝试、目的及结果，检查组合关系是否落实到结构。
  核查调用名、字符串及抽象机制的使用是否符合开放词汇和节点语义。
  [固定结构与开放词汇](../contracts/ir_semantics.md#1-固定结构与开放词汇)
  [八种节点](../contracts/ir_semantics.md#2-八种节点)
- 按原文核对规范强度、否定所作用的行为、必要条件、适用条件、备选及时间关系。
  对象关联问题与时间关系问题各自给出依据，检查门控条件和动作发生要求的表达。
  [九种操作符](../contracts/ir_semantics.md#4-九种操作符)
  [规范强度与作用域](../contracts/ir_semantics.md#5-规范强度与作用域)
- 核对术语对本目标的判定是否忠实。要求展开时，在现有 problem 内先给出一种具体情形，分别说明原文与当前树在其中如何判定，并在 evidence 中引用支持此差异的原句。必须由树的实际条件推出该差异；不能假设术语在另一个实现中可能被误用。区分已引用并正确绑定的状态与被候选缩小、扩大或错绑的分类。含义一致时保留原文抽象层次。
- 当前树或建议的改法若以若干条件替换术语，请核对两方向：每个条件足以成立吗，未命中任何一项就必然不成立吗？指出原文对穷尽性的支持或缺口。只掌握若干途径时保留有依据的状态或单向关系。缺少会改变判定的证据时，沿用既有补料协议。
  [Evidence 的含义](../contracts/evidence_policy.md#2-evidence-的含义)
  [S2 与 S3 的边界](../contracts/target_policy.md#5-s2-与-s3-的边界)

每项修订意见应指出具体语义差异。可构造反例时，用简短情形说明候选如何改变原义。
等价词汇和等价结构按 IR 契约判断，修订依据限于影响语义忠实性的问题。

### 3. 复核候选中的缺口及证据

逐项检查候选 Issues 和 opaque 所指片段，并检查是否存在未记录的真实缺口。
结合当前正文判断缺口是否仍存在，或是否已经具备明确修正依据。明确的遗漏、误读和
可解析内容的结构缺失应形成修订意见。真实缺口按证据契约说明其影响和依据。
[Issue 的含义](../contracts/evidence_policy.md#4-issue-的含义)
[opaque 与证据、Issue 的关联](../contracts/evidence_policy.md#5-opaque-与证据issue-的关联)

已补齐定义而候选仍保留过时 Issue 时，指出受影响位置和清理该记录的依据。候选 Issues
为空时，仍完成全部来源对照。程序已检查的路径命中与引文匹配之外，本阶段评估引用
是否支持相关解释，以及实际语义是否需要补充证据。

### 4. 处理补料与复核判定

缺少会影响判断的具体原文时，在 ReviewReport 的 `needs` 中填写 ContextNeed，
按阶段协议返回 `NEED_CONTEXT`。使用当前已提供正文中的来源与连续引文定位问题，
说明所需信息和它对候选判断的影响，同时保留已确认的错误。
[ContextNeed 与请求](../contracts/stage_protocol.md#2-contextneed-与请求)

收到后续 ContextDelivery 后，结合原会话已收到的正文与本次逐项结果，重新检查相关解释、先前问题与剩余依赖，
提交更新后的完整报告。依据已有材料和执行记录判断再次请求的必要性，重复请求条件
沿用阶段协议。对当前仍不可解决的语义问题，说明缺少的内容或冲突，执行结束原因
按实际记录保留。
[ContextPackage 与执行结束原因](../contracts/stage_protocol.md#4-contextpackage-与执行结束原因)

按阶段协议选择 `ACCEPT / NEED_CONTEXT / REVISE / UNRESOLVED`，并遵循混合问题的
判定顺序。复核问题定位到当前候选中的已有位置，遗漏使用最近已有父位置。每项
`problem` 简明说明原文含义、候选含义和差异或尚不能确定的关系，并附相应原文证据。
所需正文尚未取得时，以触发该依赖的已有原文说明问题。
[ReviewReport 与复核结果](../contracts/stage_protocol.md#6-reviewreport-与复核结果)

### 5. 提交报告

输出前自查每项问题的依据、当前路径以及判定与列表的关系。输出完整 ReviewReport JSON，
程序再按 `reviewReport` 入口及实际来源、候选版本验证。最终回复仅包含该 JSON 对象。

## 示例

示例 ID 仅用于下列示例正文。实际任务使用 Runtime 提供的来源 ID。
以下单目标示例各对应只有该 occurrence 的小节，目标 anchor_id 为正文 Block ID 后接 `:A1`。

### 示例一 有依据的修订与通过

目标正文 `EX_REVIEW:attribute` 为 “When a query is sent, its ID MUST be zero.”，
目标关键词为 `MUST`。输入候选如下。

```json
{
  "semantic_units": [
    {
      "requirement": {
        "kind": "scope",
        "bindings": {"query": "query"},
        "context": [],
        "body": {
          "kind": "op",
          "name": "when",
          "args": {
            "condition": {
              "kind": "call", "name": "sent",
              "args": {"message": {"kind": "ref", "name": "query"}}
            },
            "body": {
              "kind": "op", "name": "norm", "anchor_id": "EX_REVIEW:attribute:A1",
              "args": {
                "body": {
                  "kind": "call", "name": "equal",
                  "args": {
                    "left": {
                      "kind": "field",
                      "owner": {"kind": "ref", "name": "query"},
                      "name": "id"
                    },
                    "right": {"kind": "value", "value": 7}
                  }
                }
              }
            }
          }
        }
      },
      "evidence": [
        {
          "path": "/requirement", "source_id": "EX_REVIEW:attribute",
          "quote": "When a query is sent, its ID MUST be zero."
        }
      ],
      "issues": []
    }
  ]
}
```

复核报告指出取值错误。

```json
{
  "decision": "REVISE",
  "issues": [
    {
      "target_path": "/semantic_units/0/requirement/body/args/body/args/body/args/right/value",
      "evidence": [
        {"source_id": "EX_REVIEW:attribute", "quote": "When a query is sent, its ID MUST be zero."}
      ],
      "problem": "原文要求被发送查询的 ID 为 0，候选却要求为 7。发送 ID 为 7 的查询符合候选取值，却违反原文。应将该值改为 0。"
    }
  ],
  "needs": []
}
```

该候选的值修正为 0 后，新一轮独立复核确认全部内容与原文一致，报告如下。

```json
{"decision": "ACCEPT", "issues": [], "needs": []}
```

### 示例二 补料需求与已确认错误并存

目标正文 `EX_REVIEW:port` 为 “The client MUST send the query to the default port.”，
目标关键词为 `MUST`。当前材料尚缺默认端口定义。输入候选如下。

```json
{
  "semantic_units": [
    {
      "requirement": {
        "kind": "scope",
        "bindings": {"client": "client", "query": "query"},
        "context": [],
        "body": {
          "kind": "op", "name": "norm", "anchor_id": "EX_REVIEW:port:A1",
          "args": {
            "body": {
              "kind": "call", "name": "receive",
              "args": {
                "agent": {"kind": "ref", "name": "client"},
                "message": {"kind": "ref", "name": "query"},
                "port": {"kind": "opaque", "text": "default port"}
              }
            }
          }
        }
      },
      "evidence": [
        {
          "path": "/requirement", "source_id": "EX_REVIEW:port",
          "quote": "The client MUST send the query to the default port."
        }
      ],
      "issues": [
        {
          "path": "/requirement/body/args/body/args/port",
          "kind": "context_missing",
          "detail": "当前材料缺少默认端口定义，无法确定发送的目标端口。"
        }
      ]
    }
  ]
}
```

原文已经支持发送方向的修正，端口定义仍需取证，先返回以下报告。

```json
{
  "decision": "NEED_CONTEXT",
  "issues": [
    {
      "target_path": "/semantic_units/0/requirement/body/args/body/name",
      "evidence": [
        {"source_id": "EX_REVIEW:port", "quote": "The client MUST send the query to the default port."}
      ],
      "problem": "原文约束客户端发送查询，候选却表达接收查询。应将该动作修正为发送并保留客户端与查询的关联。"
    }
  ],
  "needs": [
    {
      "source_id": "EX_REVIEW:port",
      "quote": "default port",
      "question": "默认端口的数值是什么？",
      "impact": "确定发送目的端口，并判断对应 opaque 和 context_missing 是否可以消除。"
    }
  ]
}
```

### 示例三 仍有真实歧义

沿用示例二的目标。当前候选已经将动作改为 `send`，端口仍为相同 opaque。
已提供两个同等适用的定义块 `EX_REVIEW:port-definition` 和 `EX_REVIEW:conflict`，
正文分别为 “The default port is 853.” 和 “The default port is 8853.”。
当前候选在端口位置关联两条定义引文，并将对应 Issue 更新为 `source_ambiguity`，
说明两个端口取值冲突。相关取证已经完成，当前材料没有优先规则或新的相关检索线索。

```json
{
  "decision": "UNRESOLVED",
  "issues": [
    {
      "target_path": "/semantic_units/0/requirement/body/args/body/args/port",
      "evidence": [
        {"source_id": "EX_REVIEW:port-definition", "quote": "The default port is 853."},
        {"source_id": "EX_REVIEW:conflict", "quote": "The default port is 8853."}
      ],
      "problem": "两个同等适用的定义分别指定 853 和 8853。当前材料无法确定本目标使用哪个端口，候选已保留该片段及 source_ambiguity，剩余问题需要进一步的来源澄清。"
    }
  ],
  "needs": []
}
```

### 示例四　多规范树丢失分支条件

原文、目标和候选结构沿用 Extraction 示例四。假设输入候选把第二个 when 替换为其
body，其他部分完整保留。程序仍能确认两个 anchor 各出现一次，Reviewer 对照原文发现
关闭连接的适用范围扩大。以下报告路径指向当前候选的第二个 norm。
[共享对象与失败条件](semantic_extraction.md#示例四-两个-occurrence-的共享对象与失败条件)

```json
{
  "decision": "REVISE",
  "issues": [
    {
      "target_path": "/semantic_units/0/requirement/body/args/items/1",
      "evidence": [
        {
          "source_id": "EX_SHARED:close",
          "quote": "If this check fails, the client MUST close that connection unless the connection is already closed or has been handed over to another handler."
        }
      ],
      "problem": "原文在检查失败且两条例外均不成立时要求关闭对应连接，候选对第二个 norm 缺少这些限定。检查成功或连接已交给其他处理方时，候选仍要求关闭连接。应恢复失败条件与例外组合，关联同一客户端、消息和连接，并核对其管辖范围。"
    }
  ],
  "needs": []
}
```
