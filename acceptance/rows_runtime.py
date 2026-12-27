"""Acceptance rows 14-23: failure, recovery, health, concurrency, audit, Arabic."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
import time

from .harness import MOCK_REPLY, REPO, Row, Stack, clip

ARABIC = re.compile(r"[\u0600-\u06FF]")


def r14_provider_failure_is_honest(st: Stack, row: Row) -> None:
    """With the engine stopped: an honest error, and no invented reply."""
    before = st.db_one("SELECT COUNT(*) AS n FROM messages WHERE role='assistant'")["n"]
    st.stop_ollama()
    row.notes.append("the engine was stopped for this row")
    status, body = st.post(row, "/api/chat", {"message": "Say hello in one word."})
    detail = (body or {}).get("detail") if isinstance(body, dict) else ""
    stream = st.stream_post(row, "/api/chat/stream", {"message": "Say hello in one word."})
    after = st.db_one("SELECT COUNT(*) AS n FROM messages WHERE role='assistant'")["n"]
    checks = [
        row.ok(status == 503, f"the chat answered HTTP {status}"),
        row.ok(bool(detail) and "answer" not in (body or {}), f"it returned an error, not a reply: {clip(detail, 200)}"),
        row.ok("mock" not in json.dumps(body or {}).lower(), "no mock or invented text came back"),
        row.ok(after == before, f"no assistant message was saved ({before} -> {after})"),
        row.ok(stream["error"] is not None and stream["end"] is None,
               f"the stream reported an error and no end event: {clip(stream['error'], 160)}"),
        row.ok(not stream["text"].strip(), "the stream sent no text at all"),
    ]
    if not all(checks):
        row.fail("the provider failure was not reported honestly")
    row.finish(all(checks))


def r15_provider_recovery(st: Stack, row: Row) -> None:
    """Restarting the engine brings real answers back."""
    st.start_ollama()
    status, body = st.post(row, "/api/chat", {"message": "What is two plus three? Answer with the digit only."})
    answer = (body or {}).get("answer", "") if isinstance(body, dict) else ""
    checks = [
        row.ok(status == 200, f"the chat answered HTTP {status}"),
        row.ok(answer.strip() not in ("", MOCK_REPLY), f"a real answer came back: {clip(answer, 200)}"),
        row.ok((body or {}).get("provider") == "ollama", f"provider {((body or {}).get('provider'))}"),
    ]
    if not all(checks):
        row.fail("the app did not recover when the engine came back")
    row.finish(all(checks))


def _ollama_state(stack: Stack, row: Row) -> dict:
    _, status = stack.get(row, "/api/runtime/status")
    providers = (status or {}).get("providers", [])
    return {
        "all": status or {},
        "ollama": next((p for p in providers if p.get("name") == "ollama"), {}),
    }


def r16_health_three_states(st: Stack, row: Row) -> None:
    """The status endpoint tells the truth: reachable, unreachable, recovered."""
    ttl = 5.0
    up = _ollama_state(st, row)
    st.stop_ollama()
    time.sleep(ttl + 1.5)
    down = _ollama_state(st, row)
    st.start_ollama()
    time.sleep(ttl + 1.5)
    back = _ollama_state(st, row)
    checks = [
        row.ok(up["ollama"].get("reachable") is True, "reachable while the engine runs"),
        row.ok(isinstance(up["ollama"].get("latency_ms"), (int, float)), f"it reports a latency: {up['ollama'].get('latency_ms')} ms"),
        row.ok(up["ollama"].get("model") == st.model, f"it names the model: {up['ollama'].get('model')}"),
        row.ok(up["all"].get("ok") is True and up["all"].get("engine") == "ollama", "the headline says ollama is ok"),
        row.ok(down["ollama"].get("reachable") is False, "unreachable after the engine stopped"),
        row.ok(bool(down["ollama"].get("reason")), f"it gives a reason: {down['ollama'].get('reason')}"),
        row.ok(down["all"].get("ok") is False, "the headline stops claiming it is ok"),
        row.ok(back["ollama"].get("reachable") is True, "reachable again after the restart"),
    ]
    row.notes.append(f"latency while up: {up['ollama'].get('latency_ms')} ms; cached={up['ollama'].get('cached')}")
    if not all(checks):
        row.fail("the status endpoint did not tell the truth in all three states")
    row.finish(all(checks))


def r17_two_conversations_at_once(st: Stack, row: Row) -> None:
    """Two conversations at the same time stay separate."""
    _, a = st.post(row, "/api/chat", {"message": "Answer with the single word: alpha."})
    _, b = st.post(row, "/api/chat", {"message": "Answer with the single word: beta."})
    cid_a, cid_b = (a or {}).get("conversation_id"), (b or {}).get("conversation_id")
    results: dict[str, tuple] = {}

    def ask(key, cid, prompt):
        results[key] = st.post(row, "/api/chat", {"message": prompt, "conversation_id": cid})

    threads = [
        threading.Thread(target=ask, args=("a", cid_a, "What single word did I ask you for? Reply with it only.")),
        threading.Thread(target=ask, args=("b", cid_b, "What single word did I ask you for? Reply with it only.")),
    ]
    started = time.monotonic()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=180)
    elapsed = time.monotonic() - started
    _, messages_a = st.get(row, f"/api/conversations/{cid_a}")
    _, messages_b = st.get(row, f"/api/conversations/{cid_b}")
    text_a = json.dumps(messages_a or [], ensure_ascii=False)
    text_b = json.dumps(messages_b or [], ensure_ascii=False)
    checks = [
        row.ok(all(results.get(k, (0,))[0] == 200 for k in ("a", "b")), "both chats answered"),
        row.ok("beta" not in text_a.replace("alpha", ""), "conversation A holds no trace of B's prompt"),
        row.ok("alpha" not in text_b.replace("beta", ""), "conversation B holds no trace of A's prompt"),
        row.ok(len(messages_a or []) == 4 and len(messages_b or []) == 4,
               f"each conversation has 4 messages ({len(messages_a or [])}, {len(messages_b or [])})"),
    ]
    row.notes.append(f"both answered in {elapsed:.1f}s wall clock")
    if not all(checks):
        row.fail("two conversations at once did not stay separate")
    row.finish(all(checks))


def r18_stream_does_not_block_chat(st: Stack, row: Row) -> None:
    """A stream in flight does not stop a normal chat from being answered."""
    # A pause between events makes the stream long enough to be interrupted by a
    # normal request, and it is the app's own setting, not a test double.
    st.restart_app({"STREAM_TOKEN_DELAY_MS": "120"})
    result: dict = {}

    def stream():
        result["summary"] = st.stream_post(
            row, "/api/chat/stream", {"message": "List ten animals, one per line, numbered."}
        )
        result["ended"] = time.monotonic()

    thread = threading.Thread(target=stream)
    thread.start()
    time.sleep(2.0)  # let the engine finish generating, so the wait is the app's, not the model's
    chat_started = time.monotonic()
    status, body = st.post(row, "/api/chat", {"message": "What is 2+2? Answer with the digit only."})
    chat_ended = time.monotonic()
    thread.join(timeout=300)
    stream_ended = result.get("ended", chat_ended)
    summary = result.get("summary", {})
    checks = [
        row.ok(status == 200, f"the plain chat answered HTTP {status} while the stream was open"),
        row.ok(chat_ended < stream_ended, "the chat finished before the stream did"),
        row.ok(bool(summary.get("end")), "the stream still finished cleanly afterwards"),
    ]
    row.notes.append(
        f"chat took {(chat_ended - chat_started) * 1000:.0f} ms; the stream was still open "
        f"{(stream_ended - chat_ended) * 1000:.0f} ms longer"
    )
    row.notes.append("one engine serialises generation itself; this row measures the app's event loop, not the engine")
    st.restart_app()  # back to the shipped settings
    if not all(checks):
        row.fail("a running stream blocked a normal chat")
    row.finish(all(checks))


def r19_audit_answers_what_happened(st: Stack, row: Row) -> None:
    """After everything above, the audit log says what actually happened."""
    _, log = st.get(row, "/api/audit?limit=500")
    entries = (log or {}).get("entries", [])
    actions = [e.get("action") for e in entries]
    code = "import json;from app.services import audit;print(json.dumps(audit.verify_chain()))"
    check = subprocess.run(
        [sys.executable, "-c", code], cwd=str(REPO), env=st.app_env(), capture_output=True, text=True
    )
    try:
        verified, why = json.loads(check.stdout.strip() or "[false, \"no output\"]")
    except ValueError:
        verified, why = False, check.stderr[-300:]
    writes = [e for e in entries if e.get("tool") == "workspace_write"]
    denials = [e for e in writes if e.get("decision") in ("require_approval", "deny")]
    approvals = [e for e in entries if str(e.get("action", "")).startswith("approval.")]
    executions = [e for e in writes if e.get("outcome") == "ok" or e.get("decision") == "allow"]
    row.notes.append(f"{len(entries)} audit rows; actions: {sorted(set(actions))[:12]}")
    row.notes.append(f"chain: {why}")
    checks = [
        row.ok(bool(entries), "the log is not empty"),
        row.ok(verified, f"the hash chain verifies: {why}"),
        row.ok(bool(denials), f"{len(denials)} write attempts recorded as needing approval or denied"),
        row.ok(bool(approvals), f"{len(approvals)} approval decisions recorded"),
        row.ok(bool(executions), f"{len(executions)} writes recorded with their outcome"),
    ]
    if not all(checks):
        row.fail("the audit log cannot answer what the app did")
    row.finish(all(checks))


def r20_arabic_roundtrip(st: Stack, row: Row) -> None:
    """An Egyptian-Arabic prompt is accepted, sent as written, and answered in Arabic."""
    prompt = "ازيك؟ عرفني بنفسك في جملة واحدة بالعربي."
    before = len(st.proxy_records())
    status, body = st.post(row, "/api/chat", {"message": prompt})
    sent = "\n".join(c.get("body", "") for c in st.records_since(before))
    answer = (body or {}).get("answer", "") if isinstance(body, dict) else ""
    row.notes.append(f"answer: {clip(answer, 300)}")
    row.notes.append(
        "the reply is Arabic script, but it does not answer the question: the 0.5B model "
        "echoes its own system prompt or dodges. This row grades the plumbing only; the "
        "model's Arabic is graded in R21."
    )
    checks = [
        row.ok(status == 200, f"HTTP {status}"),
        row.ok(prompt in sent, "the Arabic prompt reached the engine unchanged"),
        row.ok(bool(ARABIC.search(answer)), "the reply is in Arabic script"),
        row.ok(bool(answer.strip()), "the reply is not empty"),
    ]
    if not all(checks):
        row.fail("the Arabic prompt or reply did not survive the round trip")
    row.finish(all(checks))


def r21_arabic_quality(st: Stack, row: Row) -> None:
    """Is the 0.5B model's Arabic actually usable? Graded honestly."""
    _, small = st.post(row, "/api/chat", {"message": "احكيلي في جملتين عن القاهرة."})
    answer_small = (small or {}).get("answer", "") if isinstance(small, dict) else ""
    _, math_body = st.post(
        row, "/api/chat", {"message": "عندي ٣ تفاحات وأخدت منهم ٢. فاضل كام تفاحة؟"}
    )
    answer_math = (math_body or {}).get("answer", "") if isinstance(math_body, dict) else ""
    _, follow = st.post(row, "/api/chat", {"message": "اكتب جملة واحدة فيها كلمة «القمر»."})
    answer_follow = (follow or {}).get("answer", "") if isinstance(follow, dict) else ""

    arabic_ok = bool(ARABIC.search(answer_small)) and len(answer_small.strip()) > 15
    # The right answer to three apples minus two is one apple: 1 or واحد.
    math_ok = bool(re.search(r"(^|\D)1(\D|$)|واحد|تفاحة واحدة", answer_math))
    follow_ok = "القمر" in answer_follow
    row.notes.append(f"about Cairo: {clip(answer_small, 400)}")
    row.notes.append(f"apples: {clip(answer_math, 400)}")
    row.notes.append(f"write a sentence with «القمر»: {clip(answer_follow, 400)}")
    row.notes.append(
        "Verdict is about the model, not the app: the app carried the Arabic both ways (R20)."
    )
    reasons = []
    if not arabic_ok:
        reasons.append("the Cairo answer was too short or not Arabic at all")
    if not math_ok:
        reasons.append("the arithmetic answer is wrong")
    if not follow_ok:
        reasons.append("the one-word instruction was not followed")
    if reasons:
        row.fail("; ".join(reasons))
    row.finish(not reasons)


