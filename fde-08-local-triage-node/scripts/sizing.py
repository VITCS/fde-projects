"""Will an AWQ 8B model fit on the customer's GPU, and how many tickets can it work on at once?

Back-of-the-envelope maths every FDE should be able to do on a whiteboard. Numbers come from
Qwen3-8B's published config; change MODEL for another model.

    weights  ≈ params_quantized × 4 bits  +  group scales  +  embeddings/lm_head kept in 16-bit
    KV cache per token = 2 (K and V) × layers × kv_heads × head_dim × bytes per value
    sequences at once  = (GPU memory × utilisation − weights − runtime overhead) / (KV per token × tokens per ticket)

    uv run python scripts/sizing.py
"""

from __future__ import annotations

MODEL = {   # Qwen3-8B config.json
    "name": "Qwen3-8B", "params": 8.19e9, "layers": 36, "kv_heads": 8, "head_dim": 128,
    "hidden": 4096, "vocab": 151_936, "tied_embeddings": False,
}
GPUS = {"NVIDIA L4 (24 GB)": 24, "NVIDIA A10G (24 GB)": 24, "RTX 4090 (24 GB)": 24, "NVIDIA L40S (48 GB)": 48, "A100 (80 GB)": 80, "RTX 4060 Ti (16 GB)": 16}
UTILISATION = 0.90      # vLLM --gpu-memory-utilization
OVERHEAD_GB = 1.5       # CUDA context, activations, CUDA graphs (rough; measure on the real card)
GB = 1e9


def weights_gb(m: dict, bits: int = 4, group: int = 128) -> float:
    embed = m["vocab"] * m["hidden"] * (1 if m["tied_embeddings"] else 2)    # embed_tokens + lm_head
    quantized = m["params"] - embed
    q_bytes = quantized * bits / 8
    scales = quantized / group * (2 + bits / 8)                              # fp16 scale + packed zero per group
    return (q_bytes + scales + embed * 2) / GB


def kv_bytes_per_token(m: dict, bytes_per_value: int = 2) -> int:
    return 2 * m["layers"] * m["kv_heads"] * m["head_dim"] * bytes_per_value


def main(prompt_tokens: int = 640, output_tokens: int = 90) -> None:
    w16 = MODEL["params"] * 2 / GB
    w4 = weights_gb(MODEL)
    kv16, kv8 = kv_bytes_per_token(MODEL), kv_bytes_per_token(MODEL, 1)
    per_ticket = prompt_tokens + output_tokens
    print(f"{MODEL['name']}: weights {w16:.1f} GB in 16-bit → {w4:.1f} GB with AWQ 4-bit (embeddings stay 16-bit)")
    print(f"KV cache: {kv16 / 1024:.0f} KiB per token in fp16, {kv8 / 1024:.0f} KiB in fp8")
    print(f"one ticket ≈ {prompt_tokens} prompt + {output_tokens} output = {per_ticket} tokens → {per_ticket * kv16 / 1e6:.0f} MB of KV cache\n")
    print(f"{'GPU':<22}{'fits 16-bit?':>13}{'fits AWQ?':>11}{'KV room':>10}{'tickets at once (fp16 KV)':>28}{'(fp8 KV)':>10}")
    for gpu, mem in GPUS.items():
        budget = mem * UTILISATION - OVERHEAD_GB
        room = budget - w4
        fits16 = "yes" if budget - w16 > 1 else "no"
        n16 = int(room * GB / (kv16 * per_ticket)) if room > 0 else 0
        n8 = int(room * GB / (kv8 * per_ticket)) if room > 0 else 0
        print(f"{gpu:<22}{fits16:>13}{'yes' if room > 0 else 'no':>11}{room:>8.1f}GB{n16:>28}{n8:>10}")
    print("\nWith prefix caching the ~450-token system prompt is stored ONCE and shared, so real concurrency is higher.")
    print("Throughput is bounded by compute long before KV room on these cards; measure with scripts/bench.py.")


if __name__ == "__main__":
    main()
