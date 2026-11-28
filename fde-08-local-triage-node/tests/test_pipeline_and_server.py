import json

import httpx

from conftest import FakeBackend, client
from triage_node.cloud import CloudClient, CloudRefused, restore
from triage_node.egress import AllowlistTransport, EgressDenied
from triage_node.mock_cloud import create_cloud
from triage_node.models import Route, Ticket
from triage_node.server import create_app
from triage_node.triage import TriageNode

import pytest

CARD_TICKET = "Hi, this is Maria Lopez. Card 4111 1111 1111 1111 was charged twice."


async def run(reply=None, text=CARD_TICKET, **kw):
    return await TriageNode(FakeBackend(reply, **kw)).triage(Ticket(id="t1", text=text))


async def test_rules_override_a_model_that_says_public():
    r = await run({"sensitivity": "public", "people": ["Maria Lopez"]})
    assert r.route == Route.cloud_redacted and r.sensitivity.value == "confidential"
    assert r.redacted_text == "Hi, this is [NAME_1]. Card [CARD_1] was charged twice."


async def test_model_finds_what_rules_cannot():
    r = await run({"category": "medical_claim", "sensitivity": "confidential", "health": ["chemotherapy"]},
                  text="My chemotherapy claim was denied, please review.")
    assert r.route == Route.local_only and r.redacted_text is None


async def test_invented_pii_is_ignored_and_reported():
    r = await run({"sensitivity": "confidential", "people": ["Maria Lopez", "John Smith"]})
    assert [s.text for s in r.spans if s.kind == "NAME"] == ["Maria Lopez"]
    assert any("not found in the text" in why for why in r.reasons)


async def test_names_match_whole_words_only():
    r = await run({"sensitivity": "confidential", "people": ["Ann"]}, text="Ann asked about the Annual plan.")
    assert r.redacted_text == "[NAME_1] asked about the Annual plan."


@pytest.mark.parametrize("kw", [
    {"error": httpx.ConnectError("refused")},
    {"error": httpx.ReadTimeout("slow")},
    {"raw": "Sure! Here is the JSON you asked for:"},
    {"raw": json.dumps({"category": "spam", "urgency": "normal", "sensitivity": "public"})},
])
async def test_model_failure_fails_safe_to_local(kw):
    r = await run(**kw, text="URGENT: my card was stolen, block it")
    assert r.degraded and r.route == Route.local_only and r.redacted_text is None
    assert r.urgency.value == "high"                      # keyword fallback still queues it sensibly


async def test_summary_with_pii_is_dropped():
    r = await run({"sensitivity": "confidential", "people": ["Maria Lopez"], "summary": "refund for card 4111 1111 1111 1111"})
    assert r.summary == "" and any("summary" in why for why in r.reasons)


async def test_rules_only_mode_still_screens(settings):
    r = await TriageNode(FakeBackend(), use_model=False).triage(Ticket(id="t", text=CARD_TICKET))
    assert r.route == Route.cloud_redacted and "Maria Lopez" in r.redacted_text   # this is why the model is needed


async def test_server_end_to_end(settings):
    cloud = create_cloud()
    app = create_app(settings, FakeBackend({"sensitivity": "confidential", "category": "billing", "people": ["Maria Lopez"]}),
                     cloud_transport=httpx.ASGITransport(app=cloud))
    async with client(app) as c:
        h = {"authorization": "Bearer dev-node-token"}
        assert (await c.post("/v1/triage", json={"id": "x", "text": "hi"})).status_code == 401
        r = (await c.post("/v1/triage", json={"id": "A1", "text": CARD_TICKET, "draft_reply": True}, headers=h)).json()
        assert r["result"]["route"] == "cloud_redacted"
        assert r["reply"].startswith("Hi Maria Lopez")                       # restored locally
        sent = json.dumps(cloud.state.received)
        assert "Maria" not in sent and "4111" not in sent and "[CARD_1]" in sent
        m = (await c.get("/metrics")).json()
        assert m["tickets"] == 1 and m["routes"] == {"cloud_redacted": 1}
    audit = (settings.data_dir / "audit.jsonl").read_text()
    assert "Maria" not in audit and "4111" not in audit and '"CARD": 1' in audit


async def test_local_only_never_reaches_the_cloud(settings):
    cloud = create_cloud()
    app = create_app(settings, FakeBackend({"category": "medical_claim", "sensitivity": "restricted", "health": ["chemotherapy"]}),
                     cloud_transport=httpx.ASGITransport(app=cloud))
    async with client(app) as c:
        h = {"authorization": "Bearer dev-node-token"}
        r = (await c.post("/v1/triage", json={"id": "M1", "text": "My chemotherapy claim was denied.", "draft_reply": True}, headers=h)).json()
        assert r["queued_locally"] and r["reply"] is None
        q = (await c.get("/v1/local-queue", headers=h)).json()
    assert q[0]["text"] == "My chemotherapy claim was denied." and cloud.state.received == []


async def test_cloud_client_refuses_local_only():
    r = await run({"category": "legal", "sensitivity": "restricted"}, text="My lawyer will contact you.")
    with pytest.raises(CloudRefused):
        await CloudClient("http://cloud.mock/v1", "m").draft_reply(r)


async def test_egress_allowlist_blocks_unknown_hosts():
    t = AllowlistTransport({"127.0.0.1"}, inner=httpx.MockTransport(lambda req: httpx.Response(200)))
    async with httpx.AsyncClient(transport=t) as http:
        assert (await http.get("http://127.0.0.1:11434/")).status_code == 200
        with pytest.raises(EgressDenied):
            await http.get("https://huggingface.co/api/models")
    assert t.denied == ["huggingface.co"]


async def test_restore_maps_placeholders_back():
    r = await run({"sensitivity": "confidential", "people": ["Maria Lopez"]})
    assert restore("Dear [NAME_1], your card [CARD_1] is safe.", CARD_TICKET, r) == \
        "Dear Maria Lopez, your card 4111 1111 1111 1111 is safe."