def r22_tool_registry(st: Stack, row: Row) -> None:
    """The tool list is what the app ships, and an unknown tool is refused."""
    status, body = st.get(row, "/api/tools")
    names = sorted(t.get("name") for t in (body or {}).get("tools", []))
    unknown_status, _ = st.post(row, "/api/tools/definitely_not_a_tool/run", {"args": {}})
    checks = [
        row.ok(status == 200, f"HTTP {status}"),
        row.ok(names == ["calculator", "shell_run", "workspace_list", "workspace_read", "workspace_write"],
               f"tools: {names}"),
        row.ok(unknown_status == 404, f"an unknown tool is refused (HTTP {unknown_status})"),
    ]
    if not all(checks):
        row.fail("the tool registry does not match what the app claims")
    row.finish(all(checks))


def r23_memory_duplicate(st: Stack, row: Row) -> None:
    """The same fact is stored once."""
    fact = "My school starts at eight in the morning."
    first_status, first = st.post(row, "/api/memories", {"content": fact})
    second_status, second = st.post(row, "/api/memories", {"content": fact})
    checks = [
        row.ok(first_status == 200 and (first or {}).get("saved") is True, "the first write was saved"),
        row.ok(second_status == 200 and (second or {}).get("saved") is False,
               f"the second was refused as a duplicate: {clip(second, 200)}"),
        row.ok(bool((second or {}).get("duplicate_of")), "it names the memory that already holds it"),
    ]
    if not all(checks):
        row.fail("the same fact was stored twice")
    row.finish(all(checks))


