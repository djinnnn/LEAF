# 底层依赖空跑：设计阅读入口

日期：2026-10-22。这里展示已完成的开发空跑，帮助讨论底层契约；不是另一套设计规则。具体决定填写 [底层契约设计规则](../../../src/s3/underlying-contract-design.md)。

## 1. 直接看结果

- [30 条起步要求：逐条原文、对象、调用参数、字段与表达式](../../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md)。
- [40 条仅自动审核要求：同样格式的补充清单](../../../artifacts/development/20261022-s3-dependency-dry-run-01/review/automatic-only.md)。
- [原始运行报告](../../../artifacts/development/20261022-s3-dependency-dry-run-01/results/summary.md)和[输入／代码版本记录](../../../artifacts/development/20261022-s3-dependency-dry-run-01/results/manifest.json)。

逐条阅读版展示每一处调用的参数角色和表达式路径，并保留条件、分支和量词。参数角色来自 S2，不是已经确认的底层接口签名。完整 JSON 表达式可展开，也可直接在编辑器中阅读。

**实际执行到哪一步：** 新发布包通过了输入校验和结构扫描；内置旧契约因输入版本不匹配而拒绝套用。下面不是“30 条全部编译之后的缺口”，而是从实际输入中发现的依赖候选。没有绕过版本检查、调用 LLM、枚举状态或运行 Maude。21 条待处理 anchor 未扫描。

## 2. 30 条要求的中文概览

每行“查看原文”都指向完整的逐条记录。中文为人工概括，设计前须核对链接中的作用域和例外；“依赖”也是设计候选，不等于已确认缺失。所有条目均为 `RFC9250:section-…:U1`。

| 序号／原文 | 要求位置 | 强度 | 当前要求表达什么 | 涉及哪些依赖 |
|---|---|---|---|---|
| [01 查看原文][u1] | 4.2-12:A1 | MAY | 限制悬空流数量 | 流状态、未收齐消息／FIN、超时、计数 |
| [02 查看原文][u2] | 4.2-5:A2 | SHOULD | 按查询实际到达次序处理 | 流与查询映射、到达事件、处理事件 |
| [03 查看原文][u3] | 4.2-6:A2 | MUST | 通过 STREAM FIN 指示本流不再发送数据 | 流身份、发送方向、FIN 通知 |
| [04 查看原文][u4] | 4.2.1-3:A2 | MUST | 其他传输转入 DoQ 时将 Message ID 设为 0 | 消息身份、转发边界、可写字段 |
| [05 查看原文][u5] | 4.3.1-1:A2 | SHOULD | 取消请求时使用 DOQ_REQUEST_CANCELLED | 未完成请求、取消、错误码 |
| [06 查看原文][u6] | 4.3.1-1:A3 | MAY | 取消时使用更具体的已注册错误码 | 错误码注册信息与选择 |
| [07 查看原文][u7] | 4.3.1-1:A4 | MUST | 放弃取消请求对应的 DNS 事务 | 请求／流／事务对应、abandon 效果 |
| [08 查看原文][u8] | 4.3.1-3:A3 | MAY | 因取消限额而关闭时使用 DOQ_EXCESSIVE_LOAD | 取消计数／速率、关闭原因、错误码 |
| [09 查看原文][u9] | 4.3.2-1:A1 | SHOULD | 通过 SERVFAIL 响应通知服务器失败 | 失败事件、DNS 响应与通知对象 |
| [10 查看原文][u10] | 4.3.4-2:A1 | MUST | 未知或上下文错误的错误码按未指定错误处理 | 错误上下文、等价映射 |
| [11 查看原文][u11] | 4.3.4-3:A1 | MAY | 用未列出的错误码测试扩展机制 | 错误码域、发送与接收处理 |
| [12 查看原文][u12] | 4.4-3:A1 | SHOULD | 协商空闲超时 | 连接双方、协商结果、计时 |
| [13 查看原文][u13] | 4.4-6:A1 | MAY | 使用 CONNECTION_CLOSE 关闭连接 | 关闭原因、关闭通知与影响范围 |
| [14 查看原文][u14] | 4.4-6:A2 | MUST | 连接失败后放弃其所有进行中事务 | 连接／事务绑定、失败、逐事务放弃 |
| [15 查看原文][u15] | 4.5-2:A1 | MUST_NOT | 禁止用 0-RTT 发送不可重放事务 | 事务类别、数据阶段、发送边界 |
| [16 查看原文][u16] | 4.5-2:A2 | MUST_NOT | 禁止在 0-RTT 发送 QUERY／NOTIFY 之外的 OPCODE | OPCODE 分类与发送事件 |
| [17 查看原文][u17] | 4.5-3:A4 | MUST | 收到不可重放的 0-RTT 事务后按规定分支处理 | 排队／拒绝／关闭、握手完成、延后处理 |
| [18 查看原文][u18] | 5.3-1:A1 | MUST | 实现符合本规范 | 跨要求的规范引用；不是单一传输操作 |
| [19 查看原文][u19] | 5.4-3.2:A1 | MUST | 未使用包级填充时执行 DNS 消息填充 | 包级填充能力、消息长度、EDNS 填充 |
| [20 查看原文][u20] | 5.4-5:A1 | SHOULD | 缺少标准策略时采用指定填充建议 | 外部填充策略与尺寸集合 |
| [21 查看原文][u21] | 5.5.2-5:A1 | SHOULD | 长期连接使用 QUIC 空闲超时机制 | 长连接策略、超时机制 |
| [22 查看原文][u22] | 5.5.3-3:A1 | SHOULD | 恢复票据仅使用一次 | ticket 身份、归属与使用次数 |
| [23 查看原文][u23] | 5.5.3-4:A1 | SHOULD | 地址验证 token 仅用于会话恢复 | token 与恢复会话的对应 |
| [24 查看原文][u24] | 5.5.4-1:A1 | SHOULD | 默认优先隐私，连接条件变化后新建会话 | 配置策略、连接条件变化、新会话 |
| [25 查看原文][u25] | 5.6-1:A1 | RECOMMENDED | 并行准备响应，并按各流就绪情况发送 | 响应／流绑定、就绪状态、跨流调度 |
| [26 查看原文][u26] | 5.7-2.3:A1 | SHOULD | AXFR／IXFR 复用连接并行发送，及时发送就绪数据 | 请求集合、连接复用、响应关联与调度 |
| [27 查看原文][u27] | 8.4-5:A1 | MUST | 注册信息包含规定字段 | 注册元数据；不属于传输行为 |
| [28 查看原文][u28] | 8.4-7:A1 | MUST | 永久注册包含额外字段 | 注册类型及字段校验 |
| [29 查看原文][u29] | 8.4-8.6:A1 | MAY | 提供规范引用时，描述可以采用摘要 | 描述与规范引用 |
| [30 查看原文][u30] | 8.4-9:A1 | MUST | 临时注册包含额外字段 | 注册类型及字段校验 |

