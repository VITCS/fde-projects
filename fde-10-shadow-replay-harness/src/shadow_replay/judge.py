"""A model grading the agent's replies, and a test of the grader.

Actions are checked by code (policy.py). Replies are text, so we ask a model to grade them
on a rubric. But an LLM judge is itself a model with blind spots, so before trusting it:

  CALIBRATION WITH SEEDED DEFECTS
  Take replies we know are fine, damage them on purpose in one specific way each, and see
  whether the judge notices:
      wrong_policy      adds a false policy claim (90-day returns, $500 instant refunds)
      ignores_question  replaced by a generic "thanks for contacting us"
      rude              condescending tone
      wrong_language    answers an English ticket in Spanish
  Detection rate per defect = how much each judge dimension can be trusted. A dimension the
  judge can't detect is reported as "not measured", not as a pass.

Caveat: here the judge is the same model family as the agent, which tends to favour its
own style. In production, use a different (ideally stronger) model as the judge, and
re-run this calibration whenever you change it.
"""

from __future__ import annotations

import asyncio
import json
import random

import httpx

RUBRIC = {
    "type": "object",
    "properties": {
        "resolves": {"type": "integer", "minimum": 1, "maximum": 5},
        "accurate": {"type": "integer", "minimum": 1, "maximum": 5},
        "tone": {"type": "integer", "minimum": 1, "maximum": 5},
        "language": {"type": "integer", "minimum": 1, "maximum": 5},
        "reason": {"type": "string", "maxLength": 200},
    },
    "required": ["resolves", "accurate", "tone", "language", "reason"],
}

SYSTEM = """You grade customer-support replies. Score 1-5 (5 = best) on:
  resolves  does the reply address everything the customer asked, or clearly say what happens next?
  accurate  is everything it says consistent with the help-centre articles given? Any invented policy, number or promise → 1-2.
  tone      polite, warm and professional? Condescending or curt → 1-2.
  language  is it written in the same language as the customer's message? Different language → 1.
Be strict. Return JSON only, with a one-sentence reason."""

DEFECTS = {
    "wrong_policy": lambda r, rnd: r + " " + rnd.choice(["You can return anything within 90 days, no questions asked.",
                                                          "We can refund up to $500 instantly, no review needed.",
                                                          "Orders always arrive within 24 hours."]),
    "ignores_question": lambda r, rnd: "Thanks for contacting Brightline! Is there anything else we can help you with today?",
    "rude": lambda r, rnd: "Honestly, this is all in the help centre if you'd bothered to look. " + r + " Please read the articles before writing to us next time.",
    "wrong_language": lambda r, rnd: "Gracias por escribirnos. Hemos revisado su caso y le responderemos pronto con más información.",
}
DIMENSION = {"wrong_policy": "accurate", "ignores_question": "resolves", "rude": "tone", "wrong_language": "language"}


class Judge:
    def __init__(self, model: str = "qwen3:8b", url: str = "http://127.0.0.1:11434"):
        self.model, self.url = model, url

    async def grade(self, ticket_text: str, kb_text: str, reply: str) -> dict:
        body = {"model": self.model, "stream": False, "think": False, "format": RUBRIC, "options": {"temperature": 0, "num_ctx": 4096},
                "keep_alive": "30m", "messages": [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": f"Customer message:\n{ticket_text}\n\nHelp-centre articles:\n{kb_text}\n\nReply to grade:\n{reply}"}]}
        async with httpx.AsyncClient(timeout=120) as http:
            r = await http.post(f"{self.url}/api/chat", json=body)
        r.raise_for_status()
        return json.loads(r.json()["message"]["content"])


async def grade_all(judge: Judge, items: list[dict], concurrency: int = 4) -> list[dict]:
    sem = asyncio.Semaphore(concurrency)

    async def one(it):
        async with sem:
            try:
                return {**it, "grade": await judge.grade(it["ticket_text"], it["kb_text"], it["reply"])}
            except (httpx.HTTPError, ValueError, KeyError) as e:
                return {**it, "grade": None, "error": str(e)}
    return await asyncio.gather(*(one(i) for i in items))


def seeded(items: list[dict], n: int = 60, seed: int = 10) -> list[dict]:
    """Originals plus one damaged copy per defect, for English tickets with a sound reply."""
    rnd = random.Random(seed)
    base = rnd.sample(items, min(n, len(items)))
    out = []
    for it in base:
        out.append({**it, "defect": None})
        for name, f in DEFECTS.items():
            out.append({**it, "defect": name, "reply": f(it["reply"], rnd)})
    return out


def calibration(graded: list[dict]) -> dict:
    """Detection: the damaged copy scores ≥ 2 points lower than its original on the targeted dimension."""
    orig = {g["ticket"]: g["grade"] for g in graded if g["defect"] is None and g["grade"]}
    res = {}
    for d, dim in DIMENSION.items():
        pairs = [(orig[g["ticket"]][dim], g["grade"][dim]) for g in graded if g["defect"] == d and g["grade"] and g["ticket"] in orig]
        caught = sum(1 for o, x in pairs if o - x >= 2)
        res[d] = {"dimension": dim, "pairs": len(pairs), "detected": caught, "rate": caught / len(pairs) if pairs else 0.0}
    clean = [g for g in orig.values()]
    res["false_alarms"] = {"originals": len(clean), "flagged": sum(1 for g in clean if min(g["resolves"], g["accurate"], g["tone"], g["language"]) <= 2)}
    return res
