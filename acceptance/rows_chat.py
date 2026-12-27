"""Acceptance rows 1-7: the chat itself, streaming, history and memory."""

from __future__ import annotations

import json

from .harness import MOCK_REPLY, Row, Stack, clip


def _chat_bodies(calls: list[dict]) -> list[dict]:
    """The chat payloads the application sent to the engine, parsed."""
    bodies = []
    for call in calls:
        if not call["path"].endswith("/api/chat"):
            continue
        try:
            bodies.append(json.loads(call["body"]))
        except ValueError:
            bodies.append({})
    return bodies


def _prompt_text(payload: dict) -> str:
    return "\n".join(str(item.get("content", "")) for item in payload.get("messages", []))


def r01_plain_chat(st: Stack, row: Row) -> None:
    """A plain turn, answered by the real model and not by the built-in mock."""
    before = len(st.proxy_records())
    status, body = st.post(
        row, "/api/chat", {"message": "What is the capital of France? Answer in one sentence."}
    )
    calls = _chat_bodies(st.records_since(before))
    answer = (body or {}).get("answer", "") if isinstance(body, dict) else ""
    checks = [
        row.ok(status == 200, f"HTTP {status}"),
        row.ok(bool(calls), f"{len(calls)} chat request(s) reached the engine through the proxy"),
        row.ok("paris" in answer.lower(), f"the answer names Paris: {clip(answer, 200)}"),
        row.ok((body or {}).get("provider") == "ollama", f"provider reported as {(body or {}).get('provider')}"),
        row.ok((body or {}).get("model") == st.model, f"model reported as {(body or {}).get('model')}"),
        row.ok(answer.strip() != MOCK_REPLY, "the answer is not the built-in mock sentence"),
    ]
    if not all(checks):
        row.fail("the plain chat turn did not behave as claimed")
    row.finish(all(checks))


def r02_stream_incremental(st: Stack, row: Row) -> None:
    """Tokens arrive one piece at a time and the stream ends cleanly.

    A short reply is measured too, because the app withholds the last 32
    characters of a reply (HOLD_CHARS in app/streams.py) so a credential split
    across two pieces can still be masked. The consequence is that a reply
    shorter than that window leaves as a single token event, and the note says so
    instead of hiding it.
    """
    short = st.stream_post(row, "/api/chat/stream", {"message": "Name four colours, one per line."})
    summary = st.stream_post(
        row,
        "/api/chat/stream",
        {"message": "Count from 1 to 30, one number per line, with no other words."},
    )
    tokens = [f for f in summary["frames"] if f["event"] == "token"]
    end = summary["end"] or {}
    checks = [
        row.ok(summary["status"] == 200, f"HTTP {summary['status']}"),
        row.ok(len(tokens) >= 3, f"{len(tokens)} token events arrived (a buffered reply would be one)"),
        row.ok(bool(end), "the stream ended with an end event"),
        row.ok(summary["error"] is None, f"no error event ({summary['error']})"),
        row.ok(summary["text"] == end.get("content", ""), "the token text adds up to the end event's content"),
        row.ok(end.get("provider") == "ollama", f"the end event names the provider: {end.get('provider')}"),
        row.ok(bool(summary["text"].strip()), "the reply is not empty"),
    ]
    row.notes.append(f"first token after {summary['first_token_ms']} ms, whole reply in {summary['total_ms']} ms")
    row.notes.append(f"reply: {clip(summary['text'], 300)}")
    short_tokens = [f for f in short["frames"] if f["event"] == "token"]
    row.notes.append(
        f"observation: a {len(short['text'])}-character reply arrived as {len(short_tokens)} token "
        f"event(s) — replies shorter than the 32-character hold window are sent in one piece"
    )
    if not all(checks):
        row.fail("the stream did not arrive incrementally or did not end cleanly")
    row.finish(all(checks))
    st._last_stream = summary  # handed to the reload row below


def r03_reply_survives_reload(st: Stack, row: Row) -> None:
    """A reload shows the whole reply, and the provider survives the reload."""
    summary = getattr(st, "_last_stream", None)
    if summary is None:
        row.notes.append("no streamed reply from the previous row to reload")
        row.finish(False, "FAIL REASON: the streaming row did not produce a reply")
        return
    frames = summary["frames"]
    cid = None
    for frame in frames:
        cid = frame["data"].get("conversation_id") or cid
    status, messages = st.get(row, f"/api/conversations/{cid}")
    stored = [m for m in (messages or []) if m.get("role") == "assistant"]
    last = stored[-1] if stored else {}
    checks = [
        row.ok(status == 200 and cid is not None, f"conversation {cid} reloaded"),
        row.ok(last.get("content") == summary["text"], "the saved reply is exactly what the stream sent"),
        row.ok(last.get("provider") == "ollama", f"the saved reply still names the provider: {last.get('provider')}"),
        row.ok(last.get("model") == st.model, f"the saved reply still names the model: {last.get('model')}"),
    ]
    # The replies endpoint is the other way a client checks how a stream ended.
    _, replies = st.get(row, f"/api/chat/stream/{cid}/replies")
    statuses = [r.get("status") for r in (replies or {}).get("replies", [])]
    checks.append(row.ok("complete" in statuses, f"the reply is recorded as complete: {statuses}"))
    if not all(checks):
        row.fail("the reloaded reply lost its text or its provider")
    row.finish(all(checks))


