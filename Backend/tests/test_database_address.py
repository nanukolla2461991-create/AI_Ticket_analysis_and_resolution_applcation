import pytest

from app import sop_db


def set_all(monkeypatch, **settings):
    for name, value in settings.items():
        monkeypatch.setenv(name, value)


def test_separate_settings(monkeypatch):
    set_all(monkeypatch, ORACLE_HOST=" db.example ", ORACLE_PORT="1526", ORACLE_SERVICE_NAME="lms", EBS_DSN="old:1521/x")
    assert sop_db.address() == "db.example:1526/lms"


def test_port_is_1521_when_not_set(monkeypatch):
    set_all(monkeypatch, ORACLE_HOST="db.example", ORACLE_SERVICE_NAME="lms")
    assert sop_db.address() == "db.example:1521/lms"


def test_one_line_still_works(monkeypatch):
    set_all(monkeypatch, EBS_DSN="db.example:1521/lms")
    assert sop_db.address() == "db.example:1521/lms"


@pytest.mark.parametrize("settings", [
    {"ORACLE_HOST": "db.example"}, {"ORACLE_SERVICE_NAME": "lms"}, {"ORACLE_PORT": "1521"},
])
def test_incomplete_settings_never_fall_back(monkeypatch, settings):
    set_all(monkeypatch, EBS_DSN="old:1521/x", **settings)
    with pytest.raises(sop_db.DatabaseError, match="must both be set"):
        sop_db.address()


@pytest.mark.parametrize("port", ["abc", "0", "70000"])
def test_wrong_port(monkeypatch, port):
    set_all(monkeypatch, ORACLE_HOST="db.example", ORACLE_PORT=port, ORACLE_SERVICE_NAME="lms")
    with pytest.raises(sop_db.DatabaseError, match="ORACLE_PORT"):
        sop_db.address()
