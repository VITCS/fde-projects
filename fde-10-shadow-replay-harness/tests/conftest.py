import json
from pathlib import Path

import pytest

from shadow_replay.generate import build


class FakeAgent:
    """Scripted agent: returns a fixed decision, or whatever `decide(prompt)` returns."""

    def __init__(self, decide=None, name="fake"):
        self.decide, self.name, self.prompts = decide, name, []

    async def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        d = {"category": "order_status", "action": "reply_only", "order_id": None, "amount": None, "subscription_id": None,
             "address": None, "team": None, "kb_ids": [], "reply": "Thanks, we're on it."}
        d.update(self.decide(prompt) if self.decide else {})
        return json.dumps(d)


@pytest.fixture(scope="session")
def history():
    return build(seed=10)
