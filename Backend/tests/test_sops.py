"""The SOP library, against small documents made here (never the real SOP folder)."""
import zipfile
from io import BytesIO

import pytest
from openpyxl import load_workbook

from app import sops
from conftest import make_xlsx
from test_ai import ANALYSIS
from test_ai_gemini import gemini_response, use_fake_gemini

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
STRICT = "http://purl.oclc.org/ooxml/wordprocessingml/main"
TICKET = {"row": 2, "id": "T-1", "subject": "Customer forecast upload failed",
          "description": "The Measures.csv load ended in a warning."}
FORECAST = "Upload Customer Forecast"


def make_docx(path, paragraphs, namespace=W, extra=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", f'<w:document xmlns:w="{namespace}" xmlns:mc="urn:mc"><w:body>{body}{extra}'
                                        "</w:body></w:document>")


@pytest.fixture
def folder(tmp_path, monkeypatch):
    steps = ["Prepare the Measures.csv file for the customer forecast.", "Run Load Planning Data from Flat File."]
    make_docx(tmp_path / "Demand" / f"{FORECAST}.docx", steps)
    make_docx(tmp_path / "Demand" / f"{FORECAST} - Copy.docx", steps)
    make_docx(tmp_path / "Supply" / "Review Resource Plan.docx", ["Open the resource plan and check capacity."])
    make_docx(tmp_path / "Supply" / "Manage Condition.docx", ["Construct a condition by buyer."])
    (tmp_path / "broken.docx").write_bytes(b"not a zip")
    (tmp_path / "~$open.docx").write_bytes(b"lock")
    (tmp_path / "Measures.csv").write_text("customer,forecast")
    monkeypatch.setenv("SOP_DIR", str(tmp_path))
    monkeypatch.setattr(sops, "REFRESH_SECONDS", 0)
    return tmp_path


def analyze(client, ticket=TICKET, **extra):
    r = client.post("/api/ai/analyze", json={"ticket": ticket, **extra})
    assert r.status_code == 200, r.text
    return r.json()


def test_reads_the_folder_and_reports_unreadable_files(client, folder):
    assert client.get("/api/sops/status").json() == {
        "available": True, "sops": 3, "unreadable": ["broken.docx"], "sent_to_ai": False,
        "semantic": False, "semantic_note": "Semantic search is switched off (SOP_SEMANTIC).",
        "pictures": None, "pictures_note": None, "database": None, "source": "folder", "source_note": None,
        "reason": None}


def test_matching_sop_is_found_and_the_copy_is_left_out(folder):
    found = sops.find("Customer forecast upload failed")
    assert [s.name for s in found] == [FORECAST] and "Load Planning Data" in found[0].text


def test_unrelated_text_and_single_chance_words_match_nothing(folder):
    assert sops.find("Printer is jammed again") == []
    assert sops.find("Printer jammed, need a new plan") == []
    assert sops.find("") == []


def test_words_shared_only_with_the_text_or_generic_words_match_nothing(folder):
    make_docx(folder / "PO Dates.docx", ["Oracle error: export the PO lines, supplier and warehouse orders."])
    make_docx(folder / "Oracle Error Report.docx", ["Generic title."])
    assert sops.find("Problem with PO Extract\nOracle error on export of the PO lines to the supplier") == []
    assert [s.name for s in sops.find("PO dates are wrong")] == ["PO Dates"]


def test_a_one_word_title_must_be_in_the_subject(folder):
    make_docx(folder / "Using Notes and ImportExport.docx", ["Add a note to a plan."])
    assert [s.name for s in sops.find("Cannot import notes")] == ["Using Notes and ImportExport"]
    assert sops.find("Printer jammed\nPlease note that it is urgent") == []


@pytest.mark.parametrize("subject", ["What if", "what if?", "Need help with What-If analysis"])
def test_a_title_of_only_common_words_is_found_by_name(folder, subject):
    make_docx(folder / "12 What if.docx", ["Simulate a change to the plan."])
    assert [s.name for s in sops.find(subject)] == ["12 What if"]
    assert sops.find("Printer jammed\nWhat if it happens again?") == []


@pytest.mark.parametrize("a,b,expected", [
    ("forcast", "forecast", True), ("saftey", "safety", True), ("forecasst", "forecast", True),
    ("forecust", "forecast", True), ("forecast", "forecast", False), ("frcst", "forecast", False),
    ("stock", "clock", False), ("stuck", "stock", False), ("", "a", False)])
