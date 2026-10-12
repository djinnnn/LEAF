#!/usr/bin/env bash
# Run the remaining focused RFC9250 extraction-agent test cases.

set -u -o pipefail

# 路径默认指向当前项目的图和旧项目的 LLM 配置，同时允许命令行覆盖。
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
GRAPH_JSON="${PROJECT_ROOT}/artifacts/document-graphs/rfc9250-depth1.json"
CONFIG_PATH="${1:-/data/wuyue/Project/formalize/LEAF-DoE/workflow/src/llm/llm.toml}"
PROVIDER_NAME="${2:-relay}"
MAX_ROUNDS="${3:-8}"
PYTHON_COMMAND="${PYTHON_COMMAND:-python3}"

# 三个案例依次覆盖 exception list、variable update 和外部 Section 引用。
ANCHOR_IDS=(
  "RFC9250:section-4.3.1-5:A2"
  "RFC9250:section-4.2.1-3:A2"
  "RFC9250:section-5.3-3:A1"
)

# 本地输入在任何模型调用之前检查，避免路径错误造成部分实验运行。
if [[ ! -f "${GRAPH_JSON}" ]]; then
  printf 'error: graph JSON does not exist: %s\n' "${GRAPH_JSON}" >&2
  exit 1
fi
if [[ ! -f "${CONFIG_PATH}" ]]; then
  printf 'error: LLM config does not exist: %s\n' "${CONFIG_PATH}" >&2
  exit 1
fi
if [[ ! "${MAX_ROUNDS}" =~ ^[1-9][0-9]*$ ]]; then
  printf 'error: max rounds must be a positive integer: %s\n' "${MAX_ROUNDS}" >&2
  exit 1
fi

# 单个案例失败后继续运行，便于一次收集其余独立 Anchor 的结果。
failure_count=0
for anchor_id in "${ANCHOR_IDS[@]}"; do
  printf '\n===== %s =====\n' "${anchor_id}"
  if ! "${PYTHON_COMMAND}" "${SCRIPT_DIR}/run_extraction_agent.py" \
    "${GRAPH_JSON}" \
    "${anchor_id}" \
    --config "${CONFIG_PATH}" \
    --provider "${PROVIDER_NAME}" \
    --max-rounds "${MAX_ROUNDS}"; then
    failure_count=$((failure_count + 1))
  fi
done

# 最终状态反映是否存在失败案例，同时不丢失已经完成的模型输出。
if (( failure_count > 0 )); then
  printf '\nerror: %d extraction test case(s) failed\n' "${failure_count}" >&2
  exit 1
fi

printf '\nAll extraction test cases completed successfully.\n'
