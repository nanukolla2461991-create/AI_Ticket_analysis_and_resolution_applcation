"""The follow-up chat about a ticket, and updating the solution from it."""
import json
from types import SimpleNamespace

import pytest

from app import ai
from test_ai import ANALYSIS, TICKET, FakeMessages, ok_response
from test_ai_gemini import gemini_response, use_fake_gemini
from test_screenshots import PNG, SHOT

QUESTION = {"role": "user", "content": "Where do I find the request log for step 1?"}


class FakeChatMessages(FakeMessages):
    """Also answers messages.create (plain-text chat replies)."""

    def __init__(self, reply="Open View > Requests and search by request ID.", stop="end_turn", **kw):
        super().__init__(**kw)
        self.reply, self.stop = reply, stop

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        content = [SimpleNamespace(type="fallback"), SimpleNamespace(type="text", text=self.reply)]
        return SimpleNamespace(stop_reason=self.stop, content=content, model="claude-opus-5-5")


def use_fake(monkeypatch, **kw) -> FakeChatMessages:
    monkeypatch.setenv("AI_MODE", "claude")
    fake = FakeChatMessages(**kw)
    monkeypatch.setattr(ai, "_get_client", lambda: SimpleNamespace(beta=SimpleNamespace(messages=fake)))
    return fake


def chat(client, messages, ticket=TICKET, analysis=ANALYSIS):
    return client.post("/api/ai/chat", json={"ticket": ticket, "analysis": json.loads(analysis.model_dump_json()),
                                             "components": [], "messages": messages})


def test_chat_answers_with_the_ticket_and_earlier_solution_in_view(client, monkeypatch):
    fake = use_fake(monkeypatch)
    r = chat(client, [QUESTION])
    assert r.status_code == 200, r.text
    assert r.json() == {"reply": "Open View > Requests and search by request ID.", "source": "claude",
                        "model": "claude-opus-5-5"}

    call = fake.calls[0]
    assert call["system"] == ai.SYSTEM_PROMPT + ai.CHAT_PROMPT and call["fallbacks"] == "default"
    assert "output_format" not in call
    (first,) = call["messages"]  # the context and the question are one user turn
    assert first["role"] == "user"
    assert "PO#384190" in first["content"] and "<earlier_analysis>" in first["content"]
    assert "1. Check the request log." in first["content"] and QUESTION["content"] in first["content"]


def test_the_chat_is_told_to_write_queries_itself(client, monkeypatch):
    fake = use_fake(monkeypatch, reply="Run this:\n```sql\nselect 1\n  from dual\n```")
    r = chat(client, [{"role": "user", "content": "Provide the query to get the details"}])
    assert r.json()["reply"].endswith("```sql\nselect 1\n  from dual\n```")  # passed on as it is
    system = fake.calls[0]["system"]
    assert "asks for a query" in system and "read-only SELECT" in system and "instead of writing one" in system