def test_one_typo(a, b, expected):
    assert sops._one_typo(a, b) is expected and sops._one_typo(b, a) is expected


def test_typos_in_the_ticket_or_the_file_name_are_forgiven(folder):
    make_docx(folder / "Saftey Stock load.docx", ["Load the levels."])
    make_docx(folder / "What if.docx", ["Simulate a change."])
    assert [s.name for s in sops.find("Custmer forcast uplaod failed")] == [FORECAST]
    assert [s.name for s in sops.find("Safety stock levels are wrong")] == ["Saftey Stock load"]
    assert [s.name for s in sops.find("Waht if")] == ["What if"]
    for subject in ("Waht", "What", "What is my password?", "Want if"):
        assert sops.find(subject) == []


def test_two_real_words_are_not_taken_for_typos(folder):
    make_docx(folder / "Trail Order.docx", ["Keep a trail of each order. A trial order is different."])
    assert sops.find("Trial order for a laptop") == []
    make_docx(folder / "Safety Stock Load.docx", ["Load the levels."])
    assert sops.find("Load is stuck") == []


def test_an_sop_whose_title_fits_much_better_wins(folder):
    make_docx(folder / "Upload Logility Forecast.docx", ["Upload the customer forecast file from Logility."])
    assert [s.name for s in sops.find("Customer forecast upload failed")] == [FORECAST]
    assert sops.find("Logility forecast upload")[0].name == "Upload Logility Forecast"


def test_new_changed_and_removed_files_are_picked_up(folder):
    make_docx(folder / "Safety Stock Load.docx", ["Load safety stock levels."])
    assert [s.name for s in sops.find("safety stock wrong")] == ["Safety Stock Load"]
    (folder / "Safety Stock Load.docx").unlink()
    assert sops.find("safety stock wrong") == []


def test_word_variants_and_text_boxes(tmp_path):
    make_docx(tmp_path / "strict.docx", ["Enter the NPI dates"], namespace=STRICT)
    assert sops._read(tmp_path / "strict.docx") == "Enter the NPI dates"
    box = "<w:txbxContent><w:p><w:r><w:t>Box text</w:t></w:r></w:p></w:txbxContent>"
    make_docx(tmp_path / "box.docx", [], extra="<w:p><w:r><mc:AlternateContent>"
              f"<mc:Choice>{box}</mc:Choice><mc:Fallback>{box}</mc:Fallback></mc:AlternateContent></w:r></w:p>")
    assert sops._read(tmp_path / "box.docx") == "Box text"


def test_excel_and_powerpoint(tmp_path):
    (tmp_path / "a.xlsx").write_bytes(make_xlsx([["Topic", "Owner"], ["Pegging", None]]))
    assert sops._read(tmp_path / "a.xlsx") == "Topic | Owner\nPegging"
    with zipfile.ZipFile(tmp_path / "b.pptx", "w") as z:
        for n in (10, 2):
            z.writestr(f"ppt/slides/slide{n}.xml", f'<s xmlns:a="urn:a"><a:p><a:r><a:t>Slide {n}</a:t></a:r></a:p></s>')
    assert sops._read(tmp_path / "b.pptx") == "Slide 2\nSlide 10"


def test_long_sop_sends_only_its_best_parts(folder):
    filler = [f"General remark {i} on office etiquette and parking." for i in range(400)]
    make_docx(folder / "Zebra Scanner.docx", filler + ["Reset the zebra scanner by holding the trigger."] + filler)
    found = sops.find("zebra scanner reset")
    assert found[0].name == "Zebra Scanner" and "holding the trigger" in found[0].text
    assert len(found[0].text) <= sops.MAX_SOP_CHARS + 100


def test_same_name_in_two_folders_can_be_told_apart(folder):
    make_docx(folder / "Supply" / f"{FORECAST}.docx", ["Supply side customer forecast upload."])
    names = {s.name for s in sops.find("customer forecast upload")}
    assert names == {f"{FORECAST} (Demand, docx)", f"{FORECAST} (Supply, docx)"}


