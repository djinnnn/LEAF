# S2：结构化局部要求恢复

当前仅保留结构化要求的提取、独立复核和有界修正流程。旧 semantic_core 提取器和五节点 requirement_tree 版本已归档至 `archive/20261021-source-cleanup/superseded/`。

模型保留要求的词法作用域、规范作用位置、条件、量词、任务组合、证据和未解决项。程序检查结构、绑定与引用，并生成来源标识；格式有效和自动复核通过都不等同于语义正确。

## 实现与入口

| 文件 | 职责 |
|---|---|
| `structured_requirement.py` | 当前 Schema、要求树和证据校验 |
| `structured_requirement_agent.py` | 单个 anchor 的提取与只读检索 |
| `structured_requirement_pipeline.py` | 独立复核、有界修正和交付判断 |
| `review_output.py` | 复核报告的路径、引文及状态校验 |
| `extraction_support.py`、`checkpoint.py`、`json_output.py` | 公共校验、来源记录和检查点 |
| `review_statistics.py` | 按候选复核统计，不将通过率解释为正确率 |

共享检索代码位于 `src/retrieval/`；后端配置仍为 `src/llm/llm.toml`。

```bash
python3 -B scripts/run_s2.py \
  artifacts/document-graphs/rfc9250-depth1.json \
  --document-id RFC9250 --all \
  --config src/llm/llm.toml --env-file .env \
  --output output/experiments/<run-id>/s2/result.json
```

以上真实实验命令由用户执行。可将 `--all` 替换为一个或多个 `--anchor-id`；输出文件及其对应的 `.anchors/` 目录必须不存在。
`--max-requests` 限制请求预算，`--max-repairs` 限制修正次数。续跑使用 `--resume` 并另存到新输出，核对输入、提示词、模型和参数，保留历史。

`representation: structured_requirement_reviewed` 的输出保留 `anchor_runs`、证据与原始调用轨迹。只有通过交付条件的要求进入导出的 `semantic_units`；未通过部分仍在运行记录中。`accepted` 是自动流程的状态，不是人工金标准。

运行时自动按 anchor 保存结果，无需再执行 split。例如 `--output s2/result.json` 会生成：

```text
s2/
├── result.json
└── result.anchors/
    └── RFC9250:section-5.4-3.1:A1.json
```

文件名保留完整 anchor ID（包括冒号），不附加 `U1`；同一 anchor 的多条要求放在一个 `semantic_units` 列表中，内部 ID 和内容不变。单文件只保存 `anchor_id`、`repeat`、`status`、`exported` 和当前候选，不重复完整调用历史。它在阶段检查点更新，运行结束后保存最后一轮提取结果。

未通过复核的候选仍可查看，但 `exported` 为 false；最新尝试没有提取结果时保存空列表，不用旧候选替代。未开始的 anchor 没有单独文件，可在总结果的请求清单中查看。多次 repeat 保留最后执行轮次的当前结果，只有所有指定重复均接受才标记 `exported: true`。

`result.json` 继续作为公共运行信息、完整历史、续跑及 S3 输入的权威文件，格式不变。续跑到 `result-resumed-1.json` 会自动生成新的 `result-resumed-1.anchors/`，旧结果不被覆盖。文件分别原子保存；若写入失败，应以总检查点恢复到新输出，不能把不完整的单文件目录当作完整交付。

固定候选复核使用 `scripts/s2/review_requirements.py`；按复核意见修正使用 `scripts/s2/repair_requirements.py`。旧 `scripts/s2/export_unit_files.py` 保留用于历史结果的按 unit 阅读副本，不再是新 S2 运行后的必要步骤。具体参数查看各入口的 `--help`。

## 离线测试与数据边界

```bash
python3 -B -m unittest discover -s tests/s2 -p 'test_*.py'
```

测试使用模拟后端、固定夹具和临时目录；不运行真实模型实验。`tests/fixtures`、开发试跑和用户真实实验分别保存，详见 `src/README.md`。

## 结构化 S2 的复核实验记录

`run_s2.py` 会在每次检查点保存 `review_rounds` 和 `review_statistics`。
一次统计样本是一次 anchor 候选复核，不是 API 请求，也不把多个 unit 拆成独立样本。
修正轮次分别保留，续跑按已有记录重算而非重复累加；原有交付门槛不变。

对固定候选单独复核可使用以下入口，不重新提取，也不改写原始 S2：

```bash
python3 -B scripts/s2/review_requirements.py \
  artifacts/s2/structured/rfc9250-full-1-resumed-5.json \
  --cases src/requirement-extraction/cases/rfc9250-review-regression-v1.json \
  --config src/llm/llm.toml --env-file .env \
  --max-requests 56 \
  --output-dir artifacts/s2/structured/reviews/rfc9250-review-r01
```

每次必须使用新的输出目录，保存 `results.json`（报告、工具轨迹、版本哈希、请求统计）、
`summary.csv`（本轮汇总）和 `reviews.csv`（逐条判断）。每条复核前后保存检查点。
后端错误停止请求；失败和未运行项保留，不计作语义拒绝。不自动重试整批或支持续跑，
重新运行必须使用新目录；`--repeat N` 表示对同一组固定候选独立重复复核。
加 `--recorded` 可离线统计原有最终判断，零 API 调用；此模式不允许人为复制重复实验。

指标均保存分子、分母和 0～1 比例；分母为零记为 null，CSV 中为空：

- `review_pass_rate`：pass / 已完成的有效复核；同时报告完成率及 pass / 全部计划复核。
- `eligible_rate`：pass 且候选非空、无已记录缺口 / 已完成复核，不等同于正确率。
- `reference_exact_agreement`：判断与参考标注完全一致 / 有标注且已完成复核。
- `reference_pass_precision`：参考也为 pass / 有标注且被自动判为 pass。
- `reference_false_accept_rate`：错误放行 / 已完成复核的参考非 pass 样本。
- `reference_false_reject_rate`：未放行 / 已完成复核的参考 pass 样本（包括 unresolved）。

没有参考标注时，一致性相关指标为 null，绝不把自动通过率当作正确率。
当前七条案例来自 assistant 的来源对照审阅，并非独立人工金标准；它们是定向校准样本，
不能估计全量语义正确率。判断一致也不意味着复核理由正确，应另行核查问题定位和证据。
案例按源文件哈希和完整候选哈希绑定；修改候选后必须重新标注，不能沿用同名 SU 的标签。
参考标签及旧复核意见不进入新的模型请求。本次只测量现有复核器，不修改其 prompt。
