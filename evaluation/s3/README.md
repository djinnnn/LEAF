# S3 实验与有限图运行说明

核心代码入口见 [src/s3/readme.md](../../src/s3/readme.md)。本目录保留现有有限图执行器与重放检查（`finite_execution.py`、`graph_checks.py`）、固定案例契约、scoped-v3 实验代码及 `notes/` 开发分析记录。新运行输出仍写入 `output/development/` 或 `output/experiments/`，不写入本目录。这里的固定案例配置不是通用协议定义，也不代表真实实验结果。

**当前框架统一维护在 [design.md](../../src/s3/design.md)**，包括实际执行流程、关键映射、已实现边界、待用户决策项和未实现功能。后续框架变化直接更新该文件，不新增并行设计版本。本文用于查找运行入口和可视化命令；历史实验记录不代表当前通用能力。

从 S2 的完整结构化要求出发，在共享含义和有依据的对象关联下恢复共同约束的行为。
主流程是：保留来源结构 → 解析开放词汇和角色 → 确认跨要求关系 →
组合行为约束与跨步义务 → 检查操作契约与就绪条件 → 向 S4 交付可落实部分。

组合单位是带完整上下文的子表达式引用；SU 是来源和规范作用域的基础。
局部绑定、表达式出现位置、运行时对象和事件实例分别处理。
不先构造各主体状态机，不把一个 SU 或每个 `call` 默认翻译成一条转移。
完整设计与执行约定见 [design.md](../../src/s3/design.md)。

## 统一 S3 入口

`scripts/s3/run_s3_baseline.py` 串联现有输入加载、关系提议、契约组合、有限图执行及检查。默认处理输入文件中**全部已接受导出的要求**，同时记录上游未通过项。不会将 `units/` 中未被接受的候选纳入执行。当前提议请求仍一次提交整个输入，没有自动分批。

以下命令在仓库根目录运行。真实 API 由用户调用，输出目录必须不存在：

```bash
python3 -B scripts/s3/run_s3_baseline.py \
  output/experiments/rfc9250-20261022-001/s2/result-resumed-1.json \
  --config src/llm/llm.toml --env-file .env \
  --strategy relations_first --max-repairs 1 \
  --output-dir output/experiments/rfc9250-20261022-001/s3/run-001
```

未提供 `--contract-profile` 时，命令完成提议后以 `blocked` 停在契约步骤，输出逐要求的 `contract-gaps.json`；它不把提议自动视为契约，也不套用六条样本的旧 profile。缺口清单表示尚未提供执行解释，不意味着规范缺少定义。

已有与该 S2 快照匹配的契约时，在首次命令追加 `--contract-profile /path/to/profile.json`，即可继续组合并生成转移。该文件包括对象域、观察与操作效果、`requirement_semantics`、初态和环境事件。程序先检查契约结构和输入哈希，再调用模型；满足解释、歧义和依赖在后续组合阶段检查。契约的 `unit_ids` 可以选择执行范围，覆盖报告仍包含全部输入要求。

契约补齐后，可复用上次提议继续运行，不重复调用 API，不覆盖原结果：

```bash
python3 -B scripts/s3/run_s3_baseline.py \
  output/experiments/rfc9250-20261022-001/s2/result-resumed-1.json \
  --proposal output/experiments/rfc9250-20261022-001/s3/run-001/proposal.json \
  --contract-profile /path/to/profile.json \
  --output-dir output/experiments/rfc9250-20261022-001/s3/run-002
```

`/path/to/profile.json` 是待提供的契约路径，不是仓库已生成的全量契约。复用提议必须对应同一输入及全部要求；旧的两条要求提议不会被当作全量提议。复用的提议与契约保存到新运行目录，原始文件保持不变。

只想检查接入时，将首次命令的模型参数换为 `--prepare-only`，使用独立目录；这不会调用 API 或生成转移。图文件已搬迁时可以追加 `--graph /absolute/path/to/graph.json`，内容哈希仍必须一致。

| 产物 | 含义 |
|---|---|
| `report.json` | 各步骤状态、阻断位置、实现与输入哈希；总入口状态与执行状态一致 |
| `prepared.json`、`input-accounting.json` | 校验后的全部输入、上游未通过项及来源统计 |
| `proposal.json` | 模型原始响应与提议，或复用提议的快照；不会自动升级为已确认语义 |
| `contract-gaps.json` | 未提供契约时，逐要求列出待解释引用和所需契约类别 |
| `contract-profile.json` | 提供契约时保存的运行快照 |
| `execution/` | 契约存在时的组合、覆盖、语义及检查报告；就绪后才生成 `transitions.json` |

