# DoH 降级攻击验证设计

前提：DoH 语义恢复已完成。目标：验证网络干扰能否使同一查询从 DoH 转到明文 DNS，并比较允许回退与禁止回退两种策略。以下是设计，不是已运行结果。

## 从现有 Maude 项目借鉴什么

参考本地 `/data/wuyue/Project/formalize/Maude` 的实际代码：

| 现有做法 | 代码依据 | 本实验采用的设计 |
|---|---|---|
| Actor、消息组成全局 Config，重写规则推进交互 | [actor.maude](../../../Maude/src/common/actor.maude)、[dns.maude](../../../Maude/src/nondet-model/dns.maude) | 组合恢复后的 DoH 行为、客户端策略、网络环境与攻击动作 |
| 在规则执行时更新 Monitor，再计算性质 | [properties.maude](../../../Maude/src/nondet-model/properties.maude) | 记录同一查询的 DoH 尝试、失败、回退和实际明文发送 |
| 布尔检测函数映射为 LTL 命题 | [preds.maude](../../../Maude/model-checking/preds.maude) | 定义 `plainSent(q)`、`policyViolation(q)`、`terminal(q)` |
| `search` 找风险状态，`modelCheck` 检查所有路径 | [check_repeated_query.maude](../../../Maude/model-checking/check_repeated_query.maude) | 先搜索降级见证，再检查禁止回退策略的安全性 |
| 相同场景下切换防护配置 | [check_amplification.maude](../../../Maude/model-checking/check_amplification.maude) 中的 MaxFetch 开关 | 保持网络和攻击预算一致，只切换回退策略 |

原项目的随机攻击探索通过生成恶意 zone、执行模型并筛选指标寻找候选，见 [attack_exploration.py](../../../Maude/attack-exploration/src/attack_exploration.py)。本实验的输入更小，首轮直接枚举干扰动作与时机。原 DNS 模型的超时重传、认证等假设不能直接沿用，见其 [模型说明](../../../Maude/src/README.md)。

## 需要补充的模型设计

| 部分 | 最小设计 | 来源与边界 |
|---|---|---|
| DoH 协议模块 | 暴露发送、成功、失败接口；保留查询与请求绑定 | 已恢复的语义；避免另写一套简化规则替代被测模型 |
| 客户端策略 | `dohFirst`：指定可恢复失败后有限重试，耗尽后允许 native；`dohOnly`：耗尽后失败 | 独立策略输入；回退不是 RFC 8484 自动提供的语义 |
| 网络攻击者 | 对某次 DoH 尝试选择正常交付或阻断交付；阻断消耗一次预算 | 主动链路干扰；不能修改策略、伪造认证成功或直接执行回退 |
| 时间与重试 | 每次尝试有期限、尝试编号和重试上限；仅当前尝试的超时触发处理 | 时间推进不得越过已到期的正常投递和处理事件，避免调度饥饿制造假超时 |
| native 路径 | 首轮固定为 Do53，收到回退决定后另一步实际发包 | native 调用和明文发送必须分开；后续用 native 缓存命中作负对照 |
| 监测器 | 按查询和尝试编号记录事件，设置持久标记 | 监测器只观察，不决定客户端是否回退 |

首轮只建一个客户端、一个目标查询、一个可信 DoH 服务和一个 Do53 服务。提供者地址预先已知，DoH 连接初始已认证，查询缓存未命中，无排除域或用户例外，native 服务正常。先验证请求阶段受阻后的回退；握手失败、证书错误和 NXDOMAIN 分别作为后续场景，不统一视为可回退错误。

策略可先做参数化机制实验；要对应具体软件，再映射到已登记的 [Firefox 128.0 案例](../../evaluation/s3/cases/doh-firefox.json)。重试次数和失败类别在核对前不能称为 Firefox 的精确行为。

## 状态与转移

| 对象 | 必须保留的状态 |
|---|---|
| Query | `qid`、名称、有效策略、阶段、尝试编号、剩余重试次数、最终结果 |
| DoH 尝试 | 关联 `qid`、请求标识、是否被阻断、剩余期限、完成或失效状态 |
| 网络环境 | 待交付消息及有限投递期限；DoH 与 native 路径分别表示 |
| Attacker | 剩余干扰预算及被干扰的尝试编号 |
| Monitor | `dohAttempted`、`fallbackChosen`、`nativeInvoked`、`plainSent`、`resolved`、`failed`、`policyViolation`，均按查询关联 |

必须分开的步骤：

```text
发起 DoH 请求 → 攻击者阻断交付 → 当前尝试超时
             → 有重试额度：新建下一次尝试
             → 额度耗尽：按策略选择 native 或失败
             → 调用 native → 实际发送 Do53 → 收到结果
```

`plainSent(q)` 只在实际 Do53 发送规则中置真，并在查询结束后保留。`policyViolation(q)` 在有效策略禁止回退却发生 native 调用或明文发送时置真。旧尝试的迟到响应或超时不得触发新尝试的回退，也不得改变已终结查询的结果。

不使用“攻击成功所以降级”的规则。攻击者只改变交付，客户端自身规则产生超时、重试和回退。网络消息不能跳过交付模块直接被接收，否则阻断可能被绕过。

## 待检验性质