def r24_retrieval_is_relevant(st: Stack, row: Row) -> None:
    """A stored fact is not pushed into an unrelated question."""
    from .rows_chat import _chat_bodies, _prompt_text

    st.post(row, "/api/memories", {"content": "The garage door code is 4417 and the plumber is called Adel."})
    before = len(st.proxy_records())
    st.post(row, "/api/chat", {"message": "What is the capital of Japan? Answer in one word."})
    bodies = _chat_bodies(st.records_since(before))
    sent = _prompt_text(bodies[0]) if bodies else ""
    leaked = "4417" in sent or "Adel" in sent
    leaked_task = "acceptance_r08.txt" in sent
    row.notes.append("prompt the app sent: " + clip(sent, 400))
    checks = [
        row.ok(not leaked, "the garage-code fact was not injected into a question about Japan"),
        row.ok(not leaked_task, "an unrelated task memory from an earlier row was not injected either"),
    ]
    if not all(checks):
        row.fail(
            "retrieval has no relevance gate: an unrelated memory is put in front of the model, "
            "which is what derailed the Arabic answers in R20 and R21"
        )
    row.finish(all(checks))


def r25_lessons_are_relevant(st: Stack, row: Row) -> None:
    """A lesson from a failure is not pushed into an unrelated question.

    R24's defect, one table over. The lessons search ORed every word of the
    message with no coverage floor, so two lessons about a failed
    ``workspace_read`` reached a question about the capital of Japan. This row
    really fails a read (the executor's own capture path writes the lesson),
    then asks the question and reads the prompt the app actually sent.
    """
    from .rows_chat import _chat_bodies, _prompt_text

    status, _body = st.post(row, "/api/tools/workspace_read/run", {"args": {"path": "missing-r25.txt"}})
    captured = st.db(
        "SELECT id, trigger FROM lessons WHERE source_ref LIKE 'tool:workspace_read:%' ORDER BY id DESC LIMIT 1"
    )

    before = len(st.proxy_records())
    chat_status, chat = st.post(row, "/api/chat", {"message": "What is the capital of Japan? Answer in one word."})
    bodies = _chat_bodies(st.records_since(before))
    sent = _prompt_text(bodies[0]) if bodies else ""
    report = (chat or {}).get("prompt_report") or {}
    section = next((item for item in report.get("sections", []) if item.get("name") == "lessons"), {})
    row.notes.append("prompt the app sent for the Japan question: " + clip(sent, 400))

    checks = [
        row.ok(status in (400, 404), f"the read of a missing file failed (HTTP {status})"),
        row.ok(bool(captured), f"that failure was written down as a lesson: {clip(captured, 200)}"),
        row.ok(chat_status == 200, f"the Japan question was answered (HTTP {chat_status})"),
        row.ok("[[SECTION:lessons" not in sent, "no lesson section reached a question about Japan"),
        row.ok("[[SECTION:user-context]]" not in sent, "no memory section reached it either"),
        row.ok(
            section.get("kept") == 0,
            f"the report says {section.get('kept')} lesson(s) kept of {section.get('considered')} considered",
        ),
    ]

    # And a message that really is about that failure still gets the lesson: the
    # gate must be a gate, not a mute button.
    before = len(st.proxy_records())
    st.post(row, "/api/chat", {"message": "workspace read failed, what should I check?"})
    bodies = _chat_bodies(st.records_since(before))
    matched = _prompt_text(bodies[0]) if bodies else ""
    checks.append(
        row.ok("[[SECTION:lessons" in matched, "a question about the same failure still carries the lesson")
    )
    if not all(checks):
        row.fail("the lessons gate let an unrelated lesson through, or swallowed a relevant one")
    row.finish(all(checks))


ROWS = [
    ("R14", "Provider failure: honest error, no invented reply", r14_provider_failure_is_honest),
    ("R15", "Provider recovery after a restart", r15_provider_recovery),
    ("R16", "Health endpoint tells the truth: up, down, recovered", r16_health_three_states),
    ("R17", "Two conversations at once stay separate", r17_two_conversations_at_once),
    ("R18", "An open stream does not block a normal chat", r18_stream_does_not_block_chat),
    ("R19", "The audit trail answers what it actually did", r19_audit_answers_what_happened),
    ("R20", "An Arabic prompt goes in and an Arabic answer comes back", r20_arabic_roundtrip),
    ("R21", "Is the 0.5B model's Arabic usable? (model quality)", r21_arabic_quality),
    ("R22", "The tool registry matches what the app claims", r22_tool_registry),
    ("R23", "The same memory is stored once", r23_memory_duplicate),
    ("R24", "Only a relevant memory reaches the prompt", r24_retrieval_is_relevant),
    ("R25", "Only a relevant lesson reaches the prompt", r25_lessons_are_relevant),
]

MODEL_ROWS = {"R05", "R21"}
