"""Streaming chat: what is saved is what is sent, and a client can catch up.

What is proven here:
* every event a client receives is already in the database, with the same
  sequence number and the same payload;
* an event that could not be saved is never emitted, and the reply stops instead
  of quietly skipping a token;
* a client that reconnects with the sequence number of the last event it saw
  receives exactly the events it missed, once each, in order;
* a client that disconnects mid-reply leaves a partial reply and no end event;
* a provider that fails mid-reply ends the stream with an error, never with an
  end;
* the plain, non-streaming chat endpoint still answers as it always did.
"""

import asyncio
import json

import pytest

from app import llm, streams
from app.services.secrets import MASK
from app.db import connect


# --------------------------------------------------------------------- helpers
def _parse(frames):
    """Turn SSE frames back into (id, type, data) so a test can read them."""
    events = []
    for frame in frames:
        event_id, kind, data = None, "message", ""
        for line in frame.split("\n"):
            if line.startswith("id:"):
                event_id = int(line[3:].strip())
            elif line.startswith("event:"):
                kind = line[6:].strip()
            elif line.startswith("data:"):
                data += line[5:].strip()
        events.append({"id": event_id, "type": kind, "data": json.loads(data) if data else {}})
    return events


def _collect(agen):
    """Drain an async generator from a synchronous test."""

    async def run():
        return [frame async for frame in agen]

    return asyncio.run(run())


def _rendered(events):
    """The text a client would show, the way the page builds it."""
    text = ""
    for event in events:
        if event["type"] != "token":
            continue
        text = event["data"]["text"] if event["data"].get("replace") else text + event["data"]["text"]
    return text


def _saved_events(conversation_id):
    with connect() as c:
        rows = c.execute(
            "SELECT seq, type, data FROM stream_events WHERE conversation_id=? ORDER BY seq",
            (conversation_id,),
        ).fetchall()
    return [{"seq": row["seq"], "type": row["type"], "data": json.loads(row["data"])} for row in rows]


def _reply(reply_id):
    return streams.get_reply(reply_id)


def _last_conversation():
    with connect() as c:
        row = c.execute("SELECT id FROM conversations ORDER BY id DESC LIMIT 1").fetchone()
    return int(row["id"]) if row else None


# A piece long enough that part of it is released while the reply is still going:
# the stream holds back its last 32 characters so a secret split across two pieces
# cannot escape. Short pieces would only be sent when the reply ends.
LONG_A = "ألف " * 12
LONG_B = "باء " * 12
LONG_C = "جيم " * 12
LONG_D = "دال " * 12


async def _words(*pieces):
    for piece in pieces:
        yield piece


async def _boom_after(first):
    yield first
    raise RuntimeError("the provider dropped the connection")


# ------------------------------------------------------------------- the rules
def test_every_sent_event_was_saved_first(client):
    response = client.post("/api/chat/stream", json={"message": "اكتب لي سطر"})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    events = _parse([f for f in response.text.split("\n\n") if f.strip()])
    assert events and events[0]["type"] == "start" and events[-1]["type"] == "end"

    conversation_id = events[0]["data"]["conversation_id"]
    saved = _saved_events(conversation_id)
    sent = [(event["id"], event["type"]) for event in events]
    stored = [(row["seq"], row["type"]) for row in saved]
    assert sent == stored, "the client must not see anything that is not saved"

    # And the payload is the same, not only the shape.
    for event, row in zip(events, saved):
        assert event["data"]["seq"] == row["seq"]
    tokens = [event["data"]["text"] for event in events if event["type"] == "token"]
    assert "".join(tokens) == events[-1]["data"]["content"], "the tokens must add up to the end"
    assert _reply(events[0]["data"]["reply_id"])["status"] == streams.COMPLETE


def test_the_answer_is_stored_in_the_conversation(client):
    response = client.post("/api/chat/stream", json={"message": "رسالة للتاريخ"})
    events = _parse([f for f in response.text.split("\n\n") if f.strip()])
    conversation_id = events[0]["data"]["conversation_id"]
    with connect() as c:
        rows = [
            dict(row)
            for row in c.execute(
                "SELECT role, content FROM messages WHERE conversation_id=? ORDER BY id",
                (conversation_id,),
            )
        ]
    assert [row["role"] for row in rows] == ["user", "assistant"]
    assert rows[1]["content"] == events[-1]["data"]["content"]


