"""Streaming chat: every event is saved before it is sent.

The chat reply is produced in pieces and delivered as server-sent events. The
rule that makes the stream safe to reconnect to is simple: an event is written
to SQLite first and yielded to the client second. An event that could not be
saved is never sent, so a client never holds text that the server would not have
after a restart.

Each event carries a sequence number scoped to its conversation and strictly
increasing, and that number is the SSE `id`. A client that reconnects with the
last id it saw asks for everything after it and gets exactly the events it
missed, in order, with no gap and no repeat.

A reply that is cut off, by a client that disconnects or by a process that
stops, is kept as `partial` and never gets an `end` event: an `end` means the
reply finished, and a reply that did not finish must not look like one that did.
"""

import asyncio
import json
import sqlite3
import uuid
from datetime import datetime, timezone

from . import config, llm
from .db import connect
from . import prompt_assembly
from .services.secrets import redact

START = "start"
TOKEN = "token"
END = "end"
PARTIAL = "partial"
ERROR = "error"

STREAMING = "streaming"
COMPLETE = "complete"

# The number of events one replay may return. A conversation with more missed
# events than this is caught up in pages, newest cursor first.
MAX_REPLAY = 2000
# How many times one event write is retried when the database is busy.
WRITE_ATTEMPTS = 4
# How many characters of a reply are held back before being sent, so a secret
# split across two pieces is masked before any of it leaves the server.
HOLD_CHARS = 32
# A provider that streams forever (or slow-drips) must not hold the
# connection, the memory and the event table without bound. Past these
# caps the reply stops as partial: what was sent stays sent and saved,
# and no end event pretends it finished.
MAX_REPLY_CHARS = 32_000
MAX_STREAM_SECONDS = 600.0
# How often a waiting stream re-checks whether the client is still
# there. Without it, a disconnect during a hung provider call was only
# noticed when (if) the next chunk arrived.
DISCONNECT_POLL_SECONDS = 0.25


class StreamError(Exception):
    """An event could not be saved, so it must not be sent."""


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def append_event(conversation_id: int, reply_id: str, kind: str, data: dict) -> dict:
    """Save one event and give it the conversation's next sequence number.

    The number is allocated in the same transaction that stores the event, so
    two writers cannot hand out the same number. When the write fails after its
    retries, this raises StreamError and the caller must not send the event.
    """
    payload = json.dumps(data, ensure_ascii=False)
    last: Exception | None = None
    for attempt in range(WRITE_ATTEMPTS):
        try:
            with connect() as c:
                c.execute("BEGIN IMMEDIATE")
                row = c.execute(
                    "SELECT COALESCE(MAX(seq), 0) AS last FROM stream_events WHERE conversation_id=?",
                    (conversation_id,),
                ).fetchone()
                seq = int(row["last"]) + 1
                c.execute(
                    "INSERT INTO stream_events(conversation_id, seq, reply_id, type, data) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (conversation_id, seq, reply_id, kind, payload),
                )
                # A token is also the reply's text so far. Keeping it here, in the
                # same transaction, is what makes the text survive a crash: a reply
                # that stopped has its saved part, not an empty row.
                if kind == TOKEN:
                    c.execute(
                        "UPDATE stream_replies SET last_seq=?, content=content||?, updated_at=? "
                        "WHERE reply_id=?",
                        (seq, str((data or {}).get("text") or ""), _stamp(), reply_id),
                    )
                else:
                    c.execute(
                        "UPDATE stream_replies SET last_seq=?, updated_at=? WHERE reply_id=?",
                        (seq, _stamp(), reply_id),
                    )
            return {
                "conversation_id": conversation_id,
                "seq": seq,
                "reply_id": reply_id,
                "type": kind,
                "data": data,
            }
        except sqlite3.OperationalError as exc:  # busy or locked: try again briefly
            last = exc
            if "locked" not in str(exc) and "busy" not in str(exc):
                break
            if attempt + 1 < WRITE_ATTEMPTS:
                import time

                time.sleep(0.05 * (attempt + 1))
    raise StreamError(f"the event could not be saved ({type(last).__name__ if last else 'unknown'})")


def start_reply(conversation_id: int) -> str:
    """Register a reply as streaming, so a crash can tell it was never finished."""
    reply_id = uuid.uuid4().hex
    with connect() as c:
        c.execute(
            "INSERT INTO stream_replies(reply_id, conversation_id, status, content) VALUES (?, ?, ?, '')",
            (reply_id, conversation_id, STREAMING),
        )
    return reply_id


