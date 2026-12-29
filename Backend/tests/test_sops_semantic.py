"""Semantic SOP search: the rules with a fake model, and the real model when it is installed."""
import pytest

from app import embeddings, sops
from test_sops import make_docx

np = pytest.importorskip("numpy")

# The fake model: each text becomes a point in a space with one direction per subject.
SUBJECTS = {"capacity": 0, "overbooked": 0, "note": 1, "remark": 1, "forecast": 2, "printer": 3}


class FakeModel:
    def __init__(self):
        self.texts, self.error = [], None

    def embed(self, texts):
        if self.error:
            raise self.error
        self.texts += texts
        rows = np.full((len(texts), 5), 0.01)
        for row, text in zip(rows, texts):
            for word, direction in SUBJECTS.items():
                if word in text.lower():
                    row[direction] = 1
            if not row.max() > 0.5:
                row[4] = 1  # about something else
        return rows / np.linalg.norm(rows, axis=1, keepdims=True)


@pytest.fixture
def model(monkeypatch):
    fake = FakeModel()
    monkeypatch.setattr(embeddings, "embed", fake.embed)
    monkeypatch.setenv("SOP_SEMANTIC", "true")
    return fake


@pytest.fixture
def folder(tmp_path, monkeypatch):
    make_docx(tmp_path / "Resource Plan.docx", ["Check the capacity of each machine."])
    make_docx(tmp_path / "Planner Comments.docx", ["Add a note for others."])
    make_docx(tmp_path / "Upload Customer Forecast.docx", ["Load the file."])
    monkeypatch.setenv("SOP_DIR", str(tmp_path))
    monkeypatch.setattr(sops, "REFRESH_SECONDS", 0)
    return tmp_path


def names(query):
    return [s.name for s in sops.find(query)]


def test_finds_an_sop_by_meaning_when_no_words_match(folder, model):
    assert names("Machine is overbooked") == ["Resource Plan"]
    assert sops.status()["semantic"] is True and sops.status()["semantic_note"] is None


def test_nothing_is_listed_when_nothing_is_close(folder, model):
    assert names("Printer jammed") == []
    assert names("") == []


def test_keyword_matches_come_first_and_an_sop_is_listed_once(folder, model):
    assert names("Customer forecast upload failed") == ["Upload Customer Forecast"]
    assert names("Customer forecast upload: overbooked") == ["Upload Customer Forecast", "Resource Plan"]


def test_only_changed_files_are_embedded_again(folder, model):
    sops.find("overbooked")
    model.texts.clear()
    make_docx(folder / "New Thing.docx", ["A remark."])
    sops.find("overbooked")
    assert [t for t in model.texts if "Resource Plan" in t] == [] and any("New Thing" in t for t in model.texts)


@pytest.mark.parametrize("error", [embeddings.Unavailable("The model is not installed."), RuntimeError("boom")])
def test_keyword_search_still_works_when_the_model_fails(folder, model, error):
    model.error = error
    assert names("Customer forecast upload failed") == ["Upload Customer Forecast"]
    assert names("Machine is overbooked") == []
    status = sops.status()
    assert status["available"] is True and status["semantic"] is False and status["semantic_note"]


def test_a_failure_during_a_search_keeps_the_keyword_matches(folder, model):
    sops.find("overbooked")
    model.error = RuntimeError("boom")
    assert names("Customer forecast upload failed") == ["Upload Customer Forecast"]


def test_missing_model_files(monkeypatch, tmp_path):
    monkeypatch.setenv("SOP_MODEL_DIR", str(tmp_path))
    monkeypatch.setattr(embeddings, "_loaded", None)
    with pytest.raises(embeddings.Unavailable, match="not installed"):
        embeddings.embed(["x"])


@pytest.mark.skipif(not (embeddings.DEFAULT_DIR / "model.onnx").is_file(), reason="the model is not installed")
def test_the_real_model_puts_close_meanings_together():
    pytest.importorskip("onnxruntime")
    order, by_hand, laptop = embeddings.embed(["Manual planned order creation", "Raise a planned order by hand", "Laptop is slow"])
    assert order @ order == pytest.approx(1, abs=1e-4)
    assert order @ by_hand > sops.MIN_SIMILARITY > order @ laptop
