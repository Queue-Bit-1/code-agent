#!/bin/bash
# ══════════════════════════════════════════════════════════════
# Code Agent v9 — Model Setup for 3090 (24GB VRAM)
# ══════════════════════════════════════════════════════════════
#
# Creates Ollama models with proper context windows.
# Ollama defaults to 2048-4096 context — far too small for the agent.
#
# VRAM BUDGET (24GB):
#   32B Q4_K_M ≈ 20GB weights + 2GB KV cache @ 16K ctx = ~22GB
#   14B Q4_K_M ≈ 10GB weights + 1GB KV cache @ 16K ctx = ~11GB
#
# RECOMMENDED CONFIGS (pick one):
#
#   A) Best quality (models swap in/out of VRAM):
#      Coder:   qwen25-coder-16k   (32B, 20GB)
#      Planner: qwq-planner-16k    (32B, 20GB)
#
#   B) Both resident (faster, no swapping):
#      Coder:   qwen25-coder-14b-16k  (14B, 11GB)
#      Planner: qwen3-planner-16k     (14B, 11GB)
#
#   C) Best reasoning, fast coder:
#      Coder:   qwen25-coder-14b-16k  (14B, 11GB)
#      Planner: qwq-planner-16k       (32B, 20GB)
#
# ══════════════════════════════════════════════════════════════

set -e
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

echo "═══ Pulling base models ═══"
echo ""

# ── Pick your config ──────────────────────────────────────────
# Uncomment the config you want, or pull all and choose in config.yaml

# Config A: Best quality
echo "Pulling qwen2.5-coder:32b (coder)..."
ollama pull qwen2.5-coder:32b
echo "Pulling qwq:latest (planner)..."
ollama pull qwq:latest

# Config B: Both resident
echo "Pulling qwen2.5-coder:14b (light coder)..."
ollama pull qwen2.5-coder:14b
echo "Pulling qwen3:14b (light planner)..."
ollama pull qwen3:14b

# Config C alternative planner
# echo "Pulling deepseek-r1:14b..."
# ollama pull deepseek-r1:14b

echo ""
echo "═══ Creating models with 16K context ═══"
echo ""

# Coders
echo "Creating qwen25-coder-16k..."
ollama create qwen25-coder-16k -f "$SCRIPT_DIR/Modelfile.qwen25-coder"

echo "Creating qwen25-coder-14b-16k..."
ollama create qwen25-coder-14b-16k -f "$SCRIPT_DIR/Modelfile.qwen25-coder-14b"

# Planners (reasoning models)
echo "Creating qwq-planner-16k..."
ollama create qwq-planner-16k -f "$SCRIPT_DIR/Modelfile.qwq-planner"

echo "Creating qwen3-planner-16k..."
ollama create qwen3-planner-16k -f "$SCRIPT_DIR/Modelfile.qwen3-planner"

# Uncomment if using DeepSeek-R1:
# echo "Creating r1-planner-16k..."
# ollama create r1-planner-16k -f "$SCRIPT_DIR/Modelfile.r1-planner"

echo ""
echo "═══ Done ═══"
echo ""
echo "Models created:"
ollama list | grep -E "16k|planner"
echo ""
echo "Now edit config.yaml to use these model names."
echo "See config.example.yaml for recommended configurations."