退出码：`0` 表示准备完成，或所选有限契约下组合检查完成；`1` 表示失败、契约阻断或枚举不完整；`2` 表示有检查发现或已知缺口；`130` 表示中断。`composed` 不代表所有输入要求已生成转移，应同时查看 `execution/coverage.json`。未解决关系、歧义仍保留；S4 始终不执行。自动契约恢复、LLM 文本关系的通用落实及符号转移生成仍未实现。

以下旧入口保留作单阶段运行与固定案例实验；统一入口复用它们，不复制组合算法。

## 结构化 S2 实验入口

`scripts/s3/propose_relations.py` 接受 `structured_requirement_reviewed`，
核对图／Schema 哈希、最终接受版本、实际提供的证据，并建立只读作用域索引。
它产生组合**提议**，不生成已就绪转移，不修改 S2，也不把模型提议自动登记为已确认 Registry 定义。

```bash
python3 -B scripts/s3/propose_relations.py \
  artifacts/s2/structured/rfc9250-reviewed-stability-2.json \
  --prepare-only --output /tmp/s3-prepared.json
```

实际调用时去掉 `--prepare-only`，提供 `--config src/llm/llm.toml`；
凭证可从进程环境读取，或显式指定 `--env-file .env`。
用重复的 `--unit-id` 限定组合范围。输出文件必须不存在。
`--strategy direct` 与 `--strategy relations_first` 用于相同输入和输出契约下的对照：
前者一次组合请求，后者先提出关系候选再重新核对组合。两者均保留原树。
目前默认 `relations_first`；它属于提议路径，当前定位见 [框架文档第 2 节](../../src/s3/design.md#2-当前到底有哪几条执行路径)。
每阶段默认最多一次结构／引用错误修复，可用 `--max-repairs 0` 禁用；
达到预算仍失败时保留失败结果，不继续生成草稿。API 失败不自动重试。
记录输入、提示词、响应、校验反馈和哈希；`proposed` 只表示通过提议结构检查。

已有运行可离线重新检查，不调用 API，不改写实验文件：

```bash
python3 -B scripts/s3/inspect_proposals.py \
  /tmp/s3-structured-comparison/*-repair1.json \
  --output /tmp/s3-comparison-inspection.json
```

该报告统计有效引用、结构状态、关联数量与调用耗时；关联数量不是语义质量得分。

## 新版组合 → 可执行转移 → S4

从实际 S2 要求出发的实例关联、约束组合、配置转移及冲突／歧义处理，
见 [组合到转移：机制与可复跑实验](../../archive/20261022-s3-organization/history/composition-to-transitions.md)。
使用 `--s3-only` 可生成和诊断 S3 配置转移，不调用 S4。
其中 `composed_with_findings` 表示发现了当前有限模型中的不可履行义务，
不表示 RFC 已被证明矛盾；合成冲突对照与真实输入实验分别记录。

`scripts/run_s3_s4.py` 提供另一条已接通的执行链：
校验原始 S2／已有组合提议 → 明确要求的满足语义与接口契约 → 具化带类型的实例绑定 →
组合配置约束、单步约束和跨步义务 → 从候选行为生成有限配置转移 → Maude LTL 检查 →
回传有来源的反例任务。已有提议作为线索，源树与可执行契约是落实依据。

```bash
python3 -B scripts/run_s3_s4.py \
  artifacts/s2/structured/rfc9250-reviewed-stability-2.json \
  --output-dir /tmp/s3-s4-queue
```

可用 `--composition PATH` 接续已保存的新版 S3 提议；程序核对其原始输入。
默认使用仓库内明确编写的 `rfc9250_contract_profile.py`，选择 0-RTT 处理与连接失败
两个 SU。加 `--include-message-id` 可纳入第三个 SU：查询准备时将 Message ID 设为 0。
`coverage.json` 逐项区分已落实、待补齐和明确排除的要求，不把范围外算作通过。契约中的对象域、
观察方式、操作效果、场景与调度假设均写入结果。它们不是 LLM 自动恢复的已证实语义。
也可用 `--contract-profile PATH` 提供同结构 JSON 契约配置。

每个选中规范位置现在都需要显式的 `requirement_semantics` 决议：`configuration`、
`step` 或 `trace`。缺失解释记为 unresolved，竞争解释及其依据保留为 ambiguous，
不默认把所有 when 解释为“触发一个最终完成的任务”。解释与契约的职责见 [框架文档](../../src/s3/design.md)。
`--model-role normative` 用统一约束筛选合法候选步骤；`--model-role monitor` 保留违规步骤，
记录并检查反例。两种模式使用相同的性质定义，monitor 仍局限于显式候选行为契约。

`--scenario early_failure` 放宽失败发生时机，`--scenario idle` 允许无限空闲。
这两项返回反例是有效检查结果，不应删除义务来使其通过。
默认 S3→S4 流程退出码为 0（有限模型检查通过）、2（反例或 Maude 验证未通过）、
1（输入／契约阻断或状态枚举未完成）。已有输出目录不会被覆盖。
`--s3-only` 时 0 表示枚举完成且未发现语义反例／已知缺口，2 表示发现见证或缺口；
不表示已完成 LTL 检查或所有语义性质已通过。

输出包括：

- `composition.json`：类型检查后的替换、条件关联、依赖检索与契约决议、操作及义务。
- `semantics.json`：统一满足约束、选定解释，以及完整保留的未决解释／歧义候选。
- `coverage.json`：输入包全部 SU 的范围理由、落实状态，以及未选中运行时要求的单项编译探测缺口。
- `transitions.json`：有限配置、观察出现标识、义务状态和逐步转移。
- `checks.json`：源结构、图重放、语义满足、要求组件和缺口；语义检查另列反例与未触发实例。
- `model.maude`、`source-map.json`：确定性生成的模型及规则到来源的映射。
- `verification.json`、`feedback.json`：真实 Maude 结果与返回 S3 的语义检查任务。
- `report.json`：范围、假设、版本哈希和总体状态。

当前后端支持显式有限域中的正向 MUST、外层作用域／when／受限 forall、
规范体 all／any／only_after，以及契约支持的谓词和操作。其他语义阻止生成，
不作无条件转移或空效果处理。`transition_ready` 在此表示该有限契约下可执行，
并不表示整个 RFC 已完成组合，也不表示 S4 性质已通过。
未枚举完的状态图不得进入 S4 的“验证通过”路径。S4 的准确边界见 [S4 文档](../../src/formal-synthesis/readme.md)。
关系的操作约定、`required_connections` 检查清单和不连通判定，见
[组合到转移第 7 节](../../archive/20261022-s3-organization/history/composition-to-transitions.md#7-2026-10-21四项组合规则与检查的落实)。
结构一致性、当前有限模型中的独立性，以及规范语义正确性是不同的结论。
六条要求的覆盖清单及历史实验见第 8 节；当前统一语义机制与歧义保留见第 9 节。

当前 LLM 语义解释入口仅保留 `scoped-v3`，默认使用该协议。pilot 和 scoped-v2 的实现、提示词及评分配置已归档，历史实验记录不改写。

```bash
python3 -B scripts/s3/experiment_scoped_interpretation.py \
  artifacts/s2/structured/rfc9250-reviewed-stability-2.json \
  --graph artifacts/document-graphs/rfc9250-depth1.json \
  --config src/llm/llm.toml --env-file .env \
  --protocol scoped-v3 --arm with_evidence --repeat 2 \
  --output-dir artifacts/experiments/<run-id>/s3/recovery
```

真实 API 实验由用户执行。输出目录必须不存在；`--prepare-only` 不调用 API。
当前 rubric 和底层契约固定于上述六条已审核要求，不能仅替换路径接入任意全量 S2。
`experiment.json` 保存输入、提示词、原始回答和审计结果；调用完成、结构通过均不表示语义正确。

当前可检查解释入口使用 `--protocol scoped-v3 --arm with_evidence`，执行流程与限制见 [框架文档第 2 节](../../src/s3/design.md#2-当前到底有哪几条执行路径)。
程序从原树保留条件、分支、量词及 only_after；LLM 只提出满足时机与边界的候选。
`scripts/s3/probe_scoped_compilation.py` 可离线检查并接入现有有限契约，生成
`experimental-profile.json`，供 `run_s3_s4.py --contract-profile` 做条件性实验。
错误或歧义保留在结果中，没有通过的要求不会因使用旧人工解释而被补齐。
该入口没有自动恢复操作效果，也不把模型候选升级为已验证的规范解释。

## 配置转移图可视化

`scripts/s3/render_transitions_html.py` 将已有 S3 输出转换成可离线打开的单文件 HTML，
不调用 LLM、S4 或网络服务，不修改输入 JSON。脚本使用同目录的
`s3_transitions_viewer.html` 模板；生成的 HTML 不依赖模板或其他外部文件。

```bash
python3 -B scripts/s3/render_transitions_html.py \
  artifacts/s3/scoped-semantic-recovery-20261021-v3-normative \
  --output artifacts/s3/visualizations/scoped-v3-normative.html
```

输入也可以直接指定 `transitions.json`。默认读取旁边的 `composition.json` 并校验
其与转移图的哈希对应；可用 `--composition PATH` 显式指定。没有组合文件时仍能
展示配置和转移，但部分契约及来源详情不可用。输出必须为不存在的 HTML 文件。

在浏览器中打开输出文件，可查看选中配置的前驱／后继邻域、全图或初始配置到选中配置
的一条最短路径；支持操作／对象／要求关键词筛选、只看本步违例、缩放平移和导出当前 SVG。
点击配置查看事实和义务记录，点击边查看事实差异、义务变化、约束和来源证据。
筛选只改变展示，不删除原图数据；路径按原有有向边寻找，不补边。
未解决解释、缺失连接及范围外要求单列，不作为已生成的配置转移。

本轮已生成 `artifacts/s3/visualizations/scoped-v3-normative.html` 和
`artifacts/s3/visualizations/scoped-v3-monitor.html`。全图较密，默认使用两步邻域。

### 论文用 PNG / PDF

`scripts/s3/plot_transitions.py` 从同一份已有结果生成静态图，默认 300 DPI，
支持 PNG 和矢量 PDF。需要 matplotlib；当前环境的 `/usr/bin/python3` 已有此依赖，
默认 `python3` 则未安装。脚本只画图，不运行 S2、S3 或 S4。

```bash
# 发送边界：从已准备的查询，到字段置零，再到发送。
/usr/bin/python3 -B scripts/s3/plot_transitions.py \
  artifacts/s3/scoped-semantic-recovery-20261021-v3-normative \
  --nodes 4,14,32 \
  --facts message_id,preparing_query,sent_query --entities q0 \
  --title 'Message ID constraint at the sending boundary' \
  --output artifacts/s3/figures/message-id.png --also-pdf

# 排队后处理与连接失败两个分支。
/usr/bin/python3 -B scripts/s3/plot_transitions.py \
  artifacts/s3/scoped-semantic-recovery-20261021-v3-normative \
  --nodes 8,17,42,28,53 \
  --facts active,queued,handshake,failed,processed,abandoned --entities t0,c0 \
  --title 'Queue processing and connection failure' \
  --output artifacts/s3/figures/queue-failure.png --also-pdf
```

上述示例已经生成；复跑时请更换输出文件名。节点编号只对应这份输入图，不能直接复用于新实验。
可以先用 HTML 确认配置编号，再用 `--nodes` 选择其诱导子图，或用 `--path-to N` 画从初始
配置到 C_N 的一条真实最短路径。默认画初始配置的一步前驱/后继邻域，
可用 `--center N --radius 2` 调整。`--direction TB` 改为自上而下，`--dpi 600` 提高清晰度。
为保持可读性，单图最多选取 30 个配置；大图继续使用交互 HTML。

`--facts` 按谓词名、`--entities` 按事实参数的子串筛选节点内展示的事实，
不改变配置身份、不合并状态、不补边。`pending(all)` 和 V 始终统计完整配置，
因此图中未显示的其他对象也可能贡献待履行义务。K 标签表示这条边实际检查的状态/步骤约束，
其原始适用条件和分支范围仍保存在元数据中；不表示该约束无条件适用于所有路径。

每张图旁的 `.figure.json` 保存原图哈希、选中节点/边、显示事实及完整约束来源。
图中的动作名称是紧凑标签，完整实例参数和行为依据可以在该文件中追溯。
图是已有有限模型的局部展示，不是整个协议的状态机。未决项仍应查阅 S3 的缺口报告。

旧 `semantic_core` 组合入口已移到 `archive/20261021-source-cleanup/superseded/`。当前代码不再导入旧流程。

```bash
python3 -B -m unittest discover -s tests/s3 -p 'test_*.py'
```


> 在共享定义下解释、绑定和组合当前要求；遇到定义不足时提出缺口，而不是临时选择另一套表示。

共享定义可以逐步扩展，但未经确认的新定义不能直接当作已解析接口使用。


- 建模约定：规定什么应表示为对象、状态、数据或事件，以及身份、作用域等规则。
- Registry：保存按照这些约定建立的具体定义，并约束 LLM 的选择。


旧版输入的历史观察（不是新版 S2 的复核结论）：
回查几个原始 block 后，还发现了上游证据问题：DoQ 的一个 anchor 本应要求发送 STREAM FIN，却被抽成了重复的“发送查询”；DoT 也有首次 TLS 握手要求被抽成端口连接要求的情况。

这意味着不能把当前 S2 中的重复或缺失都当成协议特点，更不能在 S3 中靠补字段掩盖它们。我会在结论里分开说明：协议确实需要的表达能力、当前 S2 的信息缺口，以及 Registry 应承担的职责。
