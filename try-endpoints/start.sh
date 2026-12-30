#!/usr/bin/env bash
# Start one server with a small model and wait until it answers. Runs on a throwaway runner only.
set -euo pipefail
wait_for() { for _ in $(seq 1 300); do curl -fsS -m 5 "$1" >/dev/null 2>&1 && return; sleep 3; done; echo "no answer from $1"; exit 1; }
ollama_up() {
  curl -fsSL https://ollama.com/install.sh | sh
  sudo systemctl stop ollama || true
  OLLAMA_CONTEXT_LENGTH=16384 nohup ollama serve >server.log 2>&1 &
  wait_for http://127.0.0.1:11434/api/version
  ollama pull qwen3:0.6b >/dev/null 2>&1
  echo "version: $(ollama --version | tail -1)"
}
case "$1" in
ollama)
  ollama_up
  echo "http://127.0.0.1:11434/v1 qwen3:0.6b" >endpoint
  ;;
litellm)
  ollama_up
  python3 -m venv venv && venv/bin/pip -q install 'litellm[proxy]'
  printf 'model_list:\n  - model_name: small\n    litellm_params:\n      model: ollama_chat/qwen3:0.6b\n      api_base: http://127.0.0.1:11434\n' >litellm.yaml
  LITELLM_MASTER_KEY=sk-try nohup venv/bin/litellm --config litellm.yaml --port 4000 >>server.log 2>&1 &
  wait_for http://127.0.0.1:4000/health/liveliness
  echo "version: litellm $(venv/bin/pip show litellm | sed -n 's/^Version: //p')"
  echo "http://127.0.0.1:4000/v1 small sk-try" >endpoint
  ;;
llama.cpp)
  docker run -d --name server -p 8080:8080 ghcr.io/ggml-org/llama.cpp:server -hf ggml-org/Qwen3-0.6B-GGUF --jinja -c 16384 --host 0.0.0.0 --port 8080
  wait_for http://127.0.0.1:8080/health
  echo "version: $(docker exec server /app/llama-server --version 2>&1 | head -2 | tr '\n' ' ')"
  echo "http://127.0.0.1:8080/v1 small" >endpoint
  ;;
vllm)
  for _ in 1 2 3 4 5 6; do docker pull -q public.ecr.aws/q9t5s3a7/vllm-cpu-release-repo:latest && break; sleep 60; done
  docker run -d --name server -p 8000:8000 --shm-size=4g public.ecr.aws/q9t5s3a7/vllm-cpu-release-repo:latest --model Qwen/Qwen3-0.6B \
    --enable-auto-tool-choice --tool-call-parser hermes --reasoning-parser qwen3 --max-model-len 16384
  wait_for http://127.0.0.1:8000/health
  echo "version: vllm $(curl -fsS http://127.0.0.1:8000/version)"
  echo "http://127.0.0.1:8000/v1 Qwen/Qwen3-0.6B" >endpoint
  ;;
esac