注册类条目仍保留在输入统计中，不能因不属于传输能力就算作已实现。第 18 条的整体符合性引用也不能直接生成一个“conform”操作来宣称规范已经满足。

## 3. 可以据此开始讨论的具体问题

下列问题是对结果的人工整理；目前都没有替你选择答案。

| 要设计的能力 | 对应起步要求 | 需要明确什么 |
|---|---|---|
| 对象关联 | 02、07、14、25、26 | Query、Transaction、Stream、Connection 如何对应？哪些对象有独立身份与生命周期？ |
| 握手与数据阶段 | 15–17 | 哪个端点报告握手完成？0-RTT 接收如何标记？握手事件与处理步骤如何交错？ |
| 流交付与结束 | 02、03、25、26 | 发送、到达、完整接收、处理是否分步？FIN 表示哪个方向结束？跨流如何调度？ |
| 取消与失败 | 05–08、13、14 | 取消针对哪个请求／流？取消、关闭、失败、事务放弃之间有哪些有依据的效果？哪些效果不能合并？ |
| 计时与限额 | 01、08、12、21 | 超时从何时开始？计数对象是什么？超时或达到限额产生什么可观察结果？ |
| 会话恢复 | 22–24 | ticket／token 如何归属？是否记录使用次数和连接条件变化？ |
| 其他依赖归属 | 04、09–11、19、20、27–30 | 字段变换、错误码、填充策略和注册信息分别应由哪一层提供？不能全部塞进 QUIC 抽象。 |

补充集还出现 RESET 接收／发出、FIN 指示、建连、监听和空闲超时等符号。它们的证据在 40 条清单内；不能把 automatic_only 当成与 30 条起步集同等确认的输入。

## 4. 旧样本中确实运行出来的阻断

旧六条样本另行使用原绑定契约执行了编译探测，结果是 3 条已落实、2 条阻断、1 条按原配置排除。它们不是上面新发布包的逐条编译结果。

| 旧样本要求 | 编译器实际报告 | 不能据此推断什么 |
|---|---|---|
| 4.1.1-2:A1 建连／端口 | `DNS client` 没有名义类型映射 | 补上类型后就能建连；操作效果、端口和协商例外仍需继续检查 |
| 4.3.1-5:A2 取消／RESET | `client` 没有名义类型映射 | 取消缺口只有一个；RESET／FIN 顺序等尚未被本次编译检查完整遍历 |

详细证据见 [reference-coverage.json](../../../artifacts/development/20261022-s3-dependency-dry-run-01/results/reference-coverage.json)。新包的同名匹配只用于查找复用线索，不能代替类型、签名和语义确认。

[u1]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-1
[u2]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-2
[u3]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-3
[u4]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-4
[u5]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-5
[u6]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-6
[u7]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-7
[u8]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-8
[u9]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-9
[u10]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-10
[u11]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-11
[u12]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-12
[u13]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-13
[u14]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-14
[u15]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-15
[u16]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-16
[u17]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-17
[u18]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-18
[u19]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-19
[u20]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-20
[u21]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-21
[u22]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-22
[u23]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-23
[u24]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-24
[u25]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-25
[u26]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-26
[u27]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-27
[u28]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-28
[u29]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-29
[u30]: ../../artifacts/development/20261022-s3-dependency-dry-run-01/review/s3-ready.md#unit-30
