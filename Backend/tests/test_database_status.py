from unittest.mock import MagicMock

from app import sop_db


def test_connected(client, monkeypatch):
    connection = MagicMock()
    monkeypatch.setattr(sop_db, "connect", lambda: connection)
    assert client.get("/api/database/status").json() == {"connected": True, "detail": ""}
    connection.close.assert_called_once()


def test_settings_missing(client):
    body = client.get("/api/database/status").json()
    assert body["connected"] is False and "EBS_USER" in body["detail"]


def test_failing_query_shows_only_the_code(client, monkeypatch):
    connection = MagicMock()
    connection.cursor.side_effect = RuntimeError("ORA-03113: lost contact with secret-host")
    monkeypatch.setattr(sop_db, "connect", lambda: connection)
    body = client.get("/api/database/status").json()
    assert body["connected"] is False and "ORA-03113" in body["detail"] and "secret-host" not in body["detail"]
    connection.close.assert_called_once()


def test_needs_sign_in(client, monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "a-test-password")
    assert client.get("/api/database/status").status_code == 401
