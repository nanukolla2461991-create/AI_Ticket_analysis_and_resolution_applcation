"""Typed tickets with screenshots: checks, and how the images reach Claude, Gemini and demo mode."""
import base64

import pytest

from app import ai
from test_ai import ANALYSIS, ok_response, use_fake_claude
from test_ai_gemini import gemini_response, use_fake_gemini
from test_components import rca  # noqa: F401  (fixture: a fake component library)

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64).decode()
SHOT = {"name": "error.png", "media_type": "image/png", "data": PNG}


def ticket(**fields):
    return {"row": 1, "id": "M-0001", "subject": "", "description": "", "images": [SHOT]} | fields


def analyze(client, t):
    return client.post("/api/ai/analyze", json={"ticket": t})


def test_claude_gets_the_screenshot_before_the_text(client, monkeypatch):
    fake = use_fake_claude(monkeypatch, ok_response())
    r = analyze(client, ticket(subject="PO print fails"))
    assert r.status_code == 200, r.text

    content = fake.calls[0]["messages"][0]["content"]
    assert content[0] == {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": PNG}}
    assert content[1]["type"] == "text"
    assert "<screenshots>1 screenshot attached above, in order: error.png</screenshots>" in content[1]["text"]
    assert "<subject>PO print fails</subject>" in content[1]["text"]


def test_real_sdk_sends_the_image_block(client, monkeypatch):
    """The actual anthropic SDK against a mock HTTP transport (no network, no key)."""
    import json

    import anthropic
    import httpx2 as httpx

    sent = {}

    def handler(request):
        sent["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [{"type": "text", "text": ANALYSIS.model_dump_json()}],
            "stop_reason": "end_turn", "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1},
        })

    real = anthropic.AsyncAnthropic(api_key="k", http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    monkeypatch.setenv("AI_MODE", "claude")
    monkeypatch.setattr(ai, "_get_client", lambda: real)
    assert analyze(client, ticket()).status_code == 200
    block = sent["body"]["messages"][0]["content"][0]
    assert block == {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": PNG}}


def test_text_only_tickets_still_send_plain_text(client, monkeypatch):
    fake = use_fake_claude(monkeypatch, ok_response())
    analyze(client, ticket(subject="PO print fails", images=[]))
    assert isinstance(fake.calls[0]["messages"][0]["content"], str)


def test_gemini_gets_the_screenshot_as_an_image_part(client, monkeypatch):
    fake = use_fake_gemini(monkeypatch, gemini_response())
    assert analyze(client, ticket()).status_code == 200

    contents = fake.calls[0]["contents"]
    image, text = contents
    assert image.inline_data.mime_type == "image/png" and image.inline_data.data == base64.b64decode(PNG)
    assert "<screenshots>1 screenshot" in text


def test_demo_mode_says_it_cannot_read_screenshots(client, monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "demo")
    body = analyze(client, ticket(subject="Something odd")).json()
    assert "demo mode cannot read them" in body["analysis"]["summary"]


def test_screenshot_only_ticket_searches_components_with_what_the_ai_read(client, monkeypatch, rca):  # noqa: F811
    fake = use_fake_claude(monkeypatch, ok_response())
    body = analyze(client, ticket()).json()

    assert rca.searches and rca.searches[0]["q"].startswith(ANALYSIS.category)
    assert ANALYSIS.summary in rca.searches[0]["q"]
    assert len(fake.calls) == 2  # read the screenshot, then judge the matches
    second = fake.calls[1]["messages"][0]["content"]
    assert second[0]["type"] == "image" and "<reusable_components>" in second[1]["text"]
    assert body["components"]


def test_screenshot_only_ticket_without_matches_needs_one_call(client, monkeypatch):
    fake = use_fake_claude(monkeypatch, ok_response())  # COMPONENTS_URL is empty in tests: no library
    body = analyze(client, ticket()).json()
    assert len(fake.calls) == 1 and body["components"] == [] and "switched off" in body["components_note"]


@pytest.mark.parametrize("images,status,message", [
    ([SHOT] * 6, 400, "at most 5"),
    ([SHOT | {"media_type": "application/pdf"}], 400, "not a PNG"),
    ([SHOT | {"data": "not base64!"}], 400, "could not be read"),
    ([SHOT | {"data": ""}], 400, "is empty"),
    ([SHOT | {"data": base64.b64encode(b"x" * (ai.MAX_IMAGE_BYTES + 1)).decode()}], 413, "larger than"),
])
def test_bad_screenshots_are_rejected_with_a_plain_message(client, monkeypatch, images, status, message):
    fake = use_fake_claude(monkeypatch, ok_response())
    r = analyze(client, ticket(images=images))
    assert r.status_code == status and message in r.json()["detail"]
    assert fake.calls == []


def test_ticket_with_nothing_at_all_is_rejected(client):
    r = analyze(client, ticket(images=[]))
    assert r.status_code == 400 and "screenshot" in r.json()["detail"]
