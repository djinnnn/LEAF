# S3 模型交付 v1

`scripts/run_s3.py` 默认对同一份已接收文档依次调用 C1、C2、C3，每次传入完整单元和当时已有的共享定义。C3 还收到实际规则。程序负责组合和 C4 就绪判断。

```sh
.venv/bin/python scripts/run_s3.py path/to/s2/result.json --provider openai --env-file .env --output s3-model.json
```

`--intake-only` 输出原有接收结果。`--shared-definitions` 接收定义列表，或含 `definitions` 和 `notes` 的对象。重用同一标识需要声明一致。未提供 `--output` 时 JSON 写到标准输出。生成错误返回非零退出码，失败记录中含出错阶段及可取得的响应。已有结果文件受保护。

## 读取模型

成功记录含 `stage`、`status`、`model` 和 `readiness`。读取器按 `model.schema_version = s3-model/v1` 选择解释。Python 入口 `src.s3.runtime.run_s3` 返回 `(model, readiness)`。

| 项 | 解释 |
| --- | --- |
| `sources[unit]` | 保存完整 S2 单元、原文件中的 `unit_pointer` 和原始 `norm_bindings`。`locations[handle]` 是相对于该单元的 JSON Pointer。句柄以本次交付为作用域。 |
| `B.definitions`、`bindings` | 定义给出种类、参数角色、结果类型、键和可选方程。绑定用 `node`、`symbol`、`roles` 把源位置和实参对应到同一符号表。 |
| `B.rules` | 每条规则保留 `P/M/G/L/E`、依据及 `executable`。翻译该范围的基础行为时只纳入可执行规则。`execution_gaps` 记录阻碍该规则执行语义的具体原因。 |
| `C` | 每个条目包含单元号、原树根句柄 `T`、整项判定域 `over`、观察绑定 `beta` 和局部判据 `phi`。完整规范沿原树求值，规范词始终通过原位置的锚点取得。 |
| `assumptions`、`gaps`、`dependencies`、`verification_inputs` | 以模型元素或单元号为键。依赖包含影响就绪判定的间接行为。已说明的事件缺席范围另见 `closed_events`。 |
| `readiness` | `section_status` 沿用实际接收范围。`targets` 逐单元列出两种就绪程度、依赖、缺口和验证所缺输入。 |

### 局部状态和转移

基础状态是局部事实与消息的多重集。事实的 `key` 为数组时，该组参数在一个状态中至多标识一条记录。全参数键可表示集合关系，空键可表示单例。无键事实与消息保留重数。对象可以用含身份和属性的键控事实表示。创建和删除分别生产和消费相应事实，`fresh` 参数要求在其身份域内取新的不同身份。

固定一次 P 绑定，匹配 M 并在前态求值 G。环境参数从场景在该步供应的允许值中取值。需要一次性消费的输入通过 M 和 E 中的实例表达。E 的全部实参同时取自前态。一步从多重集中扣除 `consume` 再加入 `produce`，重数非负且后态的键保持唯一。未消费的匹配项继续存在。L 在同一步产生，事件参数默认取前态，显式 `pre` 或 `post` 可选择时点。多条规则共享这个状态空间，允许步骤取各规则实例的并集。

项采用 JSON 前缀数组，例如 `["has", ["Pending", "$item"]]`。变量以 `$` 开头，零参构造子也写为数组。`get` 读取键控事实的指定角色。缺记录时该读取未定义，需要匹配条件、适用域或相应缺口。基元、数据布局及生成响应的机器可读形状见 [model_format.py](model_format.py)。

### 在原树上解释判据

读取 `sources[q.unit].unit`，用 `locations[q.T]` 定位原树。`over` 选择整项要求的每个适用可达状态、转移步、完整执行、场景上下文或配置。进入该上下文一次，再沿 S2 的 `scope`、量词、`norm` 和逻辑算子递归求值，保留同一绑定和共享条件。`scope` 引入局部指代。量词在进入该位置时按限制域和所声明的观察点固定实例。规范强度与极性使用各自的锚点。[S2 算子语义](../s2_section/contracts/ir_semantics.md)

`phi` 以源节点为位置。原子位置上的 `["obs", id]` 读取同一单元的 `beta`，在指定的状态、前态、事件、后态或配置上按类型求值。`["child", handle]` 在原有绑定下求值直接子表达式。结构节点上的时间或路径修饰通过 `["body"]` 引用完整继承的子式。路径量词从当前上下文出发，保留已绑定的对象。能力判据使用存在路径见证。最终履行在仍可延长的前缀中可以待判定，限时履行使用显式的整数时钟及含两端点的窗口。未解释的位置列为缺口。[C3 满足契约](../../s3/contracts/normative_satisfaction.md)

### 提供验证条件

可选的 `--verification` 接收已有场景和检查计划的引用，例如 `{"u0":{"scenario":"case-1","methods":["ltl"],"inputs":{"input:receive.item":"case-1/items"}}}`。`inputs` 将所需外部输入名称映射到实际供应的引用，环境参数和新身份供应分别通过 `input:规则.参数` 和 `fresh:规则.参数` 定位。方法类别包括 `invariant`、`transition_check`、`ltl`、`reachability`、`branching_time` 和 `policy_check`。建模依赖已就绪、外部条件齐备且方法覆盖判据时，C4 标记验证就绪。这一标记以调用方提供的场景与证据为前提。具体加载、转译、搜索与结果判定由 S4 执行。