def test_chat_history_keeps_its_turns_and_screenshots(client, monkeypatch):
    fake = use_fake(monkeypatch)
    messages = [QUESTION, {"role": "assistant", "content": "Use View > Requests."},
                {"role": "user", "content": "This is what I see.", "images": [SHOT]}]
    assert chat(client, messages).status_code == 200

    sent = fake.calls[0]["messages"]
    assert [m["role"] for m in sent] == ["user", "assistant", "user"]
    assert sent[1]["content"] == "Use View > Requests."
    assert sent[2]["content"][0] == {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": PNG}}
    assert sent[2]["content"][1] == {"type": "text", "text": "This is what I see."}


def test_real_sdk_chat_request(client, monkeypatch):
    """The actual anthropic SDK against a mock HTTP transport (no network, no key)."""
    import anthropic
    import httpx2 as httpx

    sent = {}

    def handler(request):
        sent["headers"], sent["body"] = request.headers, json.loads(request.content)
        return httpx.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [{"type": "text", "text": "Use View > Requests."}],
            "stop_reason": "end_turn", "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1},
        })

    real = anthropic.AsyncAnthropic(api_key="k", http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    monkeypatch.setenv("AI_MODE", "claude")
    monkeypatch.setattr(ai, "_get_client", lambda: real)
    r = chat(client, [QUESTION, {"role": "assistant", "content": "Which step?"}, {"role": "user", "content": "2"}])
    assert r.status_code == 200, r.text
    assert r.json()["reply"] == "Use View > Requests."
    body = sent["body"]
    assert "server-side-fallback-2026-07-01" in sent["headers"]["anthropic-beta"]
    assert body["fallbacks"] == "default" and body["model"] == ai.MODEL and "output_config" not in body
    assert [m["role"] for m in body["messages"]] == ["user", "assistant", "user"]


def test_a_cut_off_chat_answer_says_so(client, monkeypatch):
    use_fake(monkeypatch, stop="max_tokens")
    assert "cut off" in chat(client, [QUESTION]).json()["reply"]


@pytest.mark.parametrize("kw,status,message", [
    ({"stop": "refusal"}, 422, "declined"),
    ({"reply": "  "}, 502, "empty answer"),
])
def test_unusable_chat_answers(client, monkeypatch, kw, status, message):
    use_fake(monkeypatch, **kw)
    r = chat(client, [QUESTION])
    assert r.status_code == status and message in r.json()["detail"]


@pytest.mark.parametrize("messages,message", [
    ([QUESTION, {"role": "assistant", "content": "Answer."}], "end with your message"),
    ([{"role": "user", "content": "  "}], "empty"),
    ([{"role": "user", "content": "", "images": [SHOT] * 6}], "at most 5 screenshots to one message"),
    ([{"role": "user", "content": "x", "images": [SHOT] * 5}, {"role": "assistant", "content": "y"},
      {"role": "user", "content": "z", "images": [SHOT] * 5}, ], None),  # 10 in all is fine
    ([{"role": "user", "content": "x", "images": [SHOT] * 5}, {"role": "assistant", "content": "y"},
      {"role": "user", "content": "z", "images": [SHOT] * 5}, {"role": "assistant", "content": "y"},
      {"role": "user", "content": "z", "images": [SHOT]}], "at most 10 screenshots in all"),
])
def test_chat_checks(client, monkeypatch, messages, message):
    fake = use_fake(monkeypatch)
    r = chat(client, messages)
    if message is None:
        assert r.status_code == 200
    else:
        assert r.status_code == 400 and message in r.json()["detail"] and fake.calls == []


def test_screenshots_too_large_together_are_rejected(client, monkeypatch):
    import base64

    from app import main
    use_fake(monkeypatch)
    monkeypatch.setattr(main, "MAX_TOTAL_IMAGE_BYTES", 100)
    big = SHOT | {"data": base64.b64encode(b"x" * 60).decode()}
    r = chat(client, [{"role": "user", "content": "see", "images": [big, big]}])
    assert r.status_code == 413 and "too large together" in r.json()["detail"]


def test_chat_in_demo_mode(client, monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "demo")
    body = chat(client, [QUESTION]).json()
    assert body["source"] == "demo" and "Demo mode" in body["reply"]


def test_chat_with_gemini_alternates_roles(client, monkeypatch):
    fake = use_fake_gemini(monkeypatch, gemini_response(parsed=None, text="Use View > Requests."))
    messages = [QUESTION, {"role": "assistant", "content": "Which step?"},
                {"role": "user", "content": "Step 2.", "images": [SHOT]}]
    body = chat(client, messages).json()
    assert body["reply"] == "Use View > Requests." and body["source"] == "gemini"

    call = fake.calls[0]
    assert call["config"].system_instruction == ai.SYSTEM_PROMPT + ai.CHAT_PROMPT
    assert call["config"].response_schema is None
    contents = call["contents"]
    assert [c.role for c in contents] == ["user", "model", "user"]
    assert "<earlier_analysis>" in contents[0].parts[0].text and QUESTION["content"] in contents[0].parts[0].text
    assert contents[2].parts[0].inline_data.mime_type == "image/png" and contents[2].parts[1].text == "Step 2."


def test_update_solution_from_the_chat(client, monkeypatch):
    fake = use_fake(monkeypatch, response=ok_response())
    conversation = [QUESTION, {"role": "assistant", "content": "What is the error?"},
                    {"role": "user", "content": "ORA-01403 no data found", "images": [SHOT]}]
    r = client.post("/api/ai/analyze", json={"ticket": TICKET, "conversation": conversation})
    assert r.status_code == 200, r.text

    (message,) = fake.calls[0]["messages"]
    image, text = message["content"]
    assert image["type"] == "image" and text["type"] == "text"
    prompt = text["text"]
    assert "<follow_up_conversation>" in prompt and "Analyst: ORA-01403 no data found" in prompt
    assert "You: What is the error?" in prompt and "[Analyst attached: error.png]" in prompt
    assert "updated analysis" in prompt and fake.calls[0]["output_format"] is not None


def test_analyse_without_a_conversation_is_unchanged(client, monkeypatch):
    fake = use_fake(monkeypatch, response=ok_response())
    client.post("/api/ai/analyze", json={"ticket": TICKET})
    assert "<follow_up_conversation>" not in fake.calls[0]["messages"][0]["content"]