def finish_reply(reply_id: str, status: str, content: str = "", reason: str = "") -> None:
    with connect() as c:
        c.execute(
            "UPDATE stream_replies SET status=?, content=?, reason=?, updated_at=? WHERE reply_id=?",
            (status, content, reason[:500], _stamp(), reply_id),
        )


def get_reply(reply_id: str):
    with connect() as c:
        row = c.execute("SELECT * FROM stream_replies WHERE reply_id=?", (reply_id,)).fetchone()
    return dict(row) if row else None


def events_after(conversation_id: int, seq: int = 0, limit: int = MAX_REPLAY) -> list[dict]:
    """Every saved event of a conversation after `seq`, in order."""
    with connect() as c:
        rows = c.execute(
            "SELECT conversation_id, seq, reply_id, type, data FROM stream_events "
            "WHERE conversation_id=? AND seq>? ORDER BY seq LIMIT ?",
            (conversation_id, max(0, int(seq or 0)), max(1, min(int(limit), MAX_REPLAY))),
        ).fetchall()
    events = []
    for row in rows:
        try:
            data = json.loads(row["data"])
        except (TypeError, ValueError):
            data = {}
        events.append(
            {
                "conversation_id": row["conversation_id"],
                "seq": row["seq"],
                "reply_id": row["reply_id"],
                "type": row["type"],
                "data": data,
            }
        )
    return events


def format_event(event: dict) -> str:
    """One SSE frame. The sequence number is the id a client resumes from."""
    data = dict(event.get("data") or {})
    data["seq"] = event["seq"]
    data["conversation_id"] = event["conversation_id"]
    data["reply_id"] = event["reply_id"]
    body = json.dumps(data, ensure_ascii=False)
    return f"id: {event['seq']}\nevent: {event['type']}\ndata: {body}\n\n"


def conversation_owned(conversation_id: int) -> bool:
    """True when the current account owns this conversation.

    Local single-owner rows carry user_id NULL and the local caller is
    None, so they match exactly as before; another account's id never
    matches, which is what stops stream replay IDOR.
    """
    from .users import current_user_id

    with connect() as c:
        row = c.execute(
            "SELECT user_id FROM conversations WHERE id=?", (conversation_id,)
        ).fetchone()
    return row is not None and row["user_id"] == current_user_id()


def replay(conversation_id: int, after: int = 0):
    """The frames a reconnecting client missed, ready to be sent as they are."""
    if not conversation_owned(conversation_id):
        return []
    return [format_event(event) for event in events_after(conversation_id, after)]