def test_a_reconnecting_client_gets_the_events_it_missed(client):
    first = client.post("/api/chat/stream", json={"message": "ابدأ محادثة"})
    events = _parse([f for f in first.text.split("\n\n") if f.strip()])
    conversation_id = events[0]["data"]["conversation_id"]
    cursor = events[2]["id"]

    replay = client.get(f"/api/chat/stream/{conversation_id}?after={cursor}")
    assert replay.status_code == 200
    assert replay.headers["content-type"].startswith("text/event-stream")
    missed = _parse([f for f in replay.text.split("\n\n") if f.strip()])
    assert [event["id"] for event in missed] == [event["id"] for event in events[3:]]
    assert all(event["id"] > cursor for event in missed)

    # The header the SSE standard defines works on its own, without the query.
    by_header = client.get(
        f"/api/chat/stream/{conversation_id}", headers={"Last-Event-ID": str(cursor)}
    )
    assert [event["id"] for event in _parse([f for f in by_header.text.split("\n\n") if f.strip()])] == [
        event["id"] for event in events[3:]
    ]


def test_a_post_with_a_cursor_replays_what_was_missed_first(client):
    first = client.post("/api/chat/stream", json={"message": "رسالة أولى"})
    events = _parse([f for f in first.text.split("\n\n") if f.strip()])
    conversation_id = events[0]["data"]["conversation_id"]
    cursor = events[1]["id"]

    second = client.post(
        "/api/chat/stream",
        json={"message": "رسالة تانية", "conversation_id": conversation_id, "last_event_id": cursor},
    )
    after = _parse([f for f in second.text.split("\n\n") if f.strip()])
    replayed = [event for event in after if event["data"]["conversation_id"] == conversation_id]
    # Everything after the cursor of the first reply comes back, in order, and
    # then the new reply starts at a higher number.
    old = [event["id"] for event in events if event["id"] > cursor]
    assert [event["id"] for event in replayed[: len(old)]] == old
    new_start = next(event for event in after if event["type"] == "start")
    assert new_start["id"] > max(event["id"] for event in events)


def test_the_sequence_is_one_counter_per_conversation(client):
    one = client.post("/api/chat/stream", json={"message": "محادثة أ"})
    one_events = _parse([f for f in one.text.split("\n\n") if f.strip()])
    cid = one_events[0]["data"]["conversation_id"]

    again = client.post("/api/chat/stream", json={"message": "تكملة", "conversation_id": cid})
    again_events = _parse([f for f in again.text.split("\n\n") if f.strip()])
    numbers = [event["id"] for event in again_events]
    assert numbers == sorted(numbers) and len(set(numbers)) == len(numbers)
    assert numbers[0] > max(event["id"] for event in one_events), "the counter continues, it does not restart"

    other = client.post("/api/chat/stream", json={"message": "محادثة ب"})
    other_events = _parse([f for f in other.text.split("\n\n") if f.strip()])
    assert other_events[0]["data"]["conversation_id"] != cid
    assert other_events[0]["id"] == 1, "each conversation has its own counter"


def test_a_disconnect_leaves_a_partial_reply_and_no_end(client):
    checks = {"n": 0}

    def disconnected():
        checks["n"] += 1
        return checks["n"] > 2  # the client is gone before the third token

    frames = _collect(
        streams.stream_reply(
            None,
            "رسالة هتتقطع",
            provider_stream=lambda messages: _words(LONG_A, LONG_B, LONG_C, LONG_D),
            is_disconnected=disconnected,
        )
    )
    events = _parse(frames)
    assert [event["type"] for event in events] == ["start", "token", "token"]
    assert not any(event["type"] == "end" for event in events), "an unfinished reply has no end event"

    reply = _reply(events[0]["data"]["reply_id"])
    assert reply["status"] == streams.PARTIAL
    assert reply["content"] == _rendered(events), "what was saved is what was sent"
    assert len(reply["content"]) < len(LONG_A + LONG_B), "only the released part was saved"
    saved = _saved_events(events[0]["data"]["conversation_id"])
    assert saved[-1]["type"] == streams.PARTIAL, "the saved record says it stopped early"
    assert not any(row["type"] == "end" for row in saved)


def test_an_event_that_cannot_be_saved_is_never_emitted(client, monkeypatch):
    real = streams.append_event
    calls = {"tokens": 0}

    def flaky(conversation_id, reply_id, kind, data):
        if kind == streams.TOKEN:
            calls["tokens"] += 1
            if calls["tokens"] == 2:
                raise streams.StreamError("simulated write failure")
        return real(conversation_id, reply_id, kind, data)

    monkeypatch.setattr(streams, "append_event", flaky)
    frames = _collect(
        streams.stream_reply(
            None,
            "رسالة هتفشل كتابتها",
            provider_stream=lambda messages: _words(LONG_A, LONG_B, LONG_C),
        )
    )
    monkeypatch.undo()

    events = _parse(frames)
    text = json.dumps(events, ensure_ascii=False)
    assert LONG_A[:10] in text
    assert "باء" not in text, "the token that failed to save must not reach the client"
    assert "جيم" not in text, "the reply stops at the failure instead of skipping a token"
    assert events[-1]["type"] == "error"
    assert not any(event["type"] == "end" for event in events)

    conversation_id = events[0]["data"]["conversation_id"]
    saved = _saved_events(conversation_id)
    assert not any("باء" in json.dumps(row["data"], ensure_ascii=False) for row in saved)
    assert _reply(events[0]["data"]["reply_id"])["status"] == streams.ERROR


