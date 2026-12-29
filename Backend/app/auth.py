"""Optional sign-in, for sharing the app through a public link (e.g. a Cloudflare tunnel).

There are two accounts, each switched on by its password in Backend/.env: "admin" (ADMIN_PASSWORD) and "user"
(APP_PASSWORD). Only admin can use the SOP library, the SOP sync and the reusable components. Without any password the app is open and
everyone is admin (fine on your own machine). With only APP_PASSWORD set, nobody is admin.

- POST /api/login with the user name and password returns a signed token that expires after TOKEN_HOURS.
- Every other /api/ call (except health and login) needs "Authorization: Bearer <token>".
- Tokens are signed with a random key made at startup, so restarting the backend signs everyone out.
- After MAX_FAILURES wrong passwords from one address within FAILURE_WINDOW seconds, that address
  is blocked for the rest of the window.
"""

import base64
import hashlib
import hmac
import os
import re
import secrets
import time
from collections import defaultdict, deque

TOKEN_HOURS = 12
MAX_FAILURES = 5
FAILURE_WINDOW = 15 * 60
OPEN_PATHS = {"/api/health", "/api/login"}
ADMIN, USER = "admin", "user"
PASSWORD_SETTINGS = {ADMIN: "ADMIN_PASSWORD", USER: "APP_PASSWORD"}
# Everything about SOPs and components is for admin, new routes included, except downloading what is listed with a ticket.
_ADMIN_AREAS = ("/api/sops", "/api/components")
_USER_PATH = re.compile(r"/api/sops/[^/]+/download|/api/components/files/[^/]+/download|/api/components/status")

_signing_key = secrets.token_bytes(32)
_failures: dict[str, deque] = defaultdict(deque)


def _password(role: str) -> str:
    return os.getenv(PASSWORD_SETTINGS.get(role, "")) or ""


def required() -> bool:
    return any(_password(role) for role in PASSWORD_SETTINGS)


def allowed(role: str, path: str) -> bool:
    """Whether someone who is signed in may use this address."""
    return role == ADMIN or not path.startswith(_ADMIN_AREAS) or bool(_USER_PATH.fullmatch(path))


def _sign(payload: str) -> str:
    return hmac.new(_signing_key, payload.encode(), hashlib.sha256).hexdigest()


def issue_token(role: str, now: float | None = None) -> str:
    expires = int((now or time.time()) + TOKEN_HOURS * 3600)
    payload = f"{expires}.{role}.{secrets.token_hex(8)}"
    raw = f"{payload}.{_sign(payload)}"
    return base64.urlsafe_b64encode(raw.encode()).decode()


def token_role(token: str | None, now: float | None = None) -> str | None:
    """Who the token was given to, or None if it is not valid."""
    if not token:
        return None
    try:
        expires, role, nonce, signature = base64.urlsafe_b64decode(token.encode()).decode().split(".")
        expired = int(expires) < (now or time.time())
    except (ValueError, UnicodeDecodeError):
        return None
    genuine = hmac.compare_digest(signature.encode(), _sign(f"{expires}.{role}.{nonce}").encode())
    return role if genuine and not expired and role in PASSWORD_SETTINGS else None


def _recent_failures(client: str, now: float) -> deque:
    attempts = _failures[client]
    while attempts and attempts[0] < now - FAILURE_WINDOW:
        attempts.popleft()
    return attempts


def blocked(client: str, now: float | None = None) -> bool:
    return len(_recent_failures(client, now or time.time())) >= MAX_FAILURES


def check_login(client: str, name: str, given: str, now: float | None = None) -> str | None:
    """The account's role, or None if the name or password is wrong."""
    now = now or time.time()
    role = name.strip().lower()
    expected = _password(role)
    if expected and hmac.compare_digest(given.encode(), expected.encode()):
        return role
    _recent_failures(client, now).append(now)
    return None


def client_id(headers, fallback: str | None) -> str:
    # Behind a Cloudflare tunnel every request comes from localhost; Cloudflare sets the real address.
    return headers.get("cf-connecting-ip") or fallback or "unknown"


def reset_for_tests() -> None:
    _failures.clear()
