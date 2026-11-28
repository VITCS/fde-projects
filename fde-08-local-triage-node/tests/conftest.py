import json

import httpx
import pytest

from triage_node.config import Settings


class FakeBackend:
    """Scripted model: returns whatever the test wants, or fails the way the test wants."""
    name = "fake:model"

    def __init__(self, reply=None, error: Exception | None = None, raw: str | None = None):
        self.reply, self.error, self.raw, self.calls = reply or {}, error, raw, []

    async def complete(self, text):
        self.calls.append(text)
        if self.error:
            raise self.error
        if self.raw is not None:
            return self.raw, {}
        base = {"category": "general", "urgency": "normal", "sensitivity": "public", "people": [], "addresses": [],
                "health": [], "secrets": [], "ids": [], "birthdates": [], "summary": "a request"}
        return json.dumps({**base, **self.reply}), {"prompt_tokens": 10, "output_tokens": 5}


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, model_url="http://127.0.0.1:11434", cloud_url="http://cloud.mock/v1", gpu_slots=2)


def client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://node")
