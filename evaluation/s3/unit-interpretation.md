# S3 逐单位解释对照实验

此实验独立于正式 S3：不生成跨单位关系、执行 IR 或契约，不修改组合内核。
固定使用当前 84 条输入中的 12 条，整体组每轮 1 次请求，逐单位组每轮 12 次，重复 3 轮。
检查表在 `cases/unit-interpretation-rubric.json`，提示词在 `prompts/unit_interpretation.txt`。

```sh
python3 -B scripts/s3/experiment_unit_interpretation.py prepare \
  --s2 output/experiments/rfc9250-20261022-001/s2/result-resumed-1.json \
  --graph artifacts/document-graphs/rfc9250-depth1.json \
  --output-dir output/development/unit-interpretation-prepared-001

python3 -B scripts/s3/experiment_unit_interpretation.py run \
  --s2 output/experiments/rfc9250-20261022-001/s2/result-resumed-1.json \
  --graph artifacts/document-graphs/rfc9250-depth1.json \
  --config src/llm/llm.toml --env-file .env \
  --output-dir output/development/unit-interpretation-live-001
```

每次必须使用新目录。`prepare` 无模型调用；`run` 从原始输入重新准备并在第一请求前落盘冻结材料。
不读取或修改旧输出，不自动修复、重试或恢复；中断留下 `.started.json`，不能把该请求当作未尝试后再次发送。
模型接口失败会单独记录，继续执行剩余计划。后台进程被强制杀死时可用 `report` 命令重新汇总已完成请求。

控制条件：完整加载 84 条后筛选，以保留原节点 ID。每条输入包含完整树、索引、绑定、原文证据及
`used_context_ids` 指向的既有定义。整体输入是 12 份相同材料的并集，不补充联网知识。
单位顺序固定为检查表顺序；三轮整体调用分别在逐单位调用之前、第六条之后、全部之后。
两组使用同一 backend、同一提示词、逐条简洁要求和服务端默认采样参数，不设置整体字数上限。
记录配置哈希及有效模型参数，不复制密钥或请求头。

主要输出：

- `experiment.json`：冻结源哈希、树、证据、检查表、提示词、实现哈希与调用顺序。
- `calls/`：每次请求标记、原始文本（含无效 JSON）、审核结果、停止原因、token 用量与耗时。
- `execution.json`：实际运行墙钟时间。
- `blind-review/`：72 份逐条匿名结果、源材料、冻结检查表和人工评分模板。
- `private-review-key.json`：匿名 ID 的组别/轮次映射，只供评分提交后合并使用。
- `report/report.md`、`report/metrics.json`：当前结果和工程指标，人工评分前不作语义通过结论。

将整个 `blind-review/` 目录交给人工复核者；不要一并提供上层调用记录、映射或报告。
先逐条填写布尔检查点、必要缺口及有依据的错误描述，再对每单位六份解释记录实质性差异。
填写说明在该目录的 `README.txt`。缺失结果全部检查点计未通过；无响应不能计语义错误。
解释分类不同不自动判错，整体组不是标准答案。自动结构检查只验证字段和引文存在性，
不证明引文蕴涵解释，也不能验证自然语言解释中的量词、局部变量或作用域含义。

```sh
python3 -B scripts/s3/experiment_unit_interpretation.py report \
  output/development/unit-interpretation-live-001 \
  --review /path/to/completed-review.json \
  --output-dir output/development/unit-interpretation-human-report-001
```

不传 `--review` 只重新生成待人工复核报告。人工自填身份是审计记录，不是身份认证。
模型自评不能填充人工评分。稳定性按匿名三轮分组检查；整体组和逐单位组的名称保持隐藏，
跨组的实质性差异单独记录，不直接当作同组重复不稳定。

验收要求逐单位组记账、调用覆盖及引用、首轮结构全部 100%，关键语义错误和无依据推断为零，
检查点通过率至少 95% 且不低于整体组，必要缺口全部报告，重复无关键分歧，确认截断为零，
最大单次响应至少缩短 50%。停止原因缺失或异常停止时不判长度达标。
整体组任何缺项、失败或截断均使长度比较不能验收。无响应长度未知，不当作零；无效响应仍计字符数。
调用/引用率按所有调用及引用均通过的单位比例报告；100% 阈值不会容忍单个遗漏。
token 合计只覆盖 API 实际提供统计的请求，另报覆盖请求数；不把缺失 token 当成已知零。
总输入输出字符和总请求耗时不要求下降，不从异常次数推算费用节省。

这些阈值只用于本轮工程决策。全部通过也仅支持扩大实验；不代表整个 S3 已验收。
正式扩大到 84 条前应先完成盲审，补充确认必要的上下文，保留本轮全部失败记录。

验证：`python3 -B -m unittest discover -s tests/s3 -p test_unit_interpretation.py`。
