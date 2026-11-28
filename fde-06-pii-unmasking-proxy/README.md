# FDE Project 6: Deterministic PII Unmasking Proxy

A drop-in proxy for LLM APIs (OpenAI-compatible and Anthropic) that swaps SSNs and card
numbers for **deterministic, typed UUID tokens** before inference and restores them after
generation (per caller role, even mid-stream), with a **tamper-evident audit log**.

> **What it proves:** you satisfy strict compliance teams without breaking the model's reasoning.

```
 app ──► proxy ── mask ──► model sees:  "SSN [[SSN:a08a386e-…]] paid with [[CARD_VISA:e3d5e8b7-…]]"
          │  detect (validation, Luhn, issuer ranges) · HMAC → UUIDv8 · AES-GCM vault (per-tenant keys)
          │  audit #41 mask {counts, token ids}          fail closed: any error → nothing forwarded
 app ◄── proxy ◄─ restore ── model answers with tokens (streamed: held back until complete)
             support → ***-**-6789 / VISA •••• 1111 · backoffice → full · analytics → tokens
             audit #42 unmask {who, which tokens, which mode}   (HMAC chain, append-only, anchored)
```

## Quick start

```bash
make setup     # Python 3.12 + deps (needs uv)
make test      # 46 tests, ~3 s, no model needed
make demo      # masking, three roles, invented PII, audit log
make bench     # detection quality, speed, streaming, audit
make eval      # reasoning: raw vs [REDACTED] vs tokens with a real model (ollama + qwen3:4b)
make serve     # the proxy on http://127.0.0.1:8086 (upstream: UPSTREAM_OPENAI_URL)
```

## Measured (make bench)

| | Result |
| --- | --- |
| Detection, 5,000 labeled snippets | recall 1.000 (0 missed), precision 0.932 |
| Streaming restore, 5,000 random chunkings | 5,000 / 5,000 identical to non-streamed |
| Proxy overhead, 2 KB request with 10 values | +3 ms (incl. 2 audit writes) |
| Audit | 9,500 appends/s; verify 10,000 entries in 0.15 s |

Part of the **FDE Academy** series.
