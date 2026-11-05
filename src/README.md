# 当前实现与运行入口

`src` 只维护当前采用的实现，不并列维护被替代的提取器、组合器或实验协议。
“当前采用”不表示协议语义已全部验证；各阶段的覆盖范围和未解决项仍以阶段说明为准。

| 目录／文件 | 当前职责 | 入口 |
|---|---|---|
| `rfc-preprocessor/` | RFC 文档图、引用解析与加载 | `rfc-parser.py`、`scripts/s1/supplement_text_sections.py` |
| `retrieval/` | 候选 anchor 选择与共享只读检索 | 由 S2 调用 |
| `requirement-extraction/` | 结构化 S2 提取、独立复核、有界修正 | `scripts/run_s2.py` |
| `s3/` | S2 接入、关联提议、契约与约束组合、来源和覆盖检查 | [核心阅读顺序](s3/readme.md) |
| `formal-synthesis/` | 当前有限配置图的 Maude 编码与检查 | `scripts/run_s3_s4.py` |
| `security-verification/` | 当前独立攻击者组件及设计，不是完整安全验证流水线 | 见目录内设计文档 |
| `llm_backend.py`、`llm/` | 共用后端与用户配置 | 由各入口调用 |

S3 的核心阅读顺序是：输入 → 关联提议 → 契约与满足解释 → 约束组合 → 检查。核心只保留在 `src/s3/`；固定案例与有限图执行放在 `evaluation/s3/`，S4 反馈放在 `formal-synthesis/`。

现有 S3 实验与执行入口（[详细命令](../evaluation/s3/README.md)）：

日常统一使用 `scripts/run_s3.py`，串联输入、关系提议、显式契约组合和有限图检查。缺少契约时保留缺口并停止，支持 `--proposal` 离线复用；不调用 S4。下面三个入口保留作固定案例和单阶段实验。

1. `scripts/s3/experiment_scoped_interpretation.py`：仅保留 scoped-v3，生成解释候选。
2. `scripts/s3/probe_scoped_compilation.py`：离线接入现有契约，保留缺口和歧义。
3. `scripts/run_s3_s4.py --s3-only`：生成配置转移及检查报告，不调用 S4。

`scripts/s3/propose_relations.py` 是当前结构化关系提议入口，可作为转移生成的线索；
它本身不生成已确认转移。可视化使用 `render_transitions_html.py` 或 `plot_transitions.py`。
当前 scoped-v3 实验固定于已审核的六条 RFC9250 要求及已有有限契约，尚非任意 S2 的全量自动接入。

## 代码与数据的边界

- `src/`：当前核心实现、提示词及关键设计说明。
- `evaluation/s3/`：有限图执行与重放、固定案例契约、scoped-v3 实验与开发分析记录；不存放新的运行输出。
- `scripts/`：当前命令行入口，不保留已退役入口。
- `tests/`：离线测试；`tests/fixtures/manifest.json` 记录固定输入来源和哈希。
- `archive/20261021-source-cleanup/`：退役代码和本次整理前的文件副本，不加入当前导入路径。
- `output/development/<run-id>/`：今后调试与探索的输出位置。
- `output/experiments/<run-id>/`：今后由用户执行的正式实验的输出位置；运行命令见项目根目录 [README](../README.md)。

输出位置由用户通过 CLI 显式指定，程序目前不会强制识别目录类别。
历史 `artifacts/s2`、`artifacts/s3` 保持原位，不能仅根据目录名称判定是否为正式实验。
正式运行应记录代码版本或文件哈希、输入、参数、原始输出及失败记录；调试、模拟后端和人工案例不计入实验统计。
真实 API 实验由用户执行；助手只在明确授权后代跑。

## 离线验证

```bash
python3 -B -m unittest discover -s tests/s2 -p 'test_*.py'
python3 -B -m unittest discover -s tests/s3 -p 'test_*.py'
python3 -B -m unittest discover -s tests/preprocessor -p 'test_*.py'
python3 -B -m unittest discover -s tests/security -p 'test_*.py'
```

S2 测试使用模拟后端；测试产物进入临时目录，不写正式实验目录。
S3 和 security 中部分集成测试在 Maude 可用时运行本地检查，缺少 Maude 时跳过；它们不是模型质量或真实攻击评测。

整理后 `src/s2-v2` 改为 `src/requirement-extraction`，共享检索从 `src/extract-agent` 独立至 `src/retrieval`。
旧版提取入口、旧 semantic_core 组合和 pilot／scoped-v2 已归档；调用这些旧入口的外部命令需要迁移。
