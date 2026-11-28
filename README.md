# LEAF-RFC-Agent

面向加密 DNS 协议规范的自动形式化研究项目，当前主要使用 RFC 9250（DoQ）。
处理流程为：RFC 文档图（S1）→ 结构化要求提取与复核（S2）→ 语义组合与配置转移（S3）→ Maude 编码与验证（S4）。

当前可复现固定 DoQ 案例的有限模型生成与检查；新提取的 S2 要求进入可执行 S3 前，仍需核对要求解释和契约适配。

## 脚本位置

日常运行入口放在 `scripts/` 根目录，阶段工具与分析笔记本放入对应子目录。

| 入口或目录 | 用途 |
| --- | --- |
| `scripts/run_s1.py` | 解析 RFC、扩展一层引用并导出文档图 |
| `scripts/run_s2_section.py` | 最新 S2：按小节提取、取证、独立复核和有界修订；见 [S2 说明](src/s2_section/README.md) |
| `scripts/run_s2.py` | 已有单目标提取入口 |
| `scripts/run_s3.py` | 关系提议、显式契约组合与有限图检查 |
| `scripts/run_s4.py` | 校验保存的 S3 可执行 IR；当前为 S4 输入检查入口 |
| `scripts/run_s3_s4.py` | 串联 S3 有限组合与 S4 Maude 流程 |
| `scripts/s1/` | anchor 检查、文档图重建审计、TXT 章节补充、导出与可视化工具 |
| `scripts/s2/` | `review_requirements.py` 复核、`repair_requirements.py` 修正、`export_unit_files.py` 导出阅读副本 |
| `scripts/s3/` | 关系提议、解释实验、编译探查，以及转移图展示与绘图 |
| `scripts/s4/` | S4 结果分析笔记本 |

每个阶段的 `analyze_results.ipynb` 用于读取已保存结果。S1 的 `rebuild_and_audit_graph.py` 是解析器变更后的维护工具，不是每次运行 S2 前的必经步骤。各命令参数保持不变，旧命令只需替换脚本路径。

## 环境搭建

以下命令在项目根目录执行，使用 Bash 或 Zsh。

### Python

需要 Python 3.11 或以上版本：

```bash
python3 --version
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
```

`requirements.txt` 固定了 RFC TXT 转 XML 工具 `id2xml==1.6.0`。
最新版 section S2 另使用 `jsonschema==4.26.0`，已列入 `requirements.txt`。
已有文档图的读取、S3 和当前 Maude 后端使用 Python 标准库。
如需输出 PNG/PDF，再安装绘图依赖：

```bash
python3 -m pip install matplotlib
```

### Maude

