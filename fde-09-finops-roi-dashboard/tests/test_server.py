from fastapi.testclient import TestClient

from conftest import ROOT, tiny_company
from finops_roi.config import Settings
from finops_roi.otlp import span
from finops_roi.server import create_app
from finops_roi.store import connect


def test_api_end_to_end(tmp_path):
    db_path = tmp_path / "t.db"
    db = connect(db_path)
    tiny_company(db)
    db.close()
    app = create_app(Settings(db_path=db_path, prices_path=ROOT / "config" / "prices.json", ingest_token="tok", bootstrap=30))
    c = TestClient(app)
    body = {"resourceSpans": [{"scopeSpans": [{"spans": [span({"span_id": "z1", "trace_id": "t", "gen_ai.request.model": "frontier-small",
            "gen_ai.provider.name": "provider-a", "gen_ai.usage.input_tokens": 1200, "gen_ai.usage.output_tokens": 300, "user.id": "C0"},
            1_770_700_000_000_000_000)]}]}]}
    assert c.post("/v1/traces", json=body).status_code == 401
    r = c.post("/v1/traces", json=body, headers={"authorization": "Bearer tok"})
    assert r.status_code == 200 and r.json()["accepted"] == 1
    assert c.post("/v1/traces", json=body, headers={"authorization": "Bearer tok"}).json()["duplicates"] == 1
    rep = c.get("/api/report").json()
    assert rep["departments"][0]["department"] == "Ops"
    html = c.get("/").text
    assert "Pays for itself" in html and "Difference-in-differences" in html
    csv = c.get("/api/report.csv").text
    assert csv.splitlines()[0].startswith("department,cost_usd") and "Ops" in csv
