"""The SOP library page's API, and synonyms, against small documents made here."""
import pytest

from app import sops
from test_sops import make_docx


@pytest.fixture
def folder(tmp_path, monkeypatch):
    library = tmp_path / "library"
    make_docx(library / "Supply" / "PO Dates.docx", ["How the dates of an order are set."])
    make_docx(library / "Supply" / "Supplier Guide.docx", ["First line.", "Open the Purchase Order form and pick a supplier."])
    make_docx(library / "Supply" / "Planned Order Release.docx", ["Release the planned order."])
    make_docx(library / "Demand" / "Upload Customer Forecast.docx", ["Load the forecast file."])
    make_docx(library / "Demand" / "What if.docx", ["Simulate a change."])
    synonyms = tmp_path / "synonyms.txt"
    synonyms.write_text("# comment = ignored\nPO = purchase order, purchase\nPR = purchase requisition\n"
                        "POS = point of sale\nbroken line\n = nothing\n", encoding="utf-8")
    monkeypatch.setattr(sops, "SYNONYMS_FILE", synonyms)
    monkeypatch.setenv("SOP_DIR", str(library))
    monkeypatch.setattr(sops, "REFRESH_SECONDS", 0)
    return library


def search(client, q=""):
    r = client.get("/api/sops", params={"q": q})
    assert r.status_code == 200, r.text
    return r.json()


def names(client, q):
    return [s["name"] for s in search(client, q)["sops"]]


def test_lists_every_sop_without_a_search(client, folder):
    body = search(client)
    assert [s["name"] for s in body["sops"]] == ["Upload Customer Forecast", "What if", "Planned Order Release",
                                                 "PO Dates", "Supplier Guide"]
    assert body["total"] == 5 and body["note"] is None and body["synonyms"] == []


@pytest.mark.parametrize("q", ["PO", "po", "POs", "purchase", "Purchase  Order"])
def test_po_and_purchase_order_find_the_same_sops(client, folder, q):
    assert names(client, q) == ["PO Dates", "Supplier Guide"]


def test_short_forms_match_whole_words_only(client, folder):
    make_docx(folder / "ImportExport of Reports.docx", ["Post it as soon as possible."])
    make_docx(folder / "Upload POS History.docx", ["Load it."])
    assert names(client, "PO") == ["PO Dates", "Supplier Guide"]
    assert names(client, "POS") == names(client, "point of sale") == ["Upload POS History"]


def test_sops_with_every_word_hide_those_with_only_some(client, folder):
    assert names(client, "planned order") == ["Planned Order Release"]
    assert names(client, "planned zebra") == ["Planned Order Release"]  # none has both


def test_says_what_else_was_searched_and_shows_the_matching_line(client, folder):
    body = search(client, "PO")
    assert body["synonyms"] == ["purchase order", "purchase"]
    assert body["sops"][1]["snippet"] == "Open the Purchase Order form and pick a supplier."
    assert search(client, "purchase order")["synonyms"][0] == "PO"


def test_the_longest_form_wins_and_pos_is_not_po(folder):
    sops.status()  # loads the synonyms
    assert sops._terms("purchase requisition") == ["pr"]
    assert sops._terms("Point of Sale") == sops._terms("POS") == sops._terms("pos") == ["pos"]
    assert sops._terms("Two POs") == ["two", "po"]


def test_synonyms_also_count_for_tickets(folder):
    assert [s.name for s in sops.find("Purchase order dates are wrong")] == ["PO Dates"]
    assert sops.find("Purchase order for a planned laptop") == []  # its "order" is not a planned order


@pytest.mark.parametrize("subject", ["purchase", "Purchase", "PO", "purchase order"])
def test_a_ticket_of_only_a_word_or_two_is_looked_up_like_in_the_library(client, folder, subject):
    assert [s.name for s in sops.find(subject)] == names(client, subject) == ["PO Dates", "Supplier Guide"]


def test_longer_or_generic_tickets_are_not_looked_up(folder):
    make_docx(folder / "Error Report.docx", ["What to do with an error: tell the supplier."])
    assert sops.find("Laptop for our new supplier is broken") == []
    for subject in ("error", "What", "zebra supplier"):
        assert sops.find(subject) == []


def test_changed_synonyms_are_picked_up(client, folder):
    assert names(client, "procurement") == []
    sops.SYNONYMS_FILE.write_text("PO = purchase order, procurement", encoding="utf-8")
    assert names(client, "procurement") == ["PO Dates", "Supplier Guide"]


@pytest.mark.parametrize("q,expected", [
    ("custmer forcast", ["Upload Customer Forecast"]),  # typos
    ("forec", ["Upload Customer Forecast"]),            # still typing
    ("what if", ["What if"]), ("what", ["What if"]),    # common words, by name
    ("supplier", ["Supplier Guide"]), ("zebra", []), ("???", [])])
def test_searches(client, folder, q, expected):
    assert names(client, q) == expected


def test_read_an_sop(client, folder):
    sop = search(client, "supplier guide")["sops"][0]
    body = client.get(f"/api/sops/{sop['id']}").json()
    assert body["name"] == "Supplier Guide" and body["file_name"] == "Supplier Guide.docx"
    assert body["text"] == "First line.\nOpen the Purchase Order form and pick a supplier."
    assert client.get("/api/sops/unknown").status_code == 404
    assert client.get("/api/sops/status").json()["sops"] == 5  # not taken for an SOP's id


def test_switched_off_and_signed_out(client, monkeypatch):
    assert "switched off" in search(client)["note"]
    monkeypatch.setenv("APP_PASSWORD", "pw")
    assert client.get("/api/sops").status_code == 401 and client.get("/api/sops/x").status_code == 401


def test_the_shipped_synonyms_file_is_valid(monkeypatch):
    monkeypatch.setattr(sops, "SYNONYMS_FILE", sops.Path(sops.__file__).resolve().parents[1] / "sop_synonyms.txt")
    sops._load_synonyms()
    assert "purchase order" in sops._synonyms["PO"] and len(sops._synonyms) >= 10
    sops.reset_for_tests()