def replies_for(conversation_id: int) -> list[dict]:
    """Every reply of a conversation and how it ended."""
    if not conversation_owned(conversation_id):
        return []
    with connect() as c:
        rows = c.execute(
            "SELECT reply_id, status, content, reason, last_seq, created_at, updated_at "
            "FROM stream_replies WHERE conversation_id=? ORDER BY created_at, rowid",
            (conversation_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def last_seq(conversation_id: int) -> int:
    if not conversation_owned(conversation_id):
        return 0
    with connect() as c:
        row = c.execute(
            "SELECT COALESCE(MAX(seq), 0) AS last FROM stream_events WHERE conversation_id=?",
            (conversation_id,),
        ).fetchone()
    return int(row["last"]) if row else 0


def reconcile() -> int:
    """Replies that were still streaming when the process stopped are partial.

    The text that was saved stays saved and is marked partial, and a `partial`
    event is appended so a client that reconnects learns the reply stopped
    instead of waiting forever for an `end` that will never come.
    """
    with connect() as c:
        rows = c.execute(
            "SELECT reply_id, conversation_id, content FROM stream_replies WHERE status=?",
            (STREAMING,),
        ).fetchall()
    for row in rows:
        reason = "the server stopped before this reply finished"
        try:
            append_event(
                row["conversation_id"],
                row["reply_id"],
                PARTIAL,
                {"content": row["content"] or "", "reason": reason},
            )
        except StreamError:
            # The reply still stops being "streaming": a client must not wait on it.
            pass
        finish_reply(row["reply_id"], PARTIAL, row["content"] or "", reason)
    return len(rows)


# ------------------------------------------------------------------ one reply
def open_turn(conversation_id: int | None, message: str,
              continue_latest: bool = False) -> tuple[int, list[dict]]:
    """Store the user's message and build the message list the model sees."""
    text = (message or "").strip()
    with connect() as c:
        from .users import current_user_id

        cid = conversation_id
        if cid is None and continue_latest:
            row = c.execute(
                "SELECT id FROM conversations WHERE user_id IS ? "
                "ORDER BY id DESC LIMIT 1", (current_user_id(),)).fetchone()
            cid = row["id"] if row else None
        if cid is None:
            cur = c.execute(
                "INSERT INTO conversations(title, user_id) VALUES (?, ?)",
                (text[:45], current_user_id()),
            )
            cid = cur.lastrowid
        else:
            owner = c.execute(
                "SELECT user_id FROM conversations WHERE id=?", (cid,)
            ).fetchone()
            if owner is None or owner["user_id"] != current_user_id():
                raise StreamError("المحادثة غير موجودة")
        history = c.execute(
            "SELECT role, content FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT 12",
            (cid,),
        ).fetchall()
        c.execute(
            "INSERT INTO messages(conversation_id, role, content) VALUES (?, 'user', ?)",
            (cid, text),
        )
    messages = [{"role": row["role"], "content": row["content"]} for row in reversed(history)]
    # The same assembly the plain endpoint uses: base rules, then the user
    # context, then lessons, then the conversation. The system message travels at
    # the head of the list, and the provider layer uses it as the one system
    # prompt instead of adding a second one.
    from .conversation_summary import summary_for

    assembled = prompt_assembly.assemble(text, messages, summary=summary_for(cid))
    messages = [{"role": "system", "content": assembled["system"]}, *assembled["messages"]]
    return int(cid), messages


def save_answer(conversation_id: int, answer: str, provider: str | None = None,
                model: str | None = None) -> None:
    """The finished answer joins the conversation history, as the plain endpoint does.

    The provider and the model are saved with it: a reply that is reloaded later
    must still say which engine produced it, not only the reply on screen now.
    """
    with connect() as c:
        c.execute(
            "INSERT INTO messages(conversation_id, role, content, provider, model) "
            "VALUES (?, 'assistant', ?, ?, ?)",
            (conversation_id, answer, provider, model),
        )


async def _disconnected(check) -> bool:
    if check is None:
        return False
    result = check()
    if asyncio.iscoroutine(result):
        result = await result
    return bool(result)


class _ClientGone(Exception):
    """The client disconnected while the provider had not answered yet."""


async def _next_chunk(agen, is_disconnected):
    """The next provider chunk, or _ClientGone / StopAsyncIteration.

    The chunk is awaited as a task so a disconnect can be noticed
    while the provider is silent, not only after it speaks. Cancelling
    the caller cancels the chunk wait too — no orphan task keeps
    pulling from the provider.
    """
    async def _pull():
        try:
            return True, await agen.__anext__()
        except StopAsyncIteration:
            return False, None

    task = asyncio.ensure_future(_pull())
    try:
        while True:
            timeout = DISCONNECT_POLL_SECONDS if is_disconnected else None
            done, _pending = await asyncio.wait({task}, timeout=timeout)
            if task in done:
                ok, chunk = task.result()
                if not ok:
                    raise StopAsyncIteration
                return chunk
            if await _disconnected(is_disconnected):
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                raise _ClientGone
    except asyncio.CancelledError:
        task.cancel()
        raise


async def _guarded(agen, is_disconnected):
    """Provider chunks with disconnect polling and a guaranteed close.

    Whatever ends the reply — finish, error, disconnect, server close —
    the provider stream is closed here, so the upstream connection is
    released at once instead of whenever garbage collection notices.
    """
    try:
        while True:
            try:
                chunk = await _next_chunk(agen, is_disconnected)
            except StopAsyncIteration:
                return
            yield chunk
    finally:
        aclose = getattr(agen, "aclose", None)
        if aclose is not None:
            try:
                await aclose()
            except Exception:  # noqa: BLE001 - already closed/cancelled
                pass


async def stream_reply(
    conversation_id: int | None,
    message: str,
    *,
    provider_stream=None,
    is_disconnected=None,
    last_event_id: int = 0,
    continue_latest: bool = False,
    delay_seconds: float | None = None,
):
    """Yield the SSE frames of one reply, saving each one before it is yielded.

    `provider_stream` and `is_disconnected` are injectable so the rules above can
    be tested directly: a fake provider, and a disconnect that happens exactly
    when a test says it does.
    """
    # Which provider produced this reply. A fallback that is not shown is a
    # silent one, so the name travels with the end event and is saved with the
    # reply.
    answered = {"provider": None, "model": None, "notice": ""}

    def _note_provider(name: str) -> None:
        answered["provider"] = name
        answered["model"] = llm.model_for(name)

    def _note_notice(text: str) -> None:
        # The sentence a fallback owes the user: what failed, and who answered
        # instead. It travels with the end event, not as a fake token.
        answered["notice"] = text

    injected = provider_stream is not None
    provider_stream = provider_stream or (
        lambda messages: llm.chat_stream(
            messages, on_answer=_note_provider, on_notice=_note_notice
        )
    )
    delay = config.STREAM_TOKEN_DELAY_MS / 1000.0 if delay_seconds is None else delay_seconds
    import time as _time

    _started = _time.monotonic()
    _first_token_ms = None
    cid, messages = open_turn(conversation_id, message,
                              continue_latest=continue_latest)
    # Same deterministic fast path as /api/chat: identity, calculator
    # and saved-fact recall answer at once, with no model call, and
    # stated facts are saved across conversations. An injected fake
    # provider (tests) keeps full control of its stream.
    fast = None
    if not injected:
        from . import fast_path

        saved_facts = fast_path.capture_facts(message)
        fast = fast_path.fast_answer(message)
        if fast is None:
            ack = fast_path.fact_acknowledgement(message, saved_facts)
            if ack:
                fast = {"answer": ack, "tool": "memory_save"}
        if fast is not None:
            answered["provider"] = "deterministic"
            answered["model"] = fast["tool"]

            async def _fast_stream(_messages, _answer=fast["answer"]):
                yield _answer

            provider_stream = _fast_stream

    # Web access in live/stream too, same rules as /api/chat: explicit
    # search/link/current-info requests run a real search or SSRF-safe
    # fetch, the model answers grounded in the sources with links
    # appended, and formatted results are the fallback if it is down.
    if not injected and fast is None:
        from . import web_access
        from .tools.base import ToolError as _ToolError

        web_intent = web_access.detect_web_intent(message)
        if web_intent is not None:
            try:
                web_result = await asyncio.to_thread(
                    web_access.run_web_intent, web_intent)
            except _ToolError as exc:
                answered["provider"] = "deterministic"
                answered["model"] = (
                    "web_fetch" if web_intent["kind"] == "fetch"
                    else "web_search")
                _failure = web_access.failure_answer(web_intent, exc)

                async def _web_fail_stream(_messages, _answer=_failure):
                    yield _answer

                provider_stream = _web_fail_stream
            else:
                messages = web_access.grounded_messages(
                    messages, message, web_result)
                _base_stream = provider_stream
                _suffix = "\n" + web_access.sources_suffix(
                    web_result["sources"])
                _fallback = web_result["fallback_answer"]

                async def _web_stream(_messages, _base=_base_stream,
                                      _suffix=_suffix, _fallback=_fallback):
                    emitted = False
                    try:
                        async for piece in _base(_messages):
                            emitted = True
                            yield piece
                    except Exception:  # noqa: BLE001 - results fallback
                        if emitted:
                            raise
                        yield _fallback
                        return
                    if emitted:
                        yield _suffix
                    else:
                        yield _fallback

                provider_stream = _web_stream

    # A client that reconnects with a cursor gets what it missed before anything
    # new is produced on this connection.
    if last_event_id:
        for frame in replay(cid, last_event_id):
            yield frame

    reply_id = start_reply(cid)
    try:
        first = append_event(cid, reply_id, START, {"conversation_id": cid})
    except StreamError as exc:
        # Nothing was saved, so nothing is sent: an event that failed to save is
        # never emitted, not even one that says the stream failed.
        finish_reply(reply_id, ERROR, "", str(exc))
        return
    yield format_event(first)

    # `raw` is what the provider produced; `sent` is what the client has, with
    # credentials masked. The stream is redacted here, piece by piece, because
    # the middleware that redacts every other response has to buffer a body to
    # inspect it, and buffering is the one thing that stops a stream streaming.
    raw = ""
    sent = ""
    capped_reason = ""
    guarded = _guarded(provider_stream(messages), is_disconnected)
    try:
        async for chunk in guarded:
            if not chunk:
                continue
            if await _disconnected(is_disconnected):
                _cut_off(cid, reply_id, sent, "the client disconnected")
                return
            if _first_token_ms is None:
                _first_token_ms = int((_time.monotonic() - _started) * 1000)
            raw += chunk
            if len(raw) > MAX_REPLY_CHARS:
                raw = raw[:MAX_REPLY_CHARS]
                capped_reason = "the reply exceeded the size limit and was stopped"
            elif _time.monotonic() - _started > MAX_STREAM_SECONDS:
                capped_reason = "the reply exceeded the time limit and was stopped"
            piece, sent, replace = _next_piece(raw, sent)
            if piece is None:
                if capped_reason:
                    break
                continue
            payload = {"text": piece}
            if replace:
                # A mask changed text the client already has: it replaces it.
                payload["replace"] = True
            try:
                event = append_event(cid, reply_id, TOKEN, payload)
            except StreamError as exc:
                # Not saved means not sent. The reply stops here and says why.
                finish_reply(reply_id, ERROR, sent, str(exc))
                try:
                    note = append_event(
                        cid,
                        reply_id,
                        ERROR,
                        {"message": "تعذر حفظ جزء من الرد، فتم إيقاف البث.", "detail": str(exc)},
                    )
                except StreamError:
                    return
                yield format_event(note)
                return
            yield format_event(event)
            if capped_reason:
                break
            if delay:
                await asyncio.sleep(delay)
    except _ClientGone:
        _cut_off(cid, reply_id, sent, "the client disconnected")
        return
    except asyncio.CancelledError:
        # The server stops the response task when the client goes away. Whatever
        # was saved stays saved, and the reply is marked partial: it has no end.
        _cut_off(cid, reply_id, sent, "the client disconnected")
        raise
    except GeneratorExit:
        _cut_off(cid, reply_id, sent, "the stream was closed before the reply finished")
        raise
    except Exception as exc:  # noqa: BLE001 - a provider failure ends the stream honestly
        finish_reply(reply_id, ERROR, sent, f"{type(exc).__name__}")
        try:
            # One Arabic sentence the user can act on. The technical name of the
            # failure is logged, not shown.
            note = append_event(
                cid,
                reply_id,
                ERROR,
                {
                    "message": llm.providers.user_message(exc),
                    "detail": type(exc).__name__,
                    "provider": answered["provider"] or "",
                },
            )
        except StreamError:
            return
        yield format_event(note)
        return
    finally:
        # Every exit — finish, error, disconnect, server close — closes
        # the provider stream now, not at garbage-collection time.
        await guarded.aclose()

    if await _disconnected(is_disconnected):
        _cut_off(cid, reply_id, sent, "the client disconnected")
        return

    # The tail was held back so a secret split across two pieces was masked
    # before any of it left. Now that the reply is over, it can go.
    tail = redact(raw)
    if not tail.startswith(sent):
        payload = {"text": tail, "replace": True}
        sent = tail
    else:
        payload = {"text": tail[len(sent):]}
        sent = tail
    if payload["text"]:
        try:
            event = append_event(cid, reply_id, TOKEN, payload)
        except StreamError as exc:
            finish_reply(reply_id, ERROR, sent, str(exc))
            return
        yield format_event(event)

    if capped_reason:
        _cut_off(cid, reply_id, sent, capped_reason)
        return

    if not sent:
        finish_reply(reply_id, ERROR, "", "the provider returned nothing")
        try:
            note = append_event(
                cid, reply_id, ERROR, {"message": "المزود رجع رد فاضي.", "detail": "empty"}
            )
        except StreamError:
            return
        yield format_event(note)
        return

    try:
        event = append_event(
            cid,
            reply_id,
            END,
            {
                "content": sent,
                "provider": answered["provider"],
                "model": answered["model"],
                "notice": answered.get("notice") or "",
                "latency_ms": int((_time.monotonic() - _started) * 1000),
                "first_token_ms": _first_token_ms,
            },
        )
    except StreamError as exc:
        finish_reply(reply_id, ERROR, sent, str(exc))
        return
    finish_reply(reply_id, COMPLETE, sent)
    save_answer(cid, sent, provider=answered["provider"], model=answered["model"])
    yield format_event(event)


def _next_piece(raw: str, sent: str):
    """The text that is safe to send now, and what the client will then have.

    Everything but the last HOLD characters of the redacted reply is safe: a
    credential pattern needs at least that much text to be recognised, so a
    secret split across two pieces is masked before any of it leaves.
    """
    safe = redact(raw)
    if not safe.startswith(sent):
        # A mask changed text that was already sent. The client replaces it.
        return safe, safe, True
    if len(safe) - len(sent) <= HOLD_CHARS:
        return None, sent, False
    piece = safe[len(sent): len(safe) - HOLD_CHARS]
    return piece, sent + piece, False


def _cut_off(conversation_id: int, reply_id: str, text: str, reason: str) -> None:
    """Record a reply that stopped early. It gets a partial event, never an end.

    This is synchronous on purpose: it also runs from a cancelled task, where an
    await could be cut short before the record is written.
    """
    finish_reply(reply_id, PARTIAL, text, reason)
    try:
        append_event(conversation_id, reply_id, PARTIAL, {"content": text, "reason": reason})
    except StreamError:
        pass
