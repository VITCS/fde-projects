"""The vault: deterministic tokens out, encrypted originals in.

Determinism is what keeps the model's reasoning intact: the same card in the same
scope ALWAYS becomes the same token, so the model can still tell "same card twice"
from "two different cards", count customers, and follow an SSN across turns.

    token = UUIDv8( HMAC-SHA256(tenant token key, kind | scope | digits)[:16] )

Keys (envelope encryption):
    MASTER KEY (from a KMS/HSM in production)
      └─ wraps a random DATA KEY per tenant (AES-256-GCM, stored wrapped)
           ├─ HKDF → token key  (HMAC for deterministic tokens)
           └─ HKDF → vault key  (AES-256-GCM for the stored originals)

Crypto-shredding: delete a tenant's wrapped data key and every original becomes
unrecoverable, even from backups. That is how "right to erasure" is done at scale.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .detect import Finding


@dataclass(frozen=True)
class Secret:
    kind: str
    brand: str
    digits: str


def _hkdf(key: bytes, info: str) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info.encode()).derive(key)


def uuid8(digest: bytes) -> str:
    """RFC 9562 UUID version 8 ("custom"): 122 bits from our HMAC, version/variant bits set."""
    b = bytearray(digest[:16])
    b[6] = (b[6] & 0x0F) | 0x80   # version 8
    b[8] = (b[8] & 0x3F) | 0x80   # RFC 9562 variant
    return str(uuid.UUID(bytes=bytes(b)))


class Vault:
    def __init__(self, path: str | Path, master_key: bytes):
        if len(master_key) != 32:
            raise ValueError("master key must be 32 bytes")
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._master = AESGCM(master_key)
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.executescript("""
            PRAGMA journal_mode = WAL;
            CREATE TABLE IF NOT EXISTS tenant_keys (
              tenant TEXT PRIMARY KEY, nonce BLOB NOT NULL, wrapped BLOB NOT NULL, created_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS tokens (
              tenant TEXT NOT NULL, scope TEXT NOT NULL, token TEXT NOT NULL, kind TEXT NOT NULL, brand TEXT NOT NULL,
              nonce BLOB NOT NULL, ciphertext BLOB NOT NULL, created_at REAL NOT NULL, last_seen REAL NOT NULL,
              PRIMARY KEY (tenant, scope, token));
        """)
        self._keys: dict[str, tuple[bytes, AESGCM]] = {}

    # ── keys ──
    def _tenant_keys(self, tenant: str) -> tuple[bytes, AESGCM]:
        if tenant in self._keys:
            return self._keys[tenant]
        row = self._db.execute("SELECT nonce, wrapped FROM tenant_keys WHERE tenant = ?", (tenant,)).fetchone()
        if row:
            data_key = self._master.decrypt(row[0], row[1], tenant.encode())
        else:
            data_key, nonce = os.urandom(32), os.urandom(12)
            self._db.execute("INSERT INTO tenant_keys VALUES (?, ?, ?, ?)",
                             (tenant, nonce, self._master.encrypt(nonce, data_key, tenant.encode()), time.time()))
        keys = (_hkdf(data_key, "pii-proxy/token-key/v1"), AESGCM(_hkdf(data_key, "pii-proxy/vault-key/v1")))
        self._keys[tenant] = keys
        return keys

    # ── tokens ──
    def tokenize(self, tenant: str, scope: str, f: Finding) -> str:
        token_key, aead = self._tenant_keys(tenant)
        digest = hmac.new(token_key, f"{f.kind}|{scope}|{f.normalized}".encode(), hashlib.sha256).digest()
        token = uuid8(digest)
        now = time.time()
        exists = self._db.execute("UPDATE tokens SET last_seen = ? WHERE tenant = ? AND scope = ? AND token = ?",
                                  (now, tenant, scope, token)).rowcount
        if not exists:
            nonce = os.urandom(12)
            # AAD binds the ciphertext to its row: copying it under another token or tenant fails to decrypt.
            aad = f"{tenant}|{scope}|{token}|{f.kind}".encode()
            ct = aead.encrypt(nonce, f.normalized.encode(), aad)
            self._db.execute("INSERT OR IGNORE INTO tokens VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                             (tenant, scope, token, f.kind, f.brand, nonce, ct, now, now))
        return token

    def lookup(self, tenant: str, scope: str, token: str) -> Secret | None:
        """Only tokens minted for THIS tenant and scope resolve. Anything else → None."""
        row = self._db.execute("SELECT kind, brand, nonce, ciphertext FROM tokens WHERE tenant = ? AND scope = ? AND token = ?",
                               (tenant, scope, token.lower())).fetchone()
        if not row or not self._db.execute("SELECT 1 FROM tenant_keys WHERE tenant = ?", (tenant,)).fetchone():
            return None
        _, aead = self._tenant_keys(tenant)
        digits = aead.decrypt(row[2], row[3], f"{tenant}|{scope}|{token.lower()}|{row[0]}".encode()).decode()
        return Secret(row[0], row[1], digits)

    def shred(self, tenant: str) -> int:
        """Crypto-shredding: destroy the tenant's data key; every original becomes unrecoverable."""
        self._keys.pop(tenant, None)
        self._db.execute("DELETE FROM tenant_keys WHERE tenant = ?", (tenant,))
        return self._db.execute("DELETE FROM tokens WHERE tenant = ?", (tenant,)).rowcount

    def purge(self, idle_seconds: float) -> int:
        """Retention: forget tokens nobody has used for a while."""
        return self._db.execute("DELETE FROM tokens WHERE last_seen < ?", (time.time() - idle_seconds,)).rowcount

    def count(self, tenant: str | None = None) -> int:
        q, args = ("SELECT count(*) FROM tokens WHERE tenant = ?", (tenant,)) if tenant else ("SELECT count(*) FROM tokens", ())
        return self._db.execute(q, args).fetchone()[0]