仅 S4 验证需要 Maude。按 [Maude 官方安装说明](https://maude.cs.illinois.edu/get-maude)
下载对应平台的发行包，解压后将可执行文件目录加入 `PATH`，并保留随包提供的
`prelude.maude`、`model-checker.maude` 等库文件；库目录也可通过 `MAUDE_LIB` 指定。

检查安装及模型检查库是否可用：

```bash
maude -no-banner <<'EOF'
load model-checker.maude
quit
EOF
```

命令应正常加载且没有 `Warning` 或 `Error`。可执行文件不在 `PATH` 时，运行 S4 命令时追加
`--maude /absolute/path/to/maude`。

### LLM 配置

运行 S2 提取或 S3 模型提议时需要可用的 API。编辑
[`src/llm/llm.toml`](src/llm/llm.toml)，选择 `provider` 并配置对应 provider：

| 字段 | 配置内容 |
| --- | --- |
| `base_url` | 服务的 API 基础地址 |
| `model` | 服务支持的模型名称 |
| `api_key_env` | 保存 API 密钥的环境变量名 |
| `schema_mode` | 与服务能力匹配的结构化输出模式 |
| `timeout` | 单次请求超时秒数 |

在项目根目录自行创建 `.env`，使用 `api_key_env` 指定的变量名。
例如当前配置使用 `CHATANYWHERE_API_KEY`，文件格式如下，需替换占位值：

```dotenv
CHATANYWHERE_API_KEY=replace_with_your_key
```

运行时通过 `--env-file .env` 加载。也可在进程环境中设置同名变量，并省略该参数。
`.env` 不纳入版本管理。下文的离线示例无需 API 配置。

## 快速复现固定案例

仓库提供以下固定输入，可用于离线检查安装和执行链：

- `tests/fixtures/document-graphs/rfc9250-depth1.json`：文档图。
- `tests/fixtures/s2/rfc9250-reviewed-stability-2.json`：六条已审核要求。
- `tests/fixtures/manifest.json`：输入来源和 SHA-256。

这些文件是回归测试数据。以下步骤复现已有案例的计算流程；重新开展提取实验见下一节。
每次运行选择新的输出目录，以下以 `output/development/readme-001` 为例。

### 1. 检查 S2 输入

```bash
python3 -B scripts/s3/propose_relations.py \
  tests/fixtures/s2/rfc9250-reviewed-stability-2.json \
  --graph "$PWD/tests/fixtures/document-graphs/rfc9250-depth1.json" \
  --prepare-only \
  --output output/development/readme-001/prepared.json
```

预期状态为 `prepared`。显式指定 `--graph` 可避免历史结果中的原机器路径影响复现，
程序仍会核对文档图哈希。

### 2. 生成 S3 配置转移

```bash
python3 -B scripts/run_s3_s4.py \
  tests/fixtures/s2/rfc9250-reviewed-stability-2.json \
  --graph "$PWD/tests/fixtures/document-graphs/rfc9250-depth1.json" \
  --s3-only \
  --output-dir output/development/readme-001/s3
```

使用内置 DoQ 契约，默认落实排队处理与连接失败两条要求。结果目录包含
`composition.json`、`semantics.json`、`coverage.json`、`transitions.json`、`checks.json` 和 `report.json`。
查看 `report.json` 的总体状态，以及 `coverage.json` 中各要求的落实范围。

### 3. 运行 S4 验证

安装 Maude 后运行：

```bash
python3 -B scripts/run_s3_s4.py \
  tests/fixtures/s2/rfc9250-reviewed-stability-2.json \
  --graph "$PWD/tests/fixtures/document-graphs/rfc9250-depth1.json" \
  --output-dir output/development/readme-001/s4
```

该入口重新执行 S3 并调用 Maude，结果目录另外包含 `model.maude`、`source-map.json`、
`verification.json` 和 `feedback.json`。`verification.json` 给出逐项性质结果；
总体状态及覆盖缺口见 `report.json`。检查结论适用于当前有限场景和契约。

### 4. 查看转移图

```bash
python3 -B scripts/s3/render_transitions_html.py \
  output/development/readme-001/s3 \
  --output output/development/readme-001/transitions.html
```

在浏览器中打开生成的 HTML，即可查看配置、转移及要求来源。

## 重新运行 RFC 提取与组合实验

以下 S2 提取和 S3 提议命令调用真实 API。先完成 LLM 配置，并选定本次实验目录：

```bash
LEAF_RUN="$PWD/output/experiments/rfc9250-001"
```

重复实验时更换 `rfc9250-001`；S2/S3 入口拒绝覆盖已有输出。

### 1. 准备 S1 文档图

已有实验文档图时，直接指定其绝对路径。例如本地保留了历史输入：

```bash
LEAF_GRAPH="$PWD/artifacts/document-graphs/rfc9250-depth1.json"
```

`artifacts/` 和 `corpus/` 被 Git 忽略，新检出项目时可能不存在。
如需从 RFC 原文重新构建，可执行以下命令（需要网络及 `curl`）：

```bash
mkdir -p "$LEAF_RUN/s1"
curl --fail --location https://www.rfc-editor.org/rfc/rfc9250.xml \
  --output "$LEAF_RUN/s1/rfc9250.xml"
python3 -B scripts/run_s1.py "$LEAF_RUN/s1/rfc9250.xml" \
  --samples 0 \
  --json "$LEAF_RUN/s1/document-graph.json"
LEAF_GRAPH="$LEAF_RUN/s1/document-graph.json"
```

脚本解析 RFC 9250 并扩展一层引用，缺少的引用文档下载到 `corpus/rfcxml/reference/`。
重新生成的图作为新实验输入使用；复现固定案例时继续使用对应的原始图及哈希。

### 2. 运行 S2 全量提取与复核

```bash
python3 -B scripts/run_s2.py "$LEAF_GRAPH" \
  --document-id RFC9250 --all \
  --config src/llm/llm.toml --env-file .env \
  --repeat 1 --max-rounds 12 --max-repairs 2 --max-requests 1000 \
  --output "$LEAF_RUN/s2/result.json"
```

`--all` 处理全部候选 anchor；小范围试跑可替换为一个或多个 `--anchor-id`。
`--max-rounds` 限制单次 agent 的交互轮数，`--max-repairs` 限制修正轮次，
`--max-requests` 限制整批累计 API 请求数。

结果中 `semantic_units` 保存通过交付条件的要求，`anchor_runs` 保存候选、复核、修正及错误记录。
`completed` 表示本批要求全部被接受；`partial` 表示仍有未通过项；运行故障或中断会保留检查点。

运行时会自动生成 `result.anchors/`，无需再执行 split。每个 anchor 的当前提取结果直接保存为例如 `RFC9250:section-5.4-3.1:A1.json`，包含处理状态和 `exported` 标记；一个 anchor 的多条要求保存在同一文件中。完整历史、公共统计和 S3 输入仍使用 `result.json`。未接受的候选不能仅因已有独立文件就作为已通过要求使用。

从检查点续跑时保持输入、模型、提示词及原运行设置一致，并另存输出：

```bash
python3 -B scripts/run_s2.py "$LEAF_GRAPH" \
  --document-id RFC9250 --all \
  --config src/llm/llm.toml --env-file .env \
  --repeat 1 --max-rounds 12 --max-repairs 2 --max-requests 1000 \
  --resume "$LEAF_RUN/s2/result.json" \
  --output "$LEAF_RUN/s2/result-resumed-1.json"
```

后续续跑读取最新检查点。请求预算累计计算，已结束的要求不会重新抽样；
原预算耗尽时需明确调整上限后再续跑。

续跑另存时会同步建立 `result-resumed-1.anchors/`，不修改旧目录；输出 JSON 和对应的 `.anchors/` 目录都必须不存在。详细文件语义见 [S2 说明](src/requirement-extraction/README.md)。

### 3. 将 S2 结果交给 S3

统一入口为 `scripts/run_s3.py`。先选定本批交付文件；如已续跑，使用最新结果路径。可先离线校验全部已接受要求及上游失败记账：

```bash
LEAF_S2="$LEAF_RUN/s2/result-resumed-1.json"
python3 -B scripts/run_s3.py "$LEAF_S2" \
  --graph "$LEAF_GRAPH" --prepare-only \
  --output-dir "$LEAF_RUN/s3/prepare-001"
```

随后运行统一链路，默认纳入全部导出要求：

```bash
python3 -B scripts/run_s3.py "$LEAF_S2" \
  --graph "$LEAF_GRAPH" \
  --strategy relations_first --max-repairs 1 \
  --config src/llm/llm.toml --env-file .env \
  --output-dir "$LEAF_RUN/s3/run-001"
```

已有匹配本批输入的契约时追加 `--contract-profile /path/to/profile.json`，入口会继续执行约束组合、有限转移生成及检查，并始终停在 S3。
**不提供契约时，命令在生成提议后以 `blocked` 结束并输出 `contract-gaps.json`，不会自动调用旧案例契约。**
补齐契约后，用 `--proposal "$LEAF_RUN/s3/run-001/proposal.json"` 替代模型参数，指定新的输出目录即可离线继续。

总状态看 `report.json`，覆盖看 `execution/coverage.json`，就绪的有限图在 `execution/transitions.json`。
统一入口串联已有机制，尚不自动恢复契约、不自动分批，也不把文本关系直接认证为可执行语义。
单阶段入口及固定 scoped-v3 实验仍保留，详见 [S3 运行说明](evaluation/s3/README.md#统一-s3-入口)。

## 离线测试

```bash
python3 -B -m unittest discover -s tests/preprocessor -p 'test_*.py'
python3 -B -m unittest discover -s tests/s2 -p 'test_*.py'
python3 -B -m unittest discover -s tests/s3 -p 'test_*.py'
python3 -B -m unittest discover -s tests/security -p 'test_*.py'
```

测试使用固定夹具、模拟后端及临时目录，不调用真实 LLM；部分集成测试在缺少 Maude 时跳过。

## 结果保存与常见问题

新运行写入 `output/development/<run-id>/` 或 `output/experiments/<run-id>/`。
`output/` 被 Git 忽略，需另行备份。复现实验应保留输入、实际命令、Python/Maude 版本、模型、
提示词、参数和代码版本；存在未提交改动时，还需保存相应源码快照。LLM 重新调用可能产生不同结果。

原始实验输出保持不变；跨阶段人工筛选、修订、合并或另存整理副本前，助手须列出变更并取得用户确认。

| 现象 | 处理方式 |
| --- | --- |
| `output already exists` | 更换运行目录或输出文件名 |
| 找不到历史 `source_graph` | 用 `--graph` 指定内容哈希一致的文档图绝对路径 |
| 图、Schema 或 rubric 哈希不匹配 | 使用对应版本的输入与代码；新输入按新实验处理 |
| S2 返回非零退出码 | 检查结果中的 `status` 和错误记录；`partial` 也会返回非零 |
| S4 返回 `unavailable` 或 `tool_error` | 检查 Maude 路径、库文件和 `verification.json` 中的原始输出 |
| S3/S4 返回 `blocked`、`incomplete` 或带缺口状态 | 查看 `report.json`、`coverage.json` 和 `checks.json` 定位契约、枚举或覆盖问题 |

## 项目文档

- [源码目录与入口](src/README.md)
- [S2 结构化要求提取](src/requirement-extraction/README.md)
- [S3 核心代码阅读顺序](src/s3/readme.md)
- [S3 运行与可视化](evaluation/s3/README.md)
- [S3 框架设计](src/s3/design.md)
- [S4 形式化与验证](src/formal-synthesis/readme.md)
- [安全分析设计](src/security-verification/analysis-design.md)