@pytest.mark.parametrize("setting", [None, "", "false", "ture"])
def test_by_default_sops_are_listed_but_never_sent(client, folder, monkeypatch, setting):
    if setting is not None:
        monkeypatch.setenv("SOP_SEND_TO_AI", setting)
    fake = use_fake_gemini(monkeypatch, gemini_response(parsed=ANALYSIS.model_copy(update={"sops_used": [FORECAST]})))
    body = analyze(client)
    assert [s["name"] for s in body["sops"]] == [FORECAST]
    assert body["sops_sent"] is False and body["analysis"]["sops_used"] == []

    fake.response = gemini_response(text="An answer.")
    r = client.post("/api/ai/chat", json={"ticket": TICKET, "analysis": ANALYSIS.model_dump() | {"sops_used": [FORECAST]},
                                          "messages": [{"role": "user", "content": "customer forecast upload?"}]})
    assert r.status_code == 200, r.text
    assert len(fake.calls) == 2
    for call in fake.calls:
        assert "Load Planning Data" not in str(call) and "<name>" not in str(call)


def test_the_ai_gets_the_sop_and_only_real_names_are_kept(client, folder, monkeypatch):
    monkeypatch.setenv("SOP_SEND_TO_AI", "true")
    fake = use_fake_gemini(monkeypatch, gemini_response(parsed=ANALYSIS.model_copy(update={
        "sops_used": [FORECAST.lower(), "Invented SOP"]})))
    body = analyze(client)
    prompt = fake.calls[0]["contents"]
    assert f"<name>{FORECAST}</name>" in prompt and "Load Planning Data from Flat File" in prompt
    assert "Construct a condition" not in prompt
    assert body["analysis"]["sops_used"] == [FORECAST] and body["sops_note"] is None and body["sops_sent"] is True
    assert body["sops"][0]["file_name"] == f"{FORECAST}.docx" and "text" not in body["sops"][0]


def test_chat_gets_the_cited_sop_even_when_the_question_does_not_match_it(client, folder, monkeypatch):
    monkeypatch.setenv("SOP_SEND_TO_AI", "true")
    fake = use_fake_gemini(monkeypatch, gemini_response(text="Open Scheduled Processes."))
    r = client.post("/api/ai/chat", json={
        "ticket": {"row": 2, "id": "T-1", "subject": "See screenshot"},
        "analysis": ANALYSIS.model_dump() | {"sops_used": [FORECAST]},
        "messages": [{"role": "user", "content": "Where is step two?"}]})
    assert r.status_code == 200, r.text
    assert "Load Planning Data from Flat File" in str(fake.calls[0]["contents"])


def test_switched_off_and_missing_folder(client, monkeypatch, tmp_path):
    monkeypatch.setenv("AI_PROVIDER", "demo")
    body = analyze(client)
    assert body["sops"] == [] and body["sops_note"] is None
    monkeypatch.setenv("SOP_DIR", str(tmp_path / "gone"))
    body = analyze(client)
    assert body["sops"] == [] and "not found" in body["sops_note"] and body["analysis"]["resolution_steps"]


def test_download_only_serves_indexed_files(client, folder, monkeypatch):
    sop = sops.find("customer forecast upload")[0]
    r = client.get(f"/api/sops/{sop.id}/download")
    assert r.status_code == 200 and r.content == (folder / "Demand" / f"{FORECAST}.docx").read_bytes()
    assert client.get("/api/sops/Measures.csv/download").status_code == 404
    assert client.get("/api/sops/..%5C..%5C.env/download").status_code == 404
    monkeypatch.setenv("APP_PASSWORD", "pw")
    assert client.get(f"/api/sops/{sop.id}/download").status_code == 401


def test_export_lists_sops_the_ai_has_not_read_as_possible_matches(client, folder, monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "demo")
    r = client.post("/api/excel/export", json={"items": [{"ticket": TICKET, "result": analyze(client)}]})
    ws = load_workbook(BytesIO(r.content))["AI solutions"]
    header = [c.value for c in ws[1]]
    assert ws.cell(row=2, column=header.index("SOPs") + 1).value == \
        f"Possible matches (not read by the AI):\n- {FORECAST}"


def test_export_lists_the_sops_used(client):
    result = {"ticket_id": "T-1", "row": 2, "source": "gemini", "model": "m",
              "analysis": ANALYSIS.model_dump() | {"sops_used": [FORECAST]}}
    r = client.post("/api/excel/export", json={"items": [{"ticket": TICKET, "result": result}]})
    ws = load_workbook(BytesIO(r.content))["AI solutions"]
    header = [c.value for c in ws[1]]
    assert ws.cell(row=2, column=header.index("SOPs") + 1).value == f"- {FORECAST}"
