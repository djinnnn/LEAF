# S2 section 语义提取 Prompt

依据随调用提供的契约完成局部语义提取，必要证据通过 `request_context` 取得。

| 依赖 | 用途 |
| --- | --- |
| [target_policy.md](../contracts/target_policy.md) | 确定目标身份、管辖范围、候选粒度和元数据职责 |
| [ir_semantics.md](../contracts/ir_semantics.md) | 解释节点、操作符、绑定与逻辑作用域 |
| [evidence_policy.md](../contracts/evidence_policy.md) | 确定来源支持关系、路径含义及缺口分类 |
| [output.schema.json](../contracts/output.schema.json) | 约束最终候选输出的字段和形状 |
| [stage_protocol.md](../contracts/stage_protocol.md) | 定义上下文请求、返回材料及阶段交接 |

## 任务与输入

阅读选定小节的全部直属正文，共同解析 target.anchors 中的全部目标，生成完整候选，
保留原文的对象指代、条件关系、证据及当前尚未解决的缺口。

| 输入 | 使用方式 |
| --- | --- |
| `target.section` | 确定本次小节及导航位置 |
| `target.blocks` | 按原文顺序阅读全部直属正文，包括列表引言和各层列表项 |
| `target.anchors` | 定位本次闭合目标集合及各自规范关键词 |
| ContextDelivery | `request_context` 返回本次请求的逐项结果 `results`，以及本会话新取得的正文 `new_blocks` |

首轮输入为 `target`。工具结果可以引用本会话已收到的块，即使 `new_blocks` 为空。
读取其中的实际正文，核对它对目标的影响，并继续当前候选的解析。
原文及其他输入的使用方式遵循证据契约。

## 提取步骤

### 1. 阅读目标与当前材料