def r04_history_is_sent(st: Stack, row: Row) -> None:
    """A follow-up carries the previous turn to the model."""
    _, first = st.post(row, "/api/chat", {"message": "My favourite number is seven. Keep it in mind."})
    cid = (first or {}).get("conversation_id")
    before = len(st.proxy_records())
    st.post(
        row,
        "/api/chat",
        {"message": "What is my favourite number? Answer with the digit only.", "conversation_id": cid},
    )
    bodies = _chat_bodies(st.records_since(before))
    sent = _prompt_text(bodies[0]) if bodies else ""
    checks = [
        row.ok(cid is not None, f"the first turn created conversation {cid}"),
        row.ok(bool(bodies), "the follow-up reached the engine"),
        row.ok("favourite number is seven" in sent, "the first turn was inside the follow-up's prompt"),
        row.ok(sent.count("favourite number") >= 2, "both the user turn and the follow-up are in the prompt"),
    ]
    if not all(checks):
        row.fail("the follow-up was sent without the conversation history")
    row.finish(all(checks))
    st._history_conversation = cid


def r05_model_uses_history(st: Stack, row: Row) -> None:
    """The model's answer to the follow-up actually uses the previous turn."""
    cid = getattr(st, "_history_conversation", None)
    if cid is None:
        row.finish(False, "FAIL REASON: no conversation from the history row")
        return
    _, messages = st.get(row, f"/api/conversations/{cid}")
    stored = [m for m in (messages or []) if m.get("role") == "assistant"]
    answer = stored[-1].get("content", "") if stored else ""
    used = ("7" in answer) or ("seven" in answer.lower())
    row.notes.append(f"answer: {clip(answer, 200)}")
    row.finish(used, "the answer uses the previous turn" if used
               else "FAIL REASON: the model answered without using the previous turn (a model limit, not app plumbing)")


def r06_memory_survives_restart(st: Stack, row: Row) -> None:
    """A fact written to memory is still there, and still found, after a restart."""
    fact = "The lab wifi password is BLUE-OTTER-42."
    status, body = st.post(row, "/api/memories", {"content": fact, "kind": "note"})
    saved = bool((body or {}).get("saved"))
    st.restart_app()
    _, listed = st.get(row, "/api/memories")
    still_there = any(fact in str(item.get("content", "")) for item in (listed or []))
    _, found = st.get(row, "/api/memories/search?q=BLUE-OTTER&limit=5")
    found_it = any(fact in str(item.get("content", "")) for item in (found or {}).get("results", []))
    checks = [
        row.ok(status == 200 and saved, "the fact was written before the restart"),
        row.ok(still_there, "the fact is in the memory list after a full restart"),
        row.ok(found_it, f"the search finds it after the restart (engine: {(found or {}).get('engine')})"),
    ]
    if not all(checks):
        row.fail("memory did not survive the restart or could not be found")
    row.finish(all(checks))


def r07_memory_reaches_the_prompt(st: Stack, row: Row) -> None:
    """A stored fact is retrieved and put in front of the model."""
    before = len(st.proxy_records())
    status, body = st.post(row, "/api/chat", {"message": "What is the lab wifi password?"})
    bodies = _chat_bodies(st.records_since(before))
    sent = _prompt_text(bodies[0]) if bodies else ""
    checks = [
        row.ok(status == 200, f"HTTP {status}"),
        row.ok("BLUE-OTTER-42" in sent, "the stored fact was in the prompt the app sent"),
    ]
    answer = (body or {}).get("answer", "") if isinstance(body, dict) else ""
    row.notes.append(f"answer: {clip(answer, 200)}")
    if not all(checks):
        row.fail("the memory was stored but never reached the model")
    row.finish(all(checks))


ROWS = [
    ("R01", "A plain chat turn, answered by the real model", r01_plain_chat),
    ("R02", "Streaming: tokens arrive incrementally and end cleanly", r02_stream_incremental),
    ("R03", "Streaming: the reply and its provider survive a reload", r03_reply_survives_reload),
    ("R04", "Conversation history is sent with the follow-up", r04_history_is_sent),
    ("R05", "The model uses the previous turn", r05_model_uses_history),
    ("R06", "Memory survives an app restart and is still found", r06_memory_survives_restart),
    ("R07", "Memory is retrieved into the prompt", r07_memory_reaches_the_prompt),
]
