# S2 共享校验与离线 DSL 预览

正式 S2 通过 `scripts/run_s2_section.py` 运行，契约、Prompt 和 Runtime 位于
`src/s2_section/`。[S2 workflow 开发说明](../s2_section/README.md)

仓库中已有的单目标提取入口仍保留；最新版 S2 使用上述 section 入口。

模型保留要求的词法作用域、规范作用位置、条件、量词、任务组合、证据和未解决项。程序检查结构、绑定与引用，并生成来源标识；格式有效和自动复核通过都不等同于语义正确。

语言规则、四个具体例子及后续修改建议见 [S2 结构化要求语言设计](design.md)。文档区分当前实现和待实施方案。

## 模块职责

| 文件 | 职责 |
| --- | --- |
| `structured_requirement.py` | 共享要求树和证据校验，以及历史输出 Schema |
| `checkpoint.py`、`json_output.py` | 原子检查点和严格 JSON 解析 |
| `requirement_dsl.py` | 开发用的离线 DSL 往返预览 |

共享检索代码位于 `src/retrieval/`，后端配置为 `src/llm/llm.toml`。
已有单目标入口的专用测试仍位于 `tests/s2/`。

## 声明式要求 DSL：离线可读性原型

`requirement_dsl.py` 提供 DSL v1 的打印、解析和结构校验，复用现有要求树。
它是开发用的可逆表示试验，尚未替换模型输出协议或 S3 输入接口，不调用真实模型。
语法转换只核对结构保真，不能修复或证明原始提取的语义。

```text
dsl 1;
requirement "RFC9250:section-4.2.1-1:A1:U1" {
  bind q: "query", c: "quic_connection";
  when sent_over(message=q, connection=c) {
    MUST (q.message_id == 0);
  };
}
```

前置定义是语法和固定运算符，不要求预先枚举所有协议概念或谓词：

| 写法 | 含义和约束 |
|---|---|
| `bind x: "concept";` | 声明局部指代；概念名是词汇标签，不是已解析的全局类型；不表示创建、全称或存在 |
| `context { expression; ... }` | 当前绑定下的背景关系，对应原 `scope.context`；不移入动态适用条件 |
| `when condition { expression; }` | 条件作用于括号内的内容；允许规范之外的整体条件及规范之内的分支条件 |
| `MUST expression` 等 | 原 BCP 14 规范词与 norm 作用位置合并展示；每条要求恰好一个规范词，位置仍受原校验器约束 |
| `forall/exists x: "concept" where restriction { expression; }` | 显式量词；没有 restriction 时省略 where，不改变范围或量词位置 |
| `f(role=value, ...)` | 保留原谓词和命名参数，不推断动作效果；`[...]` 只是数据列表 |
| `x.field`、`(left == right)` | 属性访问；equal(left, right) 的语法糖，不是赋值 |
| `all/any/sequence { expression; expression; ... }` | 原组合结构，至少两个成员；不分配或移动规范作用范围 |
| `not (expression)` | 内容否定；`MUST_NOT` 本身不额外添加 not |
| `requires(body=..., condition=...)` | 必要条件，不转换成条件触发义务 |
| `only_after(body=..., event=...)`、`before(first=..., second=...)` | 保留原时间关系，不增加执行义务 |
| `scope { bind ...; expression; }` | 显式嵌套局部作用域；禁止遮蔽外层变量 |
| `opaque("原文")` | 保留未解析片段，完整 unit 校验仍要求对应证据和 issue |

概念和字符串字面量使用 JSON 双引号；通常的名称使用 ASCII 标识符，特殊名称或保留词
使用 `@"原名称"` 转义。块内每个表达式以分号结束；一个普通块只有一个主体表达式，
多个表达式需显式使用 all/any/sequence。空 context 可省略并确定性恢复为 `[]`。
不接受未绑定变量、重复绑定／参数、隐式多个主体、链式相等或未知版本。
词义、参数类型、事件观察方式和状态效果仍由后续语义解释与契约确定。

离线预览明确选择已有导出 unit，首先运行现有 S3 输入校验：

```bash
python3 -B scripts/s2/preview_requirement_dsl.py \
  output/experiments/rfc9250-s1-fixed-001/s2/result-resumed-1.json \
  --unit-id RFC9250:section-4.2.1-1:A1:U1 \
  --unit-id RFC9250:section-4.1.1-3:A1:U1 \
  --unit-id RFC9250:section-4.1.1-2:A1:U1 \
  --unit-id RFC9250:section-5.2-1:A1:U1 \
  --output-dir output/development/<new-run-id>
```

新目录保存 `comparison.txt`、`manifest.json`，以及各样例的 `.before.json`、`.s2dsl`、
`.metadata.json`、`.restored.json`。metadata 保留 ID、来源、证据及 issues；规范词只在 DSL
中保存。完整 unit 往返、引文和 S3 作用域索引全部检查通过后才写入，已有目录拒绝覆盖。
行数／字符数仅比较 ID、规范词和要求正文，不代表完整交付体积或 token 成本。
预览脚本对 S3 派生索引要求严格相等；若转换改变遍历顺序导致索引变化，会拒绝写入。

这些是阅读与开发产物，不是新的 accepted 检查点。手工编辑 DSL 后必须重新核对原文、
证据路径并复核，不能继承旧接受状态或直接用于现有 S3。原实验输出保持不变。
