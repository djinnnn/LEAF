# S3 核心代码与设计

S3 的目标是：**将局部要求绑定到共同对象和操作，组合约束，形成有依据的 `Config → Config′` 转移规则。** 当前实现仍以显式有限契约为基础；通用符号转移生成尚未完成。目录整理不改变这一能力边界。

先读 [设计要求](设计要求.md)，再读唯一主文档 [design.md](design.md)。底层抽象见 [underlying-contract-design.md](underlying-contract-design.md)，对象与行为契约的草案在 [contract/](contract/)。后续框架更新继续写入主文档。

统一运行入口是 `scripts/run_s3.py`：接入全部已接受的 S2 要求 → 生成或复用提议 → 使用显式契约组合 → 生成有限配置转移与检查报告。没有契约时输出缺口并停止；不默认加载固定案例、不调用 S4。具体命令见 [运行说明](../../evaluation/s3/README.md#统一-s3-入口)。

## 按执行流程阅读

| 环节 | 核心文件 | 作用 |
|---|---|---|
| 接入要求 | [structured_input.py](structured_input.py) | 保留 S2 来源、作用域及引用，建立只读输入索引 |
| 提出关联 | [structured_composition.py](structured_composition.py)、`prompts/` | 生成并检查 LLM 关系与行为提议；提议不等于已确认契约 |
| 解释与绑定 | [executable_contracts.py](executable_contracts.py)、[satisfaction_semantics.py](satisfaction_semantics.py) | 解析显式契约，区分状态约束、步骤约束及跨步义务 |
| 组合要求 | [executable_composition.py](executable_composition.py)、[constraint_composition.py](constraint_composition.py) | 绑定实例、组合操作与约束，形成当前可执行表示并保留缺口 |
| 检查结果 | [composition_checks.py](composition_checks.py)、[requirement_coverage.py](requirement_coverage.py) | 检查源结构保留、关系与覆盖；报告歧义和未解决依赖 |

## 其他内容的位置

- [evaluation/s3/](../../evaluation/s3/)：有限配置图执行、图重放、固定案例契约、scoped-v3 解释实验及开发分析记录。它们调用核心，不作为核心导入依赖。
- [运行与可视化说明](../../evaluation/s3/README.md)：现有 CLI 命令保持不变，由用户运行真实实验。
- [src/formal-synthesis/](../formal-synthesis/readme.md)：S4 有限图 Maude 编码及反例反馈。
- [历史文档与迁移对应](../../archive/20261022-s3-organization/README.md)：已退出当前设计入口的材料。

有限图是目前已有的执行与检查工具，移出 `src` 不代表其功能被删除，也不代表符号转移后端已实现。

## 模型输入视图

提议阶段通过 [composition_input.py](composition_input.py) 发送精简视图：完整语义树、
来源和证据保持不变，在树节点中嵌入原始 `node_id`、声明处 `binding_ids` 与引用处
`declaration`，省去重复的节点路径、祖先列表和变量环境索引。
关系提议、组合提议及修复请求均使用该视图；本地校验及最终保存的顶层 `input`
仍使用完整 scoped IR。请求记录保存实际视图、序列化方式、字符／UTF-8 字节数和请求哈希。
这是表示压缩，不减少要求、调用标注或覆盖检查，也不引入分批或超时重试。
