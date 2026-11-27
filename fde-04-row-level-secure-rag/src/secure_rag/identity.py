"""Who is calling? Verify the access token and return ONE thing: the subject.

What we deliberately do NOT trust from the token: groups, roles, department,
clearance. Those come from the directory, resolved inside the database at request
time (rls.open_session). Why:
  * a token lives minutes; a revoked group membership must stop working NOW,
  * IdPs truncate big group lists (Entra ID "groups overage" after 200 groups),
  * a bug or misconfiguration that lets someone add a claim must not grant access.

Tokens come from your IdP or Project 1's broker. Locally, DevIssuer stands in for it.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from .config import Settings

# An explicit allow-list. Never "none"; never HS256 (a public key must not double as an HMAC secret).
ALGORITHMS = ["RS256", "ES256"]
MAX_TOKEN_LIFETIME = 3600          # refuse tokens that live longer than an hour
SUBJECT = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


class AuthError(Exception):
    """Any reason a token is not acceptable. The API answers every one with the same 401."""


@dataclass(frozen=True)
class Caller:
    subject: str              # "user:jordan": the only identity the database is told about
    actor: str | None = None  # an AI agent acting for the user (RFC 8693 `act`, see Project 1)


class TokenVerifier:
    def __init__(self, settings: Settings):
        self.settings = settings
        if settings.jwks_url:
            # Remote IdP: keys fetched and cached; a new `kid` triggers a refetch (key rotation).
            self._client = jwt.PyJWKClient(settings.jwks_url, cache_keys=True, lifespan=300)
            self._keys = None
        else:
            self._client = None
            jwks = json.loads((settings.keys_dir / "jwks.json").read_text())
            self._keys = {k.key_id: k for k in jwt.PyJWKSet.from_dict(jwks).keys}

    def _signing_key(self, token: str):
        if self._client:
            return self._client.get_signing_key_from_jwt(token).key
        kid = jwt.get_unverified_header(token).get("kid")
        if kid not in self._keys:
            raise AuthError("unknown signing key")
        return self._keys[kid].key

    def verify(self, token: str) -> Caller:
        try:
            claims = jwt.decode(
                token,
                self._signing_key(token),
                algorithms=ALGORITHMS,
                audience=self.settings.jwt_audience,     # a token minted for another app is refused
                issuer=self.settings.jwt_issuer,
                leeway=30,                               # tolerate small clock differences
                options={"require": ["exp", "iat", "sub", "iss", "aud"]},
            )
        except (jwt.PyJWTError, ValueError) as e:
            raise AuthError(str(e)) from e
        if claims["exp"] - claims["iat"] > MAX_TOKEN_LIFETIME:
            raise AuthError("token lifetime too long")
        sub = str(claims["sub"])
        if not SUBJECT.match(sub):
            raise AuthError("malformed subject")
        act = claims.get("act")
        actor = str(act.get("sub")) if isinstance(act, dict) and act.get("sub") else None
        # Deliberately ignored: claims.get("groups"), claims.get("roles"), claims.get("clearance").
        return Caller(subject=f"user:{sub}", actor=actor)


# ───────────────────────── local development issuer ─────────────────────────

def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _thumbprint(jwk: dict) -> str:
    """RFC 7638 key ID: hash of the key's required members, so the kid is stable and unique."""
    canonical = json.dumps({k: jwk[k] for k in ("e", "kty", "n")}, separators=(",", ":"), sort_keys=True)
    return _b64url(hashlib.sha256(canonical.encode()).digest())


def ensure_dev_keys(keys_dir: Path) -> None:
    """Create an RSA key pair and a JWKS file once. The private key is chmod 600."""
    private = keys_dir / "dev-issuer.pem"
    if private.exists():
        return
    keys_dir.mkdir(parents=True, exist_ok=True)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
    os.chmod(private, 0o600)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update(kid=_thumbprint(jwk), use="sig", alg="RS256")
    (keys_dir / "jwks.json").write_text(json.dumps({"keys": [jwk]}, indent=2))


class DevIssuer:
    """Stand-in for the identity provider. Only reachable from the API when DEV_MODE=1."""

    def __init__(self, settings: Settings):
        ensure_dev_keys(settings.keys_dir)
        self.settings = settings
        self._key = serialization.load_pem_private_key((settings.keys_dir / "dev-issuer.pem").read_bytes(), None)
        self._kid = json.loads((settings.keys_dir / "jwks.json").read_text())["keys"][0]["kid"]

    def mint(self, username: str, ttl: int = 300, **extra) -> str:
        now = int(time.time())
        claims = {"iss": self.settings.jwt_issuer, "aud": self.settings.jwt_audience,
                  "sub": username, "iat": now, "exp": now + ttl, **extra}
        return jwt.encode(claims, self._key, algorithm="RS256", headers={"kid": self._kid})
