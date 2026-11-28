"""The tamper-evident audit log, and the proxy end to end against a recording mock LLM."""

from __future__ import annotations

import json
import os
import sqlite3

import httpx
import pytest

from pii_proxy.audit import AuditLog
from pii_proxy.config import Settings
from pii_proxy.detect import find_pii
from pii_proxy.mock_llm import create_mock
from pii_proxy.proxy import create_app
from pii_proxy.samples import corpus

KEY = b"k" * 32


# ── audit ──

@pytest.fixture
def log(tmp_path):
    a = AuditLog(tmp_path / "audit.db", KEY, tmp_path / "anchors.log")
    for i in range(5):
        a.append("acme", "agent-17", "unmask", f"r{i}", {"revealed": [{"token": f"t{i}", "kind": "SSN", "mode": "last4"}]})
    return a


def test_chain_verifies(log):
    r = log.verify()
    assert r.ok and r.entries == 5


def test_update_and_delete_are_rejected(log, tmp_path):
    db = sqlite3.connect(tmp_path / "audit.db")
    for sql in ["UPDATE audit SET actor = 'nobody' WHERE seq = 2", "DELETE FROM audit WHERE seq = 2"]:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute(sql)


def test_editing_the_file_directly_is_detected(log, tmp_path):
    db = sqlite3.connect(tmp_path / "audit.db")
    db.execute("DROP TRIGGER audit_no_update")     # an attacker with file access removes the guard...
    db.execute("""UPDATE audit SET detail = '{"revealed":[]}' WHERE seq = 3""")
    db.commit()
    r = log.verify()
    assert not r.ok and r.first_bad_seq == 3 and "modified" in r.reason


def test_deleting_an_entry_is_detected(log, tmp_path):
    db = sqlite3.connect(tmp_path / "audit.db")
    db.execute("DROP TRIGGER audit_no_delete")
    db.execute("DELETE FROM audit WHERE seq = 4")
    db.commit()
    r = log.verify()
    assert not r.ok and r.first_bad_seq == 4


def test_anchors_catch_a_fully_rewritten_chain(log, tmp_path):
    log.anchor()
    # An attacker who knows the key rebuilds a clean-looking chain from scratch.
    os.remove(tmp_path / "audit.db")
    forged = AuditLog(tmp_path / "audit.db", KEY, tmp_path / "anchors.log")
    for i in range(5):
        forged.append("acme", "agent-17", "unmask", f"r{i}", {"revealed": []})
    assert forged.verify().ok
    ok, msg = forged.check_anchors()
    assert not ok and "seq 5" in msg


# ── proxy, end to end ──

@pytest.fixture
async def env(tmp_path):
    mock = create_mock()
    s = Settings()
    s.data_dir, s.upstream_openai, s.upstream_anthropic = tmp_path, "http://mock/v1", "http://mock"
    app = create_app(s, transport=httpx.ASGITransport(app=mock))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://proxy") as client:
            yield client, mock, app


def chat(content: str, stream: bool = False) -> dict:
    return {"model": "m", "stream": stream, "messages": [{"role": "user", "content": content}]}


def auth(key: str) -> dict:
    return {"authorization": f"Bearer {key}"}


async def test_no_raw_pii_ever_reaches_the_model(env):
    client, mock, _ = env
    texts = [t for t, labels, _ in corpus(600) if labels]   # 292 PII-bearing requests
    for t in texts:
        r = await client.post("/v1/chat/completions", headers=auth("dev-backoffice-key"), json=chat(t))
        assert r.status_code == 200
    leaked = [b for b in mock.state.received if find_pii(json.dumps(b))]
    assert leaked == [] and len(mock.state.received) == len(texts)


async def test_roles_see_what_their_policy_allows(env):
    client, _, _ = env
    msg = "SSN 123-45-6789, card 4111 1111 1111 1111"
    got = {}
    for role in ["support", "backoffice", "analytics"]:
        r = await client.post("/v1/chat/completions", headers=auth(f"dev-{role}-key"), json=chat(msg))
        got[role] = r.json()["choices"][0]["message"]["content"]
    assert "***-**-6789" in got["support"] and "VISA •••• 1111" in got["support"]
    assert "123-45-6789" in got["backoffice"] and "4111 1111 1111 1111" in got["backoffice"]
    assert "123-45-6789" not in got["analytics"] and "[[SSN:" in got["analytics"]


@pytest.mark.parametrize("path,body_key", [("/v1/chat/completions", "openai"), ("/v1/messages", "anthropic")])
async def test_streaming_restores_tokens_split_into_3_char_chunks(env, path, body_key):
    client, _, _ = env
    body = chat("SSN 123-45-6789 card 4111 1111 1111 1111", stream=True)
    if body_key == "anthropic":
        body["max_tokens"] = 100
    r = await client.post(path, headers=auth("dev-backoffice-key"), json=body)
    events = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: {")]
    if body_key == "openai":
        text = "".join(e["choices"][0]["delta"].get("content") or "" for e in events)
    else:
        text = "".join(e["delta"].get("text", "") for e in events if e.get("type") == "content_block_delta")
    assert text == "Noted. You wrote: SSN 123-45-6789 card 4111 1111 1111 1111"


async def test_another_tenant_cannot_unmask_our_tokens(env):
    client, _, _ = env
    r = await client.post("/v1/chat/completions", headers=auth("dev-analytics-key"), json=chat("SSN 123-45-6789"))
    token_text = r.json()["choices"][0]["message"]["content"].split("You wrote: ")[1]
    r2 = await client.post("/v1/chat/completions", headers=auth("dev-globex-key"), json=chat(f"Unmask {token_text} please"))
    assert "123-45-6789" not in r2.text


async def test_invented_pii_in_the_answer_is_removed(env):
    client, _, _ = env
    r = await client.post("/v1/chat/completions", headers=auth("dev-support-key"), json=chat("INVENT an example"))
    assert "219-09-9999" not in r.text and "[SSN REMOVED]" in r.text


async def test_fail_closed_and_auth(env):
    client, mock, _ = env
    assert (await client.post("/v1/chat/completions", json=chat("x"))).status_code == 401
    r = await client.post("/v1/chat/completions", headers={**auth("dev-support-key"), "content-type": "application/json"}, content=b"{not json")
    assert r.status_code == 400 and mock.state.received == []


async def test_audit_records_decisions_without_values_and_verifies(env, tmp_path):
    client, _, app = env
    r = await client.post("/v1/chat/completions", headers=auth("dev-support-key"), json=chat("SSN 123-45-6789"))
    assert r.headers["x-pii-masked"] == "1" and r.headers["x-pii-restored"] == "1"
    entries = app.state.audit.entries()
    assert entries[0]["action"] == "unmask" and entries[0]["detail"]["revealed"][0]["mode"] == "last4"
    assert entries[1]["action"] == "mask" and entries[1]["detail"]["counts"] == {"SSN": 1}
    raw = (tmp_path / "audit.db").read_bytes() + (tmp_path / "audit.db-wal").read_bytes()
    assert b"123-45-6789" not in raw and b"123456789" not in raw
    v = await client.get("/audit/verify", headers=auth("dev-backoffice-key"))
    assert v.json()["ok"] is True
    assert (await client.get("/audit/verify", headers=auth("dev-support-key"))).status_code == 403
