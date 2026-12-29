import base64
import time

import pytest

from app import auth

PASSWORD, ADMIN_PASSWORD = "correct horse battery", "another staple"


@pytest.fixture
def protected(monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", PASSWORD)
    monkeypatch.setenv("ADMIN_PASSWORD", ADMIN_PASSWORD)
    monkeypatch.setenv("AI_PROVIDER", "demo")


def login(client, password, ip=None, name="user"):
    headers = {"cf-connecting-ip": ip} if ip else {}
    return client.post("/api/login", json={"username": name, "password": password}, headers=headers)


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def test_sign_in_required_reply_carries_cors_header(client, protected):
    # A deployed frontend on another address must be able to read the 401, or the browser
    # reports a CORS error and the sign-in form never appears.
    origin = "http://localhost:5173"
    r = client.get("/api/ai/status", headers={"Origin": origin})
    assert r.status_code == 401 and r.headers.get("access-control-allow-origin") == origin


def test_open_when_no_password_is_set(client):
    assert client.get("/api/health").json()["sign_in_required"] is False
    assert client.get("/api/ai/status").status_code == 200


def test_every_api_call_needs_sign_in(client, protected):
    assert client.get("/api/health").json()["sign_in_required"] is True  # health stays open
    for method, path in [("get", "/api/ai/status"), ("post", "/api/excel/read"), ("post", "/api/ai/analyze"),
                         ("post", "/api/excel/export")]:
        r = getattr(client, method)(path)
        assert r.status_code == 401 and r.json()["detail"] == "Please sign in.", path


def test_login_and_use_the_token(client, protected):
    r = login(client, PASSWORD)
    assert r.status_code == 200 and r.json()["expires_in_hours"] == auth.TOKEN_HOURS
    token = r.json()["token"]
    assert client.get("/api/ai/status", headers=bearer(token)).json()["mode"] == "demo"


def test_wrong_password(client, protected):
    r = login(client, "guess")
    assert r.status_code == 401 and r.json()["detail"] == "Wrong user name or password."


@pytest.mark.parametrize("token", ["", "garbage", base64.urlsafe_b64encode(b"9999999999.abc.fake").decode()])
def test_bad_tokens_are_rejected(client, protected, token):
    assert client.get("/api/ai/status", headers=bearer(token)).status_code == 401


def test_tampered_token_is_rejected(client, protected):
    expires, role, nonce, sig = base64.urlsafe_b64decode(login(client, PASSWORD).json()["token"]).decode().split(".")
    forged = base64.urlsafe_b64encode(f"{int(expires) + 999999}.{role}.{nonce}.{sig}".encode()).decode()
    assert client.get("/api/ai/status", headers=bearer(forged)).status_code == 401


def test_tokens_expire():
    token = auth.issue_token("user", now=time.time() - (auth.TOKEN_HOURS * 3600 + 10))
    assert auth.token_role(token) is None
    assert auth.token_role(auth.issue_token("user")) == "user"


def test_repeated_wrong_passwords_block_that_address_only(client, protected):
    for _ in range(auth.MAX_FAILURES):
        assert login(client, "wrong", ip="203.0.113.9").status_code == 401
    r = login(client, PASSWORD, ip="203.0.113.9")  # even the right password is refused while blocked
    assert r.status_code == 429 and "15 minutes" in r.json()["detail"]
    assert login(client, PASSWORD, ip="198.51.100.4").status_code == 200  # other people are not affected


def test_block_ends_after_the_window():
    now = time.time()
    for _ in range(auth.MAX_FAILURES):
        auth.check_login("x", "user", "wrong", now=now)
    assert auth.blocked("x", now=now)
    assert not auth.blocked("x", now=now + auth.FAILURE_WINDOW + 1)


# ---- Admin and user ---------------------------------------------------------------------

ADMIN_ONLY = [("get", "/api/sops"), ("get", "/api/sops?q=po"), ("get", "/api/sops/"), ("get", "/api/sops/status"),
              ("get", "/api/sops/sync"), ("post", "/api/sops/sync"), ("get", "/api/sops/0123456789abcdef"),
              ("post", "/api/sops/pictures/search"), ("get", "/api/%73ops")]


def test_each_account_has_its_own_password(client, protected):
    assert login(client, PASSWORD).json()["role"] == "user"
    assert login(client, ADMIN_PASSWORD, name=" Admin ").json()["role"] == "admin"
    for name, password in [("admin", PASSWORD), ("user", ADMIN_PASSWORD), ("root", PASSWORD), ("", PASSWORD), ("admin", "")]:
        assert login(client, password, ip=name or "none", name=name).status_code == 401


def test_sop_pages_are_for_admin_only(client, protected):
    user, admin = (bearer(login(client, p, name=n).json()["token"]) for n, p in [("user", PASSWORD), ("admin", ADMIN_PASSWORD)])
    for method, path in ADMIN_ONLY:
        r = getattr(client, method)(path, headers=user)
        assert r.status_code == 403 and "admin" in r.json()["detail"], path
        assert getattr(client, method)(path, headers=admin).status_code not in (401, 403), path
    # An SOP listed with a ticket can still be downloaded (404: there are no SOPs in this test).
    assert client.get("/api/sops/0123456789abcdef/download", headers=user).status_code == 404
    assert client.get("/api/ai/status", headers=user).status_code == 200


def test_me(client, protected):
    assert client.get("/api/me").status_code == 401
    for name, password in [("user", PASSWORD), ("admin", ADMIN_PASSWORD)]:
        r = client.get("/api/me", headers=bearer(login(client, password, name=name).json()["token"]))
        assert r.json() == {"role": name, "sign_in_required": True}


def test_everyone_is_admin_when_no_password_is_set(client):
    assert client.get("/api/me").json() == {"role": "admin", "sign_in_required": False}
    assert client.get("/api/sops").status_code == 200


def test_nobody_is_admin_without_an_admin_password(client, protected, monkeypatch):
    monkeypatch.delenv("ADMIN_PASSWORD")
    assert login(client, "", name="admin").status_code == login(client, PASSWORD, name="admin").status_code == 401
    assert client.get("/api/sops", headers=bearer(login(client, PASSWORD).json()["token"])).status_code == 403


def test_a_user_token_cannot_be_made_into_an_admin_token(client, protected):
    raw = base64.urlsafe_b64decode(login(client, PASSWORD).json()["token"]).decode()
    forged = base64.urlsafe_b64encode(raw.replace(".user.", ".admin.").encode()).decode()
    assert client.get("/api/me", headers=bearer(forged)).status_code == 401


def test_a_forged_host_header_does_not_open_the_app(client, protected):
    for host in ("x/api/health?", "x/api/health#"):
        assert client.get("/api/ai/status", headers={"Host": host}).status_code in (400, 401)
