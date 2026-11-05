# 目标：
输入 4 个本地 RFCXML
→ 构建 DocumentGraph
→ 根据 block ID 查询父 section、邻接 block 和引用
→ 根据 reference ID 确定性解析本 RFC或跨 RFC目标

## 引用显示与离线重建

正文与 `Reference.display_text` 共用引用显示逻辑，保留普通 RFC 引用、内部章节、
外部 `section` 定位及显式文字。`sectionFormat` 的 `of`、`comma`、`parens`、`bare`
遵循 [IETF RFCXML vocabulary](https://authors.ietf.org/en/rfcxml-vocabulary#xref)。
原始目标和章节仍由 `raw_target`、`target_section` 保存；显示修复不改变目标解析规则。

`scripts/s1/rebuild_and_audit_graph.py` 从旧图列出的相同本地文件重建，不下载引用、不调用模型，
拒绝覆盖输出目录。源文件必须与旧图保存的 SHA-256 完全一致。

```sh
python3 -B scripts/s1/rebuild_and_audit_graph.py \
  --baseline artifacts/document-graphs/rfc9250-depth1.json \
  --before-fix output/development/20261023-s1-reference-rebuild-001/before-fix/document-graph.json \
  --output-dir output/development/20261023-s1-reference-rebuild-001/rebuilt
```

修复前基线必须在修改解析器前采集：用当时解析器重新解析相同本地来源并解析引用，
保存 `document-graph.json`、`rfc-parser.py` 和 `warnings.json`。同目录的 `manifest.json`
记录旧图哈希 `baseline_sha256`、基线图哈希 `graph_sha256`、解析器哈希 `parser_sha256`、
警告哈希 `warnings_sha256`、按文档 ID 排序的 `sources`（`id/path/sha256`），以及
`support_sha256`（data_models、reference_resolver、graph_export_utils 三个支持文件）。
此次基线已保留，可直接用于复现本次引用修复的对比；其他旧图需另行采集匹配基线。

输出包括新版图、输入及实现哈希、实现快照、旧图到修复前基线的历史差异、
修复前后差异、逐引用校验和 `report.md`。返回码 0 表示引用修复专项通过，
2 表示候选图已保存但专项校验失败；启动阶段的输入或快照错误直接终止。

报告单列既有未支持标签、未归属 Block 的 XML 引用和未解析目标。
专项通过不等于全量解析能力验收；仍需人工确认这些局限对下一轮 S2 的影响。
本入口不会修改 S2 的证据或哈希，也不会运行 S2/S3。

验证命令：`python3 -B -m unittest discover -s tests/preprocessor`。
