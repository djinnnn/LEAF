# S3 Runtime

`scripts/run_s3.py` 接收正式交付的 S2 section 结果。C1 绑定类型和表达式，C2 提出局部规则，C3 为完整要求树的观察位置给出判据。程序核对引用、参数、类型和作用域，并按 C4 汇总各锚点受哪些缺口影响。[交付格式和契约](model-format.md)

```sh
python scripts/run_s3.py result.json --provider openai --env-file .env --output delivery.json
python scripts/run_s4.py delivery.json --scenario-file scenario.json --output-dir check
```

两个命令之间可以关闭 LLM。S4 从保存的交付及场景生成 `model.maude`、符号对应表、Maude 原始输出及 `verification.json`。有限场景明确给出初始多重集、对象域和必要输入。状态及步骤判据在原要求树中求值，结果附带适用性、缺口和反例状态。路径、能力及其他超出当前转译范围的目标有独立的诊断。联合运行可使用 `scripts/run_s3_s4.py result.json --scenario-file scenario.json --output-dir experiment --provider openai --env-file .env`。

旧版显式有限契约及相应历史运行命令见[实验基线](legacy-readme.md)。
