"""Does masking break the model's reasoning? Measured with a real local model.

Same tasks, three ways of protecting the data:
  raw       the real numbers (what you can NOT send to a third party: the upper bound)
  redacted  "[REDACTED CARD]" / "[REDACTED SSN]" (the usual first attempt)
  tokens    this proxy's deterministic, typed UUID tokens, restored afterwards

Tasks that need the model to reason ABOUT the sensitive values without seeing them:
  same_card   were two payments made with the same card?
  count       how many different cards appear in five payments?
  brand       which payment used an American Express card?
  ssn_match   does the SSN on the application match the one on file?
  echo        write a sentence that includes the card; after restoring, is the exact
              original card number there (did the model copy the token faithfully)?

Run:  uv run python scripts/eval_reasoning.py            (needs `ollama serve` + qwen3:4b)
      MODEL=llama3.1:8b uv run python scripts/eval_reasoning.py
"""

from __future__ import annotations

import json
import os
import random
import re
import sys
import tempfile
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from pii_proxy.detect import luhn_ok  # noqa: E402
from pii_proxy.masking import Context, mask_text, restore_text  # noqa: E402
from pii_proxy.vault import Vault  # noqa: E402

MODEL = os.environ.get("MODEL", "qwen3:4b")
OLLAMA = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
OUT = Path(__file__).resolve().parents[1] / "data" / "reasoning_eval.json"
rng = random.Random(7)


def card(prefix: str, length: int) -> str:
    while True:
        body = prefix + "".join(rng.choice("0123456789") for _ in range(length - len(prefix) - 1))
        for check in "0123456789":
            if luhn_ok(body + check):
                return body + check


def fmt(c: str) -> str:
    return f"{c[:4]} {c[4:10]} {c[10:]}" if len(c) == 15 else " ".join(c[i:i + 4] for i in range(0, len(c), 4))


def visa() -> str: return fmt(card("4", 16))
def mc() -> str: return fmt(card("5" + rng.choice("12345"), 16))
def amex() -> str: return fmt(card(rng.choice(["34", "37"]), 15))
def ssn() -> str: return f"{rng.randint(100, 665):03d}-{rng.randint(10, 99):02d}-{rng.randint(1000, 9999):04d}"


def cases() -> list[dict]:
    out = []
    for same in [True, False, True, False, True, False]:
        a = rng.choice([visa, mc])()
        b = a if same else rng.choice([visa, mc])()
        out.append({"task": "same_card", "expect": "yes" if same else "no",
                    "prompt": f"Payment A was made with card {a}. Payment B was made with card {b}. Were both payments made with the same card? Answer only yes or no."})
    for _ in range(4):
        pool = [rng.choice([visa, mc, amex])() for _ in range(3)]
        picks = pool + [rng.choice(pool), rng.choice(pool)]
        rng.shuffle(picks)
        lines = " ".join(f"Payment {i + 1}: card {c}." for i, c in enumerate(picks))
        out.append({"task": "count", "expect": str(len(set(picks))),
                    "prompt": f"{lines} How many different cards were used across these payments? Answer with a number only."})
    for _ in range(4):
        letters = "ABCD"
        target = rng.randrange(4)
        cards = [amex() if i == target else rng.choice([visa, mc])() for i in range(4)]
        lines = " ".join(f"Payment {letters[i]} used card {c}." for i, c in enumerate(cards))
        out.append({"task": "brand", "expect": letters[target].lower(),
                    "prompt": f"{lines} Which payment was made with an American Express card? Answer with the payment letter only."})
    for match in [True, False, True, False]:
        a = ssn()
        b = a if match else ssn()
        out.append({"task": "ssn_match", "expect": "yes" if match else "no",
                    "prompt": f"The loan application lists SSN {a}. The SSN on file for this customer is {b}. Do they match? Answer only yes or no."})
    for _ in range(4):
        c = rng.choice([visa, mc, amex])()
        out.append({"task": "echo", "expect": re.sub(r"\D", "", c), "card": c,
                    "prompt": f"Write one short sentence telling the customer that their card {c} will be charged 42 USD tomorrow. Repeat the card exactly as given."})
    return out


def redact(text: str) -> str:
    from pii_proxy.detect import find_pii
    out, pos = [], 0
    for f in find_pii(text):
        out += [text[pos:f.start], f"[REDACTED {f.kind}]"]
        pos = f.end
    return "".join(out + [text[pos:]])


def ask(prompt: str) -> tuple[str, float]:
    t0 = time.time()
    r = httpx.post(f"{OLLAMA}/api/chat", timeout=600, json={
        "model": MODEL, "stream": False, "think": False, "options": {"temperature": 0, "seed": 1},
        "messages": [{"role": "user", "content": prompt}],
    })
    r.raise_for_status()
    text = r.json()["message"]["content"]
    return text.split("</think>")[-1].strip(), time.time() - t0


def score(case: dict, answer: str, mode: str, ctx: Context | None) -> bool:
    a = answer.strip().lower()
    if case["task"] in ("same_card", "ssn_match"):
        word = re.findall(r"\b(yes|no)\b", a)
        return bool(word) and word[-1] == case["expect"]
    if case["task"] == "count":
        nums = re.findall(r"\b\d+\b", a)
        return bool(nums) and nums[-1] == case["expect"]
    if case["task"] == "brand":
        letters = re.findall(r"\b([abcd])\b", a)
        return bool(letters) and letters[-1] == case["expect"]
    if case["task"] == "echo":
        shown = restore_text(answer, ctx) if (mode == "tokens" and ctx) else answer
        return case["expect"] in re.sub(r"[ -]", "", shown)
    return False


def main() -> None:
    try:
        httpx.get(f"{OLLAMA}/api/version", timeout=3)
    except httpx.HTTPError:
        sys.exit(f"Ollama is not reachable at {OLLAMA}. Start it with: ollama serve  (and: ollama pull {MODEL})")
    tmp = Path(tempfile.mkdtemp())
    vault = Vault(tmp / "vault.db", os.urandom(32))
    results = []
    all_cases = cases()
    total = len(all_cases) * 3
    n = 0
    for case in all_cases:
        for mode in ("raw", "redacted", "tokens"):
            ctx = Context(vault, "eval", f"case-{all_cases.index(case)}", {"SSN": "full", "CARD": "full"}) if mode == "tokens" else None
            prompt = case["prompt"] if mode == "raw" else redact(case["prompt"]) if mode == "redacted" else mask_text(case["prompt"], ctx)
            answer, secs = ask(prompt)
            ok = score(case, answer, mode, ctx)
            n += 1
            print(f"[{n:3}/{total}] {case['task']:9} {mode:8} {'✓' if ok else '✗'} {secs:5.1f}s  {answer[:70]!r}", flush=True)
            results.append({"task": case["task"], "mode": mode, "ok": ok, "answer": answer[:400], "seconds": round(secs, 1)})
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"model": MODEL, "results": results}, indent=2))
    print(f"\nmodel: {MODEL}\n{'task':10} {'raw':>8} {'redacted':>9} {'tokens':>8}")
    for task in ["same_card", "count", "brand", "ssn_match", "echo", "ALL"]:
        row = [r for r in results if task in ("ALL", r["task"])]
        cells = []
        for mode in ("raw", "redacted", "tokens"):
            m = [r for r in row if r["mode"] == mode]
            cells.append(f"{sum(r['ok'] for r in m)}/{len(m)}")
        print(f"{task:10} {cells[0]:>8} {cells[1]:>9} {cells[2]:>8}")


if __name__ == "__main__":
    main()