| 标识 | 检查目标 | 检查方式与解释 |
|---|---|---|
| D1 明文降级可达 | `dohFirst` 下存在同一查询先尝试 DoH、后实际发送 Do53 的路径 | `search` 找见证；表示该策略的隐私风险，不自动构成协议违规 |
| D2 禁止回退保持 | `dohOnly` 下所有路径均无 native 调用或明文发送 | LTL：`[] ~ policyViolation(q)`；同时独立检查 `[] ~ plainSent(q)` |
| D3 失败与查询绑定 | 回退具有同一查询、当前有效尝试的可恢复失败依据，且符合重试策略 | LTL：`[] ~ unjustifiedFallback(q)`；由监测器在错误回退发生时锁存该标记 |
| D4 正常路径可用 | 无干扰、无自然故障时，两种策略均能通过 DoH 完成查询 | 检查成功可达及 `<> resolved(q)`，同时无明文发送；排除“从不发查询所以安全” |
| D5 有限终结 | 在有界投递、有限重试及计时器推进假设下，查询最终成功或失败 | LTL：`<> terminal(q)`，其中 `terminal = resolved or failed`；允许保护隐私但解析失败 |

命题接口按原项目的 `Config < State`、`_|=_` 方式定义。以下命令是拟建模块的接口示意，函数和命题尚未实现：

```maude
search [1] initConfig(dohFirst, 1, 0) =>* C:Config
  such that hasDohToPlain(q, C:Config) .

red modelCheck(initConfig(dohOnly, 1, 0), [] ~ plainSent(q)) .
red modelCheck(initConfig(dohOnly, 1, 0), [] ~ policyViolation(q)) .
red modelCheck(initConfig(dohFirst, 0, 0), <> resolved(q)) .
```

`initConfig` 参数依次为策略、干扰预算、额外重试次数；`hasDohToPlain` 检查同一查询的事件先后。`search [1]` 找到一条执行，只证明可达；安全结论要求有限状态空间完整检查。枚举截断和工具超时记为未完成。

## 最小实验矩阵

时间使用离散抽象单位：初版超时期限设为 2，正常一次 DoH 交互在 1 单位内完成；这些是实验参数，不是浏览器实测值。一次预算代表阻断一次 DoH 尝试，不等于丢弃一个网络包。额外重试次数先取 0、1。

| 场景 | 策略 | 干扰与环境 | 预期检查结果 |
|---|---|---|---|
| E0 正常基线 | 两种 | 无干扰、无自然故障 | DoH 成功；无 native 调用和明文发送 |
| E1 单次干扰 | `dohFirst` | 预算 1、重试 0、native=Do53 | D1 应有见证；随后可通过 Do53 成功 |
| E2 防护对照 | `dohOnly` | 与 E1 相同 | 无 native、无明文；DoH 超时后查询失败 |
| E3 重试对照 | `dohFirst` | 预算 1、重试 1 | 下一次尝试正常完成，不发送明文 |
| E4 持续干扰 | `dohFirst` | 预算 2、重试 1 | 两次尝试均被阻断的分支可回退并发送明文 |
| E5 观测负对照 | `dohFirst` | 与 E1 相同，但 native 缓存命中 | 可以调用 native，但 `plainSent` 必须为假 |
| E6 自然故障对照 | `dohFirst` | 无攻击，环境独立产生同类超时 | 也可能回退；说明单凭明文发送不能归因于攻击 |

“预算 B”表示至多 B 次干扰，攻击者也可以不使用预算。表中的攻击成功是存在性预期，不要求所有分支都降级。对 E1/E4 的见证移除阻断动作、保持其余输入和正常交付条件，确认查询恢复为 DoH 成功，才能支持该模型中的攻击因果解释。

为保持状态空间有限，固定查询与消息数量、尝试次数及预算；使用有限倒计时和监测标记，不在循环中无限追加完整日志或递增全局时钟。完整反例由搜索路径重建。

## 实现落点与真实证据

| 拟建内容 | 职责 |
|---|---|
| DoH 接口适配 | 将已恢复语义接入发送、交付、成功、失败事件；逐项保留来源映射 |
| 策略与环境模块 | 实现两种策略、native、有限超时重试及干扰预算 |
| 性质模块 | 实现监测标记、布尔检测函数和 LTL 命题 |
| 场景与检查入口 | 构造 E0–E6，执行 search/LTL，输出策略、预算、反例路径及结论 |

首轮采用与参考项目相同的非确定性模块和 search/LTL 方式。现有 [finite_maude.py](../formal-synthesis/finite_maude.py) 只生成通用 `safe` 和义务检查；若沿用它，需要扩展上述观测与性质接口，不能直接宣称现有入口已经支持 DoH 降级。概率或性能分析放在时间和分布有依据后再做。

真实攻击依据采用 [FOCI 2020 的 DoH 降级研究](https://www.usenix.org/conference/foci20/presentation/huang)。论文支持“干扰与机会式回退导致隐私退化”的真实场景；模型需对应到论文的具体策略和攻击条件。后续复现按 `qid/域名、尝试、失败、native、Do53 发包、结果` 对齐事件。仅完成模型检查时，结论是机制可达；完成真实轨迹对应后，才报告真实攻击机制验证。