先通读 target.blocks，定位每个 anchor，再追踪各 occurrence 管辖的内容、共享对象、
分支条件、例外和必要定义。检查列表引言与每个条目的关系，确定相关要求如何共同组织。
目标集合、候选粒度和覆盖要求按目标契约判断。
[输入单元与 occurrence 身份](../contracts/target_policy.md#2-输入单元与-occurrence-身份)
[候选粒度与输出职责](../contracts/target_policy.md#4-候选粒度与输出职责)

先检查当前正文和已有材料包是否已经包含所需信息。找到的定义和限定应落实到相关对象、
条件或关系的结构中。仍影响目标的证据依赖按第 3 步处理。

### 2. 建立局部要求树

按以下顺序组织本次目标集合的要求树。

1. 通读原文并追踪跨句指代，识别各目标涉及的参与者、对象及其关联，为需要重复引用的
   对象选择可读的局部名字。
2. 逐个 anchor 确定其内容、适用条件、量词范围和例外，识别共同限定和仅属于某个 norm
   或正文分支的限定。
3. 依据这些关系选择 SemanticUnit 的边界和最小共同绑定位置，再安排各 norm 及其条件。
   按目标契约检查拆分会丢失的指代，再用两个不同的域内对象核对哪些绑定随对象变化、哪些条件只限定一项要求。
4. 展开各项命题和命名论元，明确属性所有者、比较对象、数量及单位，保留能力、考虑、
   尝试、目的和结果等嵌套内容。按 IR 契约和 Schema 填写各节点的 kind、name 和参数。

节点选择、命名及绑定的含义使用下列契约。
[节点语义](../contracts/ir_semantics.md#2-八种节点)
[绑定与量化](../contracts/ir_semantics.md#3-绑定对象身份与量化)

为每个 norm 填写对应 anchor_id，沿每个对象检查条件与正文是否引用对应绑定，再逐项
检查组合关系和时间限定是否进入相应结构。按 IR 契约区分动作发生的要求与执行时机，
并确定各项规范的作用位置。
[操作符](../contracts/ir_semantics.md#4-九种操作符)
[规范作用域](../contracts/ir_semantics.md#5-规范强度与作用域)

### 3. 上下文依赖与未解决语义处理

检查当前材料是否足以确定目标管辖的参与者、对象关系、适用条件、例外、限制域和逻辑关系。
先用现有原文解释依赖。若替换某项尚缺的来源事实会改变树中具体的对象、限定或内容，
通过 `request_context` 询问该事实，在 impact 中指出受影响的位置。按目标契约保留已有抽象层次。
请求按 ContextNeed 填写触发来源、引文、具体问题及语义影响，一次可包含多个相关 Needs。
Runtime 和 Grounder 根据已知路径及执行记录处理请求。
[ContextNeed 与请求](../contracts/stage_protocol.md#2-contextneed-与请求)

收到 ContextDelivery 后，结合已有原文、补充正文和逐项结果重新检查受影响的语义，继续完成当前树。
Grounder 的覆盖判断用于定位材料，语义解释由本阶段依据原文确定。即使返回 `FOUND`，
也应核实正文是否留下实质歧义，或引出了另一个影响目标的具体问题。

已有结果、当前正文和执行记录足以说明问题已经回答时，使用该依据继续解析。
出现新的相关依赖或明确可重试的条件时，按阶段协议继续请求。
相关路径已处理、可用预算结束或技术问题阻断后，结合当前实际正文完成可解析部分，
按证据契约记录提交时仍存在的语义缺口。
[材料包与执行结果](../contracts/stage_protocol.md#4-contextpackage-与执行结束原因)
[Issue 的含义](../contracts/evidence_policy.md#4-issue-的含义)

缺口影响局部对象、条件或关系时，保留其余已能解析的内容。需要保留未解析原文时，
按 IR 契约使用局部 `opaque`，并为其建立相应的证据和 Issue 关联。
`detail` 应说明具体缺失或冲突，以及它影响的解释，便于后续核实。
[opaque 语义](../contracts/ir_semantics.md#2-八种节点)
[opaque 的证据和 Issue 关联](../contracts/evidence_policy.md#5-opaque-与证据issue-的关联)

已有材料和 IR 足以表达的内容，应完成解析并纠正发现的错误。
预算和技术状态由 Runtime 保存，Issue 的类别与描述依据实际缺失信息、原文分歧或表达限制。

### 4. 关联证据并自检

为要求及其局部解释选择支持原文，特别检查额外正文提供的定义、例外和对象关联。
要求树组织完成后，在同一个 SemanticUnit 的 evidence 和 issues 中填写关联记录。
从实际正文摘取连续引文，定位到当前 requirement 的节点或字段，再核对来源、路径和缺口关联。
[Evidence](../contracts/evidence_policy.md#2-evidence-的含义)
[候选内路径](../contracts/evidence_policy.md#3-候选内路径)

提交前按以下顺序检查当前候选。

1. 按目标集合逐项定位 norm，核查覆盖及对应关系，再从原文到要求树检查每个参与者、限定条件和组合关系是否已表达或已定位为缺口。
2. 从要求树到原文，检查每个解释、参数和对象关联是否有对应依据。
3. 按 IR 契约核对绑定、属性归属、量词范围、规范位置、否定及条件和时序关系。
4. 按证据契约核对每条 Evidence 和 Issue，确认它们指向当前候选的实际位置。
5. 对照输出约定自查字段填写、JSON 完整性和引用位置，修正自查发现的问题。

完整候选提交后，由 Validator 执行 Schema 与跨字段验证。

### 5. 提交完整候选 JSON

最终回答为一个符合 `output.schema.json` 的 JSON 对象，顶层为 `semantic_units`。
每个 SemanticUnit 按 Schema 将 `requirement`、`evidence` 和 `issues` 填写为同级字段。
模型填写 norm 的 anchor_id，Runtime 据此关联关键词、来源及运行元数据。
[输出 Schema](../contracts/output.schema.json)
[输出职责](../contracts/target_policy.md#4-候选粒度与输出职责)

上下文工具返回后继续本次提取，完成候选后提交。Runtime 保存完整候选及其来源版本，
交给 Validator 验证，再由 Reviewer 独立复核。已有候选经复核需要修订时进入 Repair。
[提取与补料的交接](../contracts/stage_protocol.md#5-提取与补料的交接)

## 输出示例

以下原文为说明用的合成材料，ID 和引文只属于对应示例。实际提取使用本次提供的来源。
代码块展示完整候选对象，提交时以纯 JSON 返回。
下列单目标示例各对应只有该 occurrence 的小节，anchor_id 为正文 Block ID 后接 `:A1`。

### 示例一　发送时的属性约束

正文块 `EX1:b` 的内容如下，目标关键词为 `MUST`。

> When a query is sent, its ID MUST be zero.

生成时先确定查询对象，再表达发送情形及该对象的 ID 属性约束。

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
              "kind": "call",
              "name": "sent",
              "args": {"message": {"kind": "ref", "name": "query"}}
            },
            "body": {
              "kind": "op",
              "name": "norm", "anchor_id": "EX1:b:A1",
              "args": {
                "body": {
                  "kind": "call",
                  "name": "equal",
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
          "path": "/requirement",
          "source_id": "EX1:b",
          "quote": "When a query is sent, its ID MUST be zero."
        }
      ],
      "issues": []
    }
  ]
}
```

### 示例二　取证结束后仍有材料缺口

正文块 `EX_MISSING:b` 的内容如下，目标关键词为 `MUST`。已经通过 `request_context`
询问受影响事务的识别条件，返回的该项结果为 `NONE` 与 `COMPLETED`。
当前实际正文仍缺少这一信息。

> The client MUST abandon the affected transaction.

生成时保留客户端与放弃行为，在对象位置保留待解释原文，并记录这一位置的缺口。

```json
{
  "semantic_units": [
    {
      "requirement": {
        "kind": "scope",
        "bindings": {"client": "client"},
        "context": [],
        "body": {
          "kind": "op",
          "name": "norm", "anchor_id": "EX_MISSING:b:A1",
          "args": {
            "body": {
              "kind": "call",
              "name": "abandon",
              "args": {
                "agent": {"kind": "ref", "name": "client"},
                "object": {"kind": "opaque", "text": "the affected transaction"}
              }
            }
          }
        }
      },
      "evidence": [
        {
          "path": "/requirement",
          "source_id": "EX_MISSING:b",
          "quote": "The client MUST abandon the affected transaction."
        }
      ],
      "issues": [
        {
          "path": "/requirement/body/args/body/args/object",
          "kind": "context_missing",
          "detail": "当前材料缺少受影响事务的识别条件，无法确定放弃行为作用于哪个事务。"
        }
      ]
    }
  ]
}
```

### 示例三　补充原文后继续完成提取

目标正文 `EX_PORT:target` 为 “The default port MUST be used.”，目标关键词为 `MUST`。
当前材料缺少默认端口数值，先调用 `request_context`，工具参数如下。

```json
{
  "needs": [
    {
      "source_id": "EX_PORT:target",
      "quote": "default port",
      "question": "默认端口的数值是什么？",
      "impact": "确定 use_port 的 port 参数。"
    }
  ]
}
```

Runtime 在原会话返回以下 ContextDelivery。

```json
{
  "new_blocks": [
    {"id": "EX_PORT:definition", "text": "The default port is 853."}
  ],
  "results": [
    {
      "need_id": "R1:N1",
      "need": {
        "source_id": "EX_PORT:target",
        "quote": "default port",
        "question": "默认端口的数值是什么？",
        "impact": "确定 use_port 的 port 参数。"
      },
      "coverage": "FOUND",
      "block_ids": ["EX_PORT:definition"],
      "detail": "定义块明确给出默认端口数值 853。",
      "stop_reason": "COMPLETED"
    }
  ]
}
```

阅读定义后，在当前候选中填写端口参数并关联定义来源，提交完整结果。

```json
{
  "semantic_units": [
    {
      "requirement": {
        "kind": "op",
        "name": "norm", "anchor_id": "EX_PORT:target:A1",
        "args": {
          "body": {
            "kind": "call",
            "name": "use_port",
            "args": {"port": {"kind": "value", "value": 853}}
          }
        }
      },
      "evidence": [
        {
          "path": "/requirement",
          "source_id": "EX_PORT:target",
          "quote": "The default port MUST be used."
        },
        {
          "path": "/requirement/args/body/args/port",
          "source_id": "EX_PORT:definition",
          "quote": "The default port is 853."
        }
      ],
      "issues": []
    }
  ]
}
```

### 示例四 两个 occurrence 的共享对象与失败条件

本例小节有两个直属块及两个目标，关键词均为 MUST。

| Block ID | anchor_id | 原文 |
| --- | --- | --- |
| `EX_SHARED:check` | `EX_SHARED:check:A1` | For a message on a connection, the client MUST check the message. |
| `EX_SHARED:close` | `EX_SHARED:close:A1` | If this check fails, the client MUST close that connection unless the connection is already closed or has been handed over to another handler. |

先识别两个规范共用的客户端、消息和连接，建立外围绑定及消息所属连接的识别关系。
第二项的 when 同时表达检查失败与两条例外均不成立，例外的备选关系通过 any 表达。
条件中的检查对象与第一项相同，例外和关闭动作引用同一连接，各项限定按原文管辖对应 norm。

```json
{
  "semantic_units": [
    {
      "requirement": {
        "kind": "scope",
        "bindings": {"client": "client", "message": "message", "connection": "connection"},
        "context": [
          {
            "kind": "call", "name": "carried_on",
            "args": {
              "message": {"kind": "ref", "name": "message"},
              "connection": {"kind": "ref", "name": "connection"}
            }
          }
        ],
        "body": {
          "kind": "op", "name": "all",
          "args": {
            "items": [
              {
                "kind": "op", "name": "norm", "anchor_id": "EX_SHARED:check:A1",
                "args": {
                  "body": {
                    "kind": "call", "name": "check",
                    "args": {
                      "agent": {"kind": "ref", "name": "client"},
                      "message": {"kind": "ref", "name": "message"}
                    }
                  }
                }
              },
              {
                "kind": "op", "name": "when",
                "args": {
                  "condition": {
                    "kind": "op",
                    "name": "all",
                    "args": {
                      "items": [
                        {
                          "kind": "call",
                          "name": "check_failed",
                          "args": {
                            "agent": {
                              "kind": "ref",
                              "name": "client"
                            },
                            "message": {
                              "kind": "ref",
                              "name": "message"
                            }
                          }
                        },
                        {
                          "kind": "op",
                          "name": "not",
                          "args": {
                            "body": {
                              "kind": "op",
                              "name": "any",
                              "args": {
                                "items": [
                                  {
                                    "kind": "call",
                                    "name": "already_closed",
                                    "args": {
                                      "connection": {
                                        "kind": "ref",
                                        "name": "connection"
                                      }
                                    }
                                  },
                                  {
                                    "kind": "call",
                                    "name": "handed_over_to_another_handler",
                                    "args": {
                                      "connection": {
                                        "kind": "ref",
                                        "name": "connection"
                                      }
                                    }
                                  }
                                ]
                              }
                            }
                          }
                        }
                      ]
                    }
                  },
                  "body": {
                    "kind": "op", "name": "norm", "anchor_id": "EX_SHARED:close:A1",
                    "args": {
                      "body": {
                        "kind": "call", "name": "close",
                        "args": {
                          "agent": {"kind": "ref", "name": "client"},
                          "connection": {"kind": "ref", "name": "connection"}
                        }
                      }
                    }
                  }
                }
              }
            ]
          }
        }
      },
      "evidence": [
        {
          "path": "/requirement", "source_id": "EX_SHARED:check",
          "quote": "For a message on a connection, the client MUST check the message."
        },
        {
          "path": "/requirement/body/args/items/1", "source_id": "EX_SHARED:close",
          "quote": "If this check fails, the client MUST close that connection unless the connection is already closed or has been handed over to another handler."
        }
      ],
      "issues": []
    }
  ]
}
```
