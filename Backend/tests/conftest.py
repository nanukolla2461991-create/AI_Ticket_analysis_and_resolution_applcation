import os
import tempfile
from datetime import datetime
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.main import app  # note: this loads Backend/.env into the environment

from app import auth, component_library, component_sync, components, sops  # noqa: E402

# Removed for the whole run, not per test: a background thread that outlives its test must not find them restored.
for _name in ("EBS_USER", "EBS_PASSWORD", "EBS_DSN", "ORACLE_HOST", "ORACLE_PORT", "ORACLE_SERVICE_NAME", "SOP_DB_SCHEMA", "SOP_DB_TABLESPACE", "EBS_CLIENT_DIR", "SOP_DB", "SOP_SOURCE", "SOP_DIR",
              "COMPONENTS_SOURCE", "PMS_USER", "PMS_PASSWORD", "PMS_DSN", "PMS_TABLE", "PMS_HEADER_TABLE"):
    os.environ.pop(_name, None)

# The schedule and history of these tests, never the real ones (the app reads them in the background as well).
os.environ["SOP_SYNC_FILE"] = os.path.join(tempfile.mkdtemp(prefix="sop-sync-"), "sop_sync.json")
os.environ["COMPONENT_SYNC_FILE"] = os.environ["SOP_SYNC_FILE"].replace("sop_sync.json", "component_sync.json")

AI_SETTINGS = ("AI_PROVIDER", "AI_MODE", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "GEMINI_API_KEY", "GOOGLE_API_KEY",
               "APP_PASSWORD", "ADMIN_PASSWORD")


@pytest.fixture(autouse=True)
def isolate_ai_settings(monkeypatch):
    """Tests must not depend on (or spend) the real keys or password in Backend/.env."""
    for name in AI_SETTINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("COMPONENTS_URL", "")  # no real component library in tests (test_components fakes one)
    auth.reset_for_tests()
    components.clear_cache()
    monkeypatch.setenv("SOP_DIR", "")  # no real SOPs in tests (test_sops makes its own)
    monkeypatch.delenv("SOP_SEND_TO_AI", raising=False)
    monkeypatch.setenv("SOP_SEMANTIC", "false")  # test_sops_semantic uses a fake model
    monkeypatch.setattr(sops, "SYNONYMS_FILE", sops.Path("no-synonyms.txt"))  # tests that need some write their own
    monkeypatch.setenv("SOP_IMAGES", "false")  # test_sop_pictures and test_sop_db use fakes
    monkeypatch.setenv("SOP_DB", "false")  # tests must never reach the real database
    monkeypatch.delenv("SOP_SOURCE", raising=False)
    for name in ("EBS_USER", "EBS_PASSWORD", "EBS_DSN", "ORACLE_HOST", "ORACLE_PORT", "ORACLE_SERVICE_NAME", "SOP_DB_SCHEMA", "SOP_DB_TABLESPACE", "EBS_CLIENT_DIR", "COMPONENTS_SOURCE"):
        monkeypatch.delenv(name, raising=False)
    sops.reset_for_tests()
    component_library.reset_for_tests()
    component_sync.reset_for_tests()
    for name in ("SOP_SYNC_FILE", "COMPONENT_SYNC_FILE"):
        sops.Path(os.environ[name]).unlink(missing_ok=True)


def make_xlsx(rows: list[list], extra_sheets: dict[str, list[list]] | None = None, title: str = "Sheet1") -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = title
    for r in rows:
        ws.append(r)
    for name, sheet_rows in (extra_sheets or {}).items():
        s = wb.create_sheet(name)
        for r in sheet_rows:
            s.append(r)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


# The layout of the user's TICKETS.xlsx: SUBJECT, DESC.
USER_FORMAT = [
    ["SUBJECT", "DESC"],
    ["Gross Sales Item / Org SPE in SIOP Export Petmate report",
     "I noticed that the SIOP Export Petmate report shows different Gross $ in months prior to current."],
    ["ASN charges 12.16.2026.xlsx",
     "Please see attached spreadsheet.  MCX is claiming missing/inaccurate/unusable ASN for 850 PO."],
    ["Oracle - Ship stage lanes empty but unavailable",
     "Ship stage lanes 62 and 57 have not been used since 11/13/26 and are unavailable for assignment."],
    ["Problem with PO Extract",
     "I have attempted to extract/export and print PO#384190 from Oracle and I have been receiving errors."],
]

WITH_EXTRAS = [
    ["Ticket ID", "Title", "Description", "Priority", "Opened"],
    ["INC-1", "Printer down", "DC2 printer not printing", "High", datetime(2026, 12, 20, 9, 30)],
    ["INC-2", "VPN slow", "VPN slow since morning", None, datetime(2026, 12, 21)],
]


@pytest.fixture
def user_format_xlsx() -> bytes:
    return make_xlsx(USER_FORMAT)


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c
