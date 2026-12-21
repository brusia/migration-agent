#!/usr/bin/env bash
# Two passes on the demo stand (A100 80 GB): prefix caching on and off.
# Writes loadtest/results/*.json, nvidia-smi samples and the vLLM startup log (KV-cache size), then REPORT.md.
set -euo pipefail
cd "$(dirname "$0")/.."
PY=${PY:-.venv/bin/python}
COMPOSE="docker compose -f infra/compose/docker-compose.yml --env-file infra/compose/.env --profile gpu"
BASE_URL=${EAI_LLM_BASE_URL:-http://localhost:8000/v1}
mkdir -p loadtest/results

run_pass() {
  local label=$1 flag=$2
  VLLM_PREFIX_CACHING_FLAG=$flag $COMPOSE up -d --force-recreate vllm
  until curl -fsS "${BASE_URL%/v1}/health" >/dev/null 2>&1; do sleep 10; done
  $COMPOSE logs vllm 2>&1 | grep -E "KV cache|GPU blocks|Available KV|Model loading took|weights took" \
    > "loadtest/results/vllm_${label}.log" || true
  nvidia-smi --query-gpu=timestamp,memory.used,memory.total,utilization.gpu --format=csv,noheader,nounits -l 2 \
    > "loadtest/results/vram_${label}.csv" &
  local smi=$!
  $PY loadtest/agent_profile.py --base-url "$BASE_URL" --label "$label" --out "loadtest/results/${label}.json"
  kill "$smi"
}

run_pass prefix_on --enable-prefix-caching
run_pass prefix_off --no-enable-prefix-caching
VLLM_PREFIX_CACHING_FLAG=--enable-prefix-caching $COMPOSE up -d --force-recreate vllm
$PY loadtest/report.py --out loadtest/REPORT.md
