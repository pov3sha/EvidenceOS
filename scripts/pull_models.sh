#!/usr/bin/env bash
set -euo pipefail

export OLLAMA_NO_CLOUD=1
MODELS=(
  "${DEFAULT_EMBEDDING_MODEL:-qwen3-embedding:0.6b}"
  "${DEFAULT_RERANKER_MODEL:-hf.co/Mungert/Qwen3-Reranker-0.6B-GGUF:Q8_0}"
  "${DEFAULT_CHAT_MODEL:-qwen3.5:4b}"
  "${DEFAULT_VERIFIER_MODEL:-gemma4:e2b}"
)

for model in "${MODELS[@]}"; do
  if [[ "$model" == *":cloud"* || "$model" == *"-cloud"* ]]; then
    echo "ERROR: Refusing to pull cloud-tagged model: $model" >&2
    exit 1
  fi
  echo "==> Pulling local model: $model"
  ollama pull "$model"
done

echo "==> Installed local models:"
ollama list

