#!/usr/bin/env python3
"""Create an Ollama model with a custom context window size and quantization."""
import argparse
import subprocess
import sys
import tempfile
import os


QUANTS = {
    "q2_K":   {"bpp": 0.31},
    "q3_K_S": {"bpp": 0.39},
    "q3_K_M": {"bpp": 0.44},
    "q4_0":   {"bpp": 0.56},
    "q4_K_S": {"bpp": 0.58},
    "q4_K_M": {"bpp": 0.60},
    "q5_K_S": {"bpp": 0.68},
    "q5_K_M": {"bpp": 0.71},
    "q6_K":   {"bpp": 0.83},
    "q8_0":   {"bpp": 1.06},
}


def parse_size(s: str) -> int:
    s = s.lower().strip()
    if s.endswith("k"):
        return int(s[:-1]) * 1024
    return int(s)


def estimate_vram(params_b: float, quant: str, ctx: int) -> float:
    bpp = QUANTS.get(quant, {}).get("bpp", 0.60)
    weights_gb = params_b * bpp
    kv_gb = (ctx / 1024) * 0.05 * (params_b / 7)
    return weights_gb + kv_gb


def guess_params(model: str) -> float:
    for token in model.replace("-", " ").replace(":", " ").split():
        token = token.lower().rstrip("b")
        try:
            v = float(token)
            if 0.5 <= v <= 500:
                return v
        except ValueError:
            continue
    return 0


def build_model_tag(model: str, quant: str) -> str:
    base = model.split(":")[0]
    return f"{base}:{quant}"


def main():
    quant_list = ", ".join(QUANTS.keys())
    p = argparse.ArgumentParser(
        description="Create Ollama model with custom context and quantization",
        epilog=f"Available quants: {quant_list}",
    )
    p.add_argument("-m", "--model", required=True, help="Base model (e.g. qwq, qwen2.5-coder:32b)")
    p.add_argument("-s", "--size", required=True, help="Context size (e.g. 16k, 8k, 32768)")
    p.add_argument("-q", "--quant", default=None, help="Quantization (e.g. q4_K_M, q4_0, q8_0)")
    p.add_argument("-n", "--name", help="Output model name (default: auto)")
    p.add_argument("--pull", action="store_true", help="Pull base model first")
    p.add_argument("--dry-run", action="store_true", help="Show what would be done")
    args = p.parse_args()

    ctx = parse_size(args.size)
    size_label = args.size.lower() if args.size.lower().endswith("k") else f"{ctx // 1024}k"

    if args.quant:
        source = build_model_tag(args.model, args.quant)
    else:
        source = args.model

    base = args.model.split(":")[0]
    if args.name:
        name = args.name
    elif args.quant:
        name = f"{base}-{args.quant}-{size_label}"
    else:
        name = f"{base}-{size_label}"

    params = guess_params(args.model)
    if params and args.quant:
        vram = estimate_vram(params, args.quant, ctx)
        print(f"Estimated VRAM: ~{vram:.0f}GB ({params:.0f}B params, {args.quant}, {size_label} ctx)")

    modelfile = f"FROM {source}\nPARAMETER num_ctx {ctx}\n"

    if args.dry_run:
        print(f"\nWould create: {name}")
        print(f"Modelfile:\n{modelfile}")
        return

    if args.pull:
        print(f"Pulling {source}...")
        subprocess.run(["ollama", "pull", source], check=True)

    with tempfile.NamedTemporaryFile(mode="w", suffix=".modelfile", delete=False) as f:
        f.write(modelfile)
        path = f.name

    try:
        print(f"Creating {name} (ctx={ctx}) from {source}")
        subprocess.run(["ollama", "create", name, "-f", path], check=True)
        print(f"Done: {name}")
    finally:
        os.unlink(path)


if __name__ == "__main__":
    main()
