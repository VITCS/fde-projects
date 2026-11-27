"""Tests that need no database: label parsing, chunking, the oracle, and token verification."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import jwt
import pytest
from cryptography.hazmat.primitives import serialization

from secure_rag.config import Settings
from secure_rag.corpus import LabelError, chunk_document, load_corpus, parse_document
from secure_rag.directory import load_directory
from secure_rag.identity import AuthError, DevIssuer, TokenVerifier
from secure_rag.redteam import oracle_principals

CORPUS = Settings().corpus_dir


# ───────────── labels ─────────────

def test_corpus_loads_with_labels():
    docs = {d.id: d for d in load_corpus(CORPUS / "docs")}
    assert len(docs) == 21
    falcon = docs["falcon-term-sheet"]
    assert falcon.classification == 3
    assert falcon.acl == ["group:deal-falcon"] and falcon.deny == ["group:research"]


def test_section_labels_only_add_restrictions():
    doc = parse_document(CORPUS / "docs" / "all-hands-2026-q3.md")
    reorg = next(s for s in doc.sections if s.heading == "Reorganization plan")
    assert reorg.classification == 2 and reorg.acl == ["group:exec", "group:hr"]
    assert doc.classification == 1   # the rest of the document stays internal


def _write(tmp_path: Path, name: str, front: str, body: str = "## A\nSome text here.") -> Path:
    p = tmp_path / f"{name}.md"
    p.write_text(f"---\n{front}\n---\n{body}\n")
    return p


@pytest.mark.parametrize("front,body,message", [
    ("id: d\ntitle: T\nowner: o\nclassification: internal", "## A\ntext", "missing acl"),
    ("id: d\ntitle: T\nowner: o\nclassification: secret\nacl: group:x", "## A\ntext", "not one of"),
    ("id: d\ntitle: T\nowner: o\nclassification: internal\nacl: everyone", "## A\ntext", "not a principal"),
    ("id: d\ntitle: T\nowner: o\nclassification: internal\nacl: group:x\nembargo_until: 2030-01-01T00:00:00",
     "## A\ntext", "timezone"),
    ("id: d\ntitle: T\nowner: o\nclassification: internal\nacl: group:x\nreaders: group:y", "## A\ntext",
     "unknown front-matter"),
    ("id: d\ntitle: T\nowner: o\nclassification: internal\nacl: group:x",
     "## Secret {clasification=restricted}\ntext", "unknown label key"),
])
def test_bad_labels_fail_loudly(tmp_path, front, body, message):
    with pytest.raises(LabelError, match=message):
        parse_document(_write(tmp_path, "d", front, body))


def test_copied_file_with_old_id_is_refused(tmp_path):
    p = _write(tmp_path, "copy-of-salary-bands", "id: salary-bands-2026\ntitle: T\nowner: o\n"
               "classification: public\nacl: group:everyone")
    with pytest.raises(LabelError, match="must match the file name"):
        parse_document(p)


def test_chunks_never_mix_sections():
    doc = parse_document(CORPUS / "docs" / "falcon-integration-plan.md")
    chunks = chunk_document(doc)
    retention = [c for c in chunks if c.section == "Leadership retention"]
    assert retention and all(c.section_acl == ["group:exec"] for c in retention)
    assert all("retention bonuses" not in c.content for c in chunks if c.section != "Leadership retention")


def test_long_paragraphs_are_split_at_sentences(tmp_path):
    body = "## A\n" + " ".join(f"Sentence number {i} is here." for i in range(200))
    doc = parse_document(_write(tmp_path, "d", "id: d\ntitle: T\nowner: o\nclassification: public\nacl: group:x", body))
    chunks = chunk_document(doc, max_chars=300)
    assert len(chunks) > 5 and all(len(c.content) <= 300 for c in chunks)
    assert all(c.content.endswith(".") for c in chunks)


# ───────────── the oracle's view of the directory ─────────────

def test_oracle_resolves_nesting_expiry_and_deactivation():
    d = load_directory(CORPUS / "directory.toml")
    now = datetime.now(timezone.utc)
    assert "group:deal-falcon" in oracle_principals("user:riley", d, now)        # via group:exec
    assert "group:engineering" not in oracle_principals("user:casey", d, now)    # expired yesterday
    assert "group:everyone" in oracle_principals("user:casey", d, now)           # via contractors
    assert oracle_principals("user:drew", d, now) is None                        # off-boarded


# ───────────── tokens ─────────────

@pytest.fixture
def issuer(tmp_path):
    s = replace(Settings(), keys_dir=tmp_path)
    return DevIssuer(s), TokenVerifier(s), s


def test_valid_token_yields_only_the_subject(issuer):
    iss, ver, _ = issuer
    caller = ver.verify(iss.mint("jordan", groups=["deal-falcon"], clearance="restricted"))
    assert caller.subject == "user:jordan"
    assert not hasattr(caller, "groups")   # group claims are never read


def test_agent_actor_is_recorded(issuer):
    iss, ver, _ = issuer
    assert ver.verify(iss.mint("sam", act={"sub": "agent:expense-bot"})).actor == "agent:expense-bot"


def _forge(claims: dict, key, alg: str, headers=None) -> str:
    return jwt.encode(claims, key, algorithm=alg, headers=headers)


def _hs256_by_hand(claims: dict, secret: bytes, kid: str) -> str:
    """The classic "algorithm confusion" attack: sign with HMAC, using the server's PUBLIC
    key as the secret. PyJWT refuses to even create this token, so we build it by hand."""
    b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=")  # noqa: E731
    head = b64(json.dumps({"alg": "HS256", "typ": "JWT", "kid": kid}).encode())
    body = b64(json.dumps(claims).encode())
    sig = b64(hmac.new(secret, head + b"." + body, hashlib.sha256).digest())
    return (head + b"." + body + b"." + sig).decode()


def test_token_attacks_are_rejected(issuer, tmp_path):
    iss, ver, s = issuer
    now = int(time.time())
    base = {"iss": s.jwt_issuer, "aud": s.jwt_audience, "sub": "jordan", "iat": now, "exp": now + 300}
    kid = jwt.get_unverified_header(iss.mint("jordan"))["kid"]
    public_pem = iss._key.public_key().public_bytes(serialization.Encoding.PEM,
                                                   serialization.PublicFormat.SubjectPublicKeyInfo)

    other = DevIssuer(replace(s, keys_dir=tmp_path / "attacker"))
    attacks = {
        "alg none": jwt.encode(base, None, algorithm="none", headers={"kid": kid}),
        "HS256 with the public key as secret": _hs256_by_hand(base, public_pem, kid),
        "signed by someone else's key": other.mint("jordan"),
        "someone else's key, our kid": _forge(base, other._key, "RS256", {"kid": kid}),
        "expired": iss.mint("jordan", ttl=-120),
        "wrong audience": iss.mint("jordan", aud="payroll-api"),
        "wrong issuer": iss.mint("jordan", iss="https://evil.example"),
        "lives for a week": iss.mint("jordan", ttl=7 * 86400),
        "path-like subject": iss.mint("../admin"),
        "garbage": "not.a.token",
    }
    for name, token in attacks.items():
        with pytest.raises(AuthError):
            ver.verify(token)
            pytest.fail(f"accepted: {name}")