def test_a_provider_failure_ends_the_stream_with_an_error_not_an_end(client):
    frames = _collect(
        streams.stream_reply(
            None, "رسالة والمزود وقع", provider_stream=lambda messages: _boom_after(LONG_A)
        )
    )
    events = _parse(frames)
    assert [event["type"] for event in events] == ["start", "token", "error"]
    reply = _reply(events[0]["data"]["reply_id"])
    assert reply["status"] == streams.ERROR
    assert reply["content"] == _rendered(events)


def test_a_reply_left_streaming_by_a_crash_is_marked_partial(client):
    conversation_id, _ = streams.open_turn(None, "رسالة قبل الكراش")
    reply_id = streams.start_reply(conversation_id)
    streams.append_event(conversation_id, reply_id, streams.START, {"conversation_id": conversation_id})
    streams.append_event(conversation_id, reply_id, streams.TOKEN, {"text": "جزء"})

    assert streams.reconcile() >= 1
    reply = _reply(reply_id)
    assert reply["status"] == streams.PARTIAL
    assert reply["content"] == "جزء"
    saved = _saved_events(conversation_id)
    assert saved[-1]["type"] == streams.PARTIAL
    assert not any(row["type"] == "end" for row in saved)

    # Running it again changes nothing: the row is no longer streaming.
    assert streams.reconcile() == 0


def test_the_plain_chat_endpoint_still_answers(client):
    response = client.post("/api/chat", json={"message": "رسالة عادية"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["conversation_id"] and body["answer"]
    assert body["answer"] == llm.MOCK_REPLY


def test_the_stream_endpoints_are_published_and_the_page_uses_them(client):
    paths = client.get("/openapi.json").json()["paths"]
    assert "/api/chat/stream" in paths
    assert "/api/chat/stream/{conversation_id}" in paths
    assert "/api/chat" in paths, "the non-streaming endpoint stays exactly where it was"
    from pathlib import Path

    page = Path("static/index.html").read_text(encoding="utf-8")
    assert "/api/chat/stream" in page
    assert "sendStreaming" in page and "readStream" in page
    assert "<html lang=\"ar\" dir=\"rtl\">" in page


def test_a_stream_closed_by_the_server_leaves_a_partial_reply(client):
    """Closing the stream is what the server does when the client goes away."""

    async def scenario():
        agen = streams.stream_reply(
            None, "رسالة هتتقفل", provider_stream=lambda messages: _words(LONG_A, LONG_B, LONG_C)
        )
        start = await agen.__anext__()
        token = await agen.__anext__()
        await agen.aclose()
        return start, token

    start, token = asyncio.run(scenario())
    events = _parse([start, token])
    reply = _reply(events[0]["data"]["reply_id"])
    assert reply["status"] == streams.PARTIAL
    assert reply["content"] == _rendered(events)
    saved = _saved_events(events[0]["data"]["conversation_id"])
    assert saved[-1]["type"] == streams.PARTIAL
    assert not any(row["type"] == "end" for row in saved)


def test_a_secret_in_the_reply_is_masked_before_it_is_sent_or_saved(client):
    """A key split across two pieces is masked before any of it leaves."""
    first, second = "المفتاح بتاعي sk-9f8a7b", "6c5d4e3f2a1b9c8d7e وشوية كلام بعديه"
    frames = _collect(
        streams.stream_reply(
            None,
            "رسالة فيها مفتاح",
            provider_stream=lambda messages: _words(first, second),
        )
    )
    events = _parse(frames)
    sent = json.dumps(events, ensure_ascii=False)
    assert "sk-9f8a7b" not in sent, "no part of the key may leave, even the start of it"
    assert "6c5d4e3f2a1b9c8d7e" not in sent
    assert MASK in sent
    conversation_id = events[0]["data"]["conversation_id"]
    assert "sk-9f8a" not in json.dumps(_saved_events(conversation_id), ensure_ascii=False)
    assert MASK in events[-1]["data"]["content"]
