"""The full red team, every user x every forbidden section, plus ingestion safety."""

from __future__ import annotations

import shutil
from dataclasses import replace

from secure_rag.ingest import ingest
from secure_rag.redteam import run


def test_red_team_finds_no_leaks_and_no_policy_mismatch(loaded, embedder):
    report = run(loaded, embedder, log=lambda *_: None)
    assert report.leaks == []
    assert report.matrix_mismatches == []
    assert report.probes > 500


def test_typo_in_a_deny_list_refuses_the_document(loaded, embedder, tmp_path, restore):
    corpus = tmp_path / "corpus"
    shutil.copytree(loaded.corpus_dir, corpus)
    doc = corpus / "docs" / "falcon-term-sheet.md"
    doc.write_text(doc.read_text().replace("deny: group:research", "deny: group:reserch")
                   .replace("410 million", "415 million"))
    report = ingest(replace(loaded, corpus_dir=corpus), embedder, log=lambda *_: None)
    assert "falcon-term-sheet" in report.refused and "reserch" in report.refused["falcon-term-sheet"]


def test_document_deleted_at_source_is_deleted_here(loaded, embedder, db, tmp_path, restore):
    corpus = tmp_path / "corpus"
    shutil.copytree(loaded.corpus_dir, corpus)
    (corpus / "docs" / "litigation-hold-memo.md").unlink()
    report = ingest(replace(loaded, corpus_dir=corpus), embedder, log=lambda *_: None)
    assert report.deleted == ["litigation-hold-memo"]
    with db.as_user("user:avery") as conn:
        assert conn.execute("SELECT count(*) FROM app.chunks WHERE document_id = 'litigation-hold-memo'"
                            ).fetchone()[0] == 0
