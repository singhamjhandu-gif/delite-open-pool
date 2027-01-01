import hashlib
import hmac
import secrets
from datetime import timedelta

import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .timeutil import utcnow

MAX_FAILURES = 5
LOCKOUT = timedelta(minutes=15)
_bearer = HTTPBearer(auto_error=False)


def hash_secret(plain: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(plain.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}${digest.hex()}"


def verify_secret(plain: str, stored: str | None) -> bool:
    if not stored:
        return False
    salt, digest = stored.split("$")
    actual = hashlib.scrypt(plain.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
    return hmac.compare_digest(actual.hex(), digest)


async def check_login(db, key: str, plain: str, stored: str | None) -> None:
    """Verify a PIN or password, locking the account key after repeated failures."""
    now = utcnow()
    record = await db.login_failures.find_one({"_id": key})
    if record and now - _aware(record["first_at"]) > LOCKOUT:
        await db.login_failures.delete_one({"_id": key})
        record = None
    if record and record["count"] >= MAX_FAILURES:
        raise HTTPException(429, "Too many attempts. Try again in 15 minutes.")
    if not verify_secret(plain, stored):
        await db.login_failures.update_one(
            {"_id": key}, {"$inc": {"count": 1}, "$setOnInsert": {"first_at": now}}, upsert=True
        )
        raise HTTPException(401, "Wrong login details")
    await db.login_failures.delete_one({"_id": key})


def _aware(value):
    return value if value.tzinfo else value.replace(tzinfo=utcnow().tzinfo)


def make_token(secret: str, subject: str, role: str) -> str:
    claims = {"sub": subject, "role": role, "exp": utcnow() + timedelta(hours=12)}
    return jwt.encode(claims, secret, algorithm="HS256")


def _subject(request: Request, cred: HTTPAuthorizationCredentials | None, role: str) -> str:
    if cred is None:
        raise HTTPException(401, "Login required")
    try:
        claims = jwt.decode(cred.credentials, request.app.state.settings.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(401, "Session expired, log in again")
    if claims.get("role") != role:
        raise HTTPException(403, "Not allowed")
    return claims["sub"]


async def current_partner(request: Request, cred=Depends(_bearer)) -> dict:
    partner = await request.app.state.db.partners.find_one({"_id": _subject(request, cred, "partner")})
    if not partner or not partner.get("active"):
        raise HTTPException(403, "Account is inactive")
    return partner


async def current_admin(request: Request, cred=Depends(_bearer)) -> str:
    return _subject(request, cred, "admin")
