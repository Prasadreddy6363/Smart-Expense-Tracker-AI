"""Password hashing and signed, HttpOnly browser sessions."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import time

SESSION_COOKIE = "expense_session"
SESSION_SECONDS = 60 * 60 * 24 * 7
SESSION_SECRET = os.getenv("SESSION_SECRET") or secrets.token_urlsafe(48)
PBKDF2_ROUNDS = 310_000


def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ROUNDS)
    return salt, digest.hex()


def verify_password(password: str, salt: str | None, expected: str | None) -> bool:
    if not salt or not expected:
        return False
    _, actual = hash_password(password, salt)
    return hmac.compare_digest(actual, expected)


def issue_session(user_id: int, username: str) -> str:
    payload = json.dumps({"uid": user_id, "username": username, "exp": int(time.time()) + SESSION_SECONDS}, separators=(",", ":")).encode()
    encoded = base64.urlsafe_b64encode(payload).rstrip(b"=").decode()
    signature = hmac.new(SESSION_SECRET.encode(), encoded.encode(), hashlib.sha256).digest()
    return encoded + "." + base64.urlsafe_b64encode(signature).rstrip(b"=").decode()


def read_session(token: str | None) -> dict | None:
    if not token or "." not in token:
        return None
    encoded, signature = token.rsplit(".", 1)
    expected = hmac.new(SESSION_SECRET.encode(), encoded.encode(), hashlib.sha256).digest()
    try:
        supplied = base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4))
        if not hmac.compare_digest(expected, supplied):
            return None
        payload = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        session = json.loads(payload)
        if int(session.get("exp", 0)) <= int(time.time()):
            return None
        if not isinstance(session.get("uid"), int) or not session.get("username"):
            return None
        return session
    except (ValueError, TypeError, json.JSONDecodeError):
        return None
