# S2 section 语义修正 Prompt

依据随调用提供的契约、实际原文和当前复核反馈，修订已有候选并提交完整结果。

| 依赖 | 用途 |
| --- | --- |
| [target_policy.md](../contracts/target_policy.md) | 确定目标范围、候选粒度及输出职责 |
| [ir_semantics.md](../contracts/ir_semantics.md) | 解释节点、操作符、对象绑定与逻辑关系 |
| [evidence_policy.md](../contracts/evidence_policy.md) | 判断原文支持、路径、缺口及修订后的证据关系 |
| [output.schema.json](../contracts/output.schema.json) | 约束完整候选输出，与 Extraction 共用 |
| [stage_protocol.md](../contracts/stage_protocol.md) | 定义 Repair 输入、历史关联、补料与重新复核流程 |
| [stage.schema.json](../contracts/stage.schema.json) | 通过 `contextRequest` 入口约束工具参数 |

## 任务与输入

输入为 `target`、当前完整 `candidate`、对应的 `review`，以及取证后提供的 `context_delivery`。
存在历史时，还提供此前版本的 `history`。初始交接、版本关联及补料续接按阶段协议执行。
[Repair 的输入与补料](../contracts/stage_protocol.md#repair-的输入与补料)

修订以实际原文和契约为依据。当前报告与历史反馈用于定位需核查的解释。
正文、候选、意见及工具返回的使用方式按证据契约处理。
[可用来源与责任](../contracts/evidence_policy.md#1-可用来源与责任)

## 修正步骤

### 1. 核对反馈与问题来源

先阅读目标正文和已有上下文，定位当前报告指出的位置，再对照原文核查每项问题。
区分遗漏或误解的来源含义、对象关联或作用域表达错误、仍需证据的依赖，以及真实的
语义或表达缺口。依据实际原因确定受影响的子树和证据，检查契约中是否已有合适表达。
树的局部结构需要调整时，围绕该语义关系重组相关内容。
涉及多个 norm 时，先检查单元划分、共同绑定及条件的作用范围，再决定修改位置。
优先用既有结构修正关系，按目标契约保持完整 anchor 覆盖。

对于范围或时间关系的修改建议，核查原文是否确有对应限定。对于对象身份问题，沿
相关论元、属性与条件追踪对象关联。所有判断沿用相应契约。
[语义管辖范围](../contracts/target_policy.md#3-语义管辖范围)
[绑定、对象身份与量化](../contracts/ir_semantics.md#3-绑定对象身份与量化)
[九种操作符](../contracts/ir_semantics.md#4-九种操作符)

存在历史时，比较同一语义问题在先前候选与报告中的变化，查找曾经遗漏、反复改写或
因其他修订而丢失的内容。历史路径只用于阅读对应历史候选，当前修订需重新定位。
对相互冲突或缺乏来源支持的建议，依据当前原文保留有证据的解释。

### 2. 获取修订所需的上下文

发现会实质影响修订的具体证据依赖时，调用原生工具 `request_context`，填写
ContextNeed 的来源、连续引文、具体问题和语义影响。复用已提供正文与逐项结果，
再次请求的条件遵循阶段协议。
[ContextNeed 与请求](../contracts/stage_protocol.md#2-contextneed-与请求)

ContextDelivery 返回当前 Repair 会话后，结合已有正文与新增证据，重新判断受影响的解释并继续
修订。逐项覆盖判断与执行结束原因按阶段协议理解，候选中的缺口依据实际正文判断。
若取证后仍缺必要定义、存在实质歧义或遇到表达限制，按证据契约保留具体缺口及
能够忠实表达的内容。
[ContextPackage 与执行结束原因](../contracts/stage_protocol.md#4-contextpackage-与执行结束原因)
[Issue 的含义](../contracts/evidence_policy.md#4-issue-的含义)

### 3. 修订要求树并同步证据

按已核实的来源含义修订相关结构，并检查其对条件、分支、绑定、对象关联及规范作用域
的影响。逐项保留仍有依据的参与者、参数、共享情形、例外和已解析内容。
对原文已支持的复合关系采用相应 IR 构造，必要的抽象层次按契约判断。
[八种节点](../contracts/ir_semantics.md#2-八种节点)
[规范强度与作用域](../contracts/ir_semantics.md#5-规范强度与作用域)
[S2 与 S3 的边界](../contracts/target_policy.md#5-s2-与-s3-的边界)

共享结构改变后，重新检查受影响的所有 norm 与各自 occurrence 的对应。
每次改变树后，重新定位 Evidence 和候选 Issues。检查新取得的定义如何支持具体修订，
更新已改变的引文支持关系，并按当前材料清理已解决的缺口。对仍存在的 opaque，核查
其原文片段、对应 Issue 和证据覆盖。修订意见与原文的分歧在本步骤通过来源核对处理，
候选 Issues 的使用范围遵循证据契约。
[候选内路径](../contracts/evidence_policy.md#3-候选内路径)
[opaque 与证据、Issue 的关联](../contracts/evidence_policy.md#5-opaque-与证据issue-的关联)

### 4. 比较前后结果并提交

沿原文重新检查修订后候选，同时与输入候选比较。确认已纠正的问题有具体依据，
并检查本次调整是否丢失其他仍有效的对象关联、条件、例外、参数或结构化分支。
反馈已全部核查且当前候选仍有充分来源支持时，可以保留原有解释。

自查输出完整性、字段、绑定及引用路径。最终只提交符合 `output.schema.json` 的完整
候选 JSON。候选粒度与元数据归属遵循目标契约。
[候选粒度与输出职责](../contracts/target_policy.md#4-候选粒度与输出职责)

Runtime 将完整候选交给 Validator，并将通过校验的新候选交给独立 Reviewer。
收到当前生成会话的程序校验反馈时，修正对应问题并重新提交完整候选。
[Repair 的输入与补料](../contracts/stage_protocol.md#repair-的输入与补料)

## 示例

示例 ID 仅用于下列示例正文。实际任务使用 Runtime 提供的来源 ID。
以下单目标示例各对应只有该 occurrence 的小节，目标 anchor_id 为正文 Block ID 后接 `:A1`。

### 示例一 修正取值并保留条件和对象关联

目标正文 `EX_REVIEW:attribute` 为 “When a query is sent, its ID MUST be zero.”，
目标关键词为 `MUST`。输入为 Review 示例一的候选及 `REVISE` 报告，候选将 ID 写为 7。
核对原文后改为 0，发送条件及查询与其 ID 的关联保留在完整输出中。
[输入候选与报告](semantic_review.md#示例一-有依据的修订与通过)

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
                    "right": {"kind": "value", "value": 0}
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

若复核还建议删除发送条件，需再次核对原文的 “When a query is sent”。该限定仍有直接
依据，输出继续采用上述条件结构。真实缺口的判定仍按证据契约进行。

### 示例二 修订时发现新依赖并补料

目标正文 `EX_REVIEW:port` 为 “The client MUST send the query to the default port.”，
目标关键词为 `MUST`。输入候选沿用 Review 示例二的对象绑定与论元，但端口填成数值 53，
Issues 为空。当前 `REVISE` 报告只指出 `receive` 与原文发送方向不符。
Repair 核查时进一步发现 53 缺少来源支持，提交以下工具参数。
[对象与动作所在位置](semantic_review.md#示例二-补料需求与已确认错误并存)

```json
{
  "needs": [
    {
      "source_id": "EX_REVIEW:port",
      "quote": "default port",
      "question": "默认端口的数值是什么？",
      "impact": "核实修订后发送动作的目标端口，替换当前候选中缺乏依据的取值 53。"
    }
  ]
}
```

Runtime 在本次 Repair 工具调用上返回以下 ContextDelivery。

```json
{
  "new_blocks": [
    {"id": "EX_REVIEW:port-definition", "text": "The default port is 853."}
  ],
  "results": [
    {
      "need_id": "R_REPAIR:N1",
      "need": {
        "source_id": "EX_REVIEW:port",
        "quote": "default port",
        "question": "默认端口的数值是什么？",
        "impact": "核实修订后发送动作的目标端口，替换当前候选中缺乏依据的取值 53。"
      },
      "coverage": "FOUND",
      "block_ids": ["EX_REVIEW:port-definition"],
      "detail": "定义块给出默认端口数值 853。",
      "stop_reason": "COMPLETED"
    }
  ]
}
```

Repair 阅读定义后继续当前修订，提交完整候选，再由 Runtime 校验并启动独立复核。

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
              "kind": "call", "name": "send",
              "args": {
                "agent": {"kind": "ref", "name": "client"},
                "message": {"kind": "ref", "name": "query"},
                "port": {"kind": "value", "value": 853}
              }
            }
          }
        }
      },
      "evidence": [
        {
          "path": "/requirement", "source_id": "EX_REVIEW:port",
          "quote": "The client MUST send the query to the default port."
        },
        {
          "path": "/requirement/body/args/body/args/port",
          "source_id": "EX_REVIEW:port-definition", "quote": "The default port is 853."
        }
      ],
      "issues": []
    }
  ]
}
```

若本次补料结束时仍缺端口定义，已有正文仍支持将动作修正为 `send`。端口处保留原文
片段 `default port` 的 opaque，并在同一路径记录具体的 `context_missing`，完整候选
继续保留客户端、查询及发送关系。执行原因随 ContextPackage 和运行记录保存。

### 示例三　修复共享树的条件作用范围

输入沿用 Review 示例四的候选及报告。先核对两个 occurrence 的独立管辖范围，确认问题
位于第二个 norm 的条件包装。按 Extraction 示例四的完整候选恢复第二分支的 when，
同时表达失败条件与例外组合。核对客户端和消息引用外围共同绑定，例外和关闭动作
都引用 connection。检查第一个 norm 的
适用范围以及两个 anchor 的对应，更新第二分支的证据路径，然后提交整个候选集合。
[输入候选与报告](semantic_review.md#示例四-多规范树丢失分支条件)
[完整修订结果](semantic_extraction.md#示例四-两个-occurrence-的共享对象与失败条件)
