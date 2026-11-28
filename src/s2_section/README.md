# S2 section 版本

正式入口为 `scripts/run_s2_section.py`。每次读取一个小节的全部直属正文，
共同处理其中的合格 BCP 14 occurrences。契约、候选与阶段 Schema、四份阶段 Prompt
及 Runtime 均在本目录。[目标契约](contracts/target_policy.md)

## 本轮实现

- 按公共 BCP 14 筛选结果分组，使用 GraphRetriever 取得小节直属正文。
  保存段落、列表及嵌套结构，核对原文关键词偏移。
- 同一 requirement 可含多个 norm，每个 norm 关联一个 anchor_id。
  原有 scope 和 all 支持共享绑定，Validator 检查规范位置和整个候选的目标精确覆盖。
- Extraction 读取本版本 Prompt、四份语义及阶段契约和独立输出 Schema，
  提交候选或原生 request_context 请求。
- 保存目标、响应、工具请求、模型、用量、耗时、输入文件哈希及阶段状态。
  每次模型调用完成后使用公共原子检查点写入结果，输出文件通过排他创建避免覆盖。

section Runtime 使用公共的 DocumentGraph、候选筛选、检索器、LLM 后端、严格 JSON 解析、
证据与 Issue 校验以及原子检查点。目标偏移、ContextRequest 与小节目标覆盖由本版本校验。

请求组装由 `runtime/request_assembly.py` 读取本目录的权威契约。
Extraction 发送完整 Prompt、target 第 2–5 节、完整 IR 契约、evidence 第 1–5 节和
stage 第 2–5 节。后者保留 ContextNeed、覆盖程度、执行结束原因和补充原文后的续接规则。
Grounder 报告交付与 Repair 输入分别位于阶段协议第 8、9 节。
工具参数 Schema 从 `contextRequest` 及其可达定义导出，候选使用完整输出 Schema。

## 阶段路由与预算

正式 CLI 以一个小节为一次运行，Extraction 和 Repair 都提交覆盖全部目标的候选。
它们调用 `request_context` 时，Runtime 校验每个请求的来源与引文，分配 Need 编号，
调用 Grounder 读取当前 DocumentGraph，并以原 `tool_call_id` 将本次结果与新正文送回原会话。
Reviewer 通过报告的 `needs` 请求取证，Runtime 以用户消息把材料送回该次 Review。
各独立 Review 和 Repair 会话从完整小节开始，一次收到已取得的小节外正文与累计检索结果。
运行记录用 ContextPackage 保存累计正文和结果。会话消息用 ContextDelivery 投递新增正文，
其中 `results[].block_ids` 也可引用同一会话此前收到的块。

每个完整候选先经 Validator 检查结构、绑定、目标覆盖和引文，再交给独立 Review。
Runtime 校验报告路径、引文与 decision。四种路由如下。

| Review 判断 | Runtime 动作 |
| --- | --- |
| ACCEPT | 候选 Issues 为空时交付，`completed` |
| NEED_CONTEXT | 本会话首次请求时取证并继续复核，预算结束仍需取证时停止 |
| REVISE | 每个小节最多启动一次语义 Repair，修订后的完整候选重新经过 Validator 和独立 Review |
| UNRESOLVED | 保存本版候选和报告，以 `unresolved` 结束 |

每个生成或 Review 会话可取证一次，同一轮的多个工具调用可包含多项 Need。
每次 Grounding 最多四轮 DocumentGraph 工具读取，随后汇总现有证据。
每个模型会话允许一次协议校验反馈。运行记录分别保存逐项证据覆盖和取证结束原因。
预算用完记为 `stopped`，模型或最终输出校验失败记为 `failed`；
仅 `delivered: true` 的运行在顶层 `candidate` 发布结果。

模型和检索工具调用前后均写入原子检查点。`sessions` 保存实际消息，
`steps` 标记每次模型调用的会话、输入消息数、usage 和耗时，`versions` 关联完整候选与复核报告。
`usage_by_stage` 分开汇总四个模型阶段，`calls_without_full_usage` 统计缺失计量的调用。
进程中断后可查看原有文件，重新运行时使用新的输出路径。
实验脚本可继续调用单轮接口 `run_extraction`。

## 运行

使用已安装项目依赖的 Python 环境。

```sh
.venv/bin/python scripts/run_s2_section.py tests/fixtures/document-graphs/rfc9250-depth1.json \
  --document-id RFC9250 --section-id RFC9250:section-4.2 \
  --output /tmp/s2-section-4.2.json
```

`--section-id` 可重复传入，`--all` 选择目标文档中全部含合格目标的小节。
配置默认读取 `src/llm/llm.toml`，也可通过 `--config` 指定。
`--env-file` 使用公共凭证加载逻辑。运行记录仅保存配置文件哈希。

结果顶层标记 `variant: section`，`runs[].target` 保存实际小节和完整初始材料。
每个已校验 norm 的 anchor_id 可回查目标 anchor，取得规范词、Block ID 和偏移。
Evidence 路径相对于单个 SemanticUnit，ReviewReport 路径相对于完整候选集合。
首轮提取引文来自 target.blocks，后续可以引用本会话收到的补充正文。
指定小节全部交付时 CLI 返回 0；存在未交付结果时返回 1。遇到技术失败时停止批次。

## S3 接入影响

section 结果需要显式的版本入口。S3 应保留共享绑定、外围条件和每个 norm 的独立来源。
按 norm 派生解释单元时，需要维护共同对象身份及各自的量词和条件范围。
S3 的跨小节组合、全局类型和运行效果解释按既有边界继续承担。
本轮产物可用于 S2 对照实验，S3 消费 section 结果的适配仍待实现。
[S2 与 S3 的边界](contracts/target_policy.md#5-s2-与-s3-的边界)

## 验证

```sh
.venv/bin/python -B scripts/run_s2_section.py --help
```

归档时离线回放了 RFC 9103 §13 的正式 CLI 实录。九次模型请求的消息、两次检索、两个候选版本及最终交付结果均与实录一致。
