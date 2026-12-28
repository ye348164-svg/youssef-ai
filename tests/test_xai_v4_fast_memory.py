"""X AI v4 slice: speed / Egyptian / structured memory.

Live weaknesses this pins down:

* «انا ساكن في المعادي وبحب اللون الأزرق وهدفي أتعلم برمجة» was saved
  raw in two rows, the goal glued onto the colour, with no goal topic —
  so «هدفي إيه؟» knew nothing and the colour answer carried the goal.
* A model reply contained «يعترف صور» and «عقل بيتفهم»; the Egyptian
  cleanup fixed neither.
* The keyless free providers ran strictly in order, so a slow Kilo set
  the first-reply time while Pollinations sat idle.
"""

import asyncio
import os
import time

import httpx
import pytest

from app import config, fast_path, memory, provider_settings, providers
from app.conversation_summary import _fact_lines, extract_facts
from app.db import connect, init_db

LIVE = "انا ساكن في المعادي وبحب اللون الأزرق وهدفي أتعلم برمجة"


@pytest.fixture(autouse=True)
def _clean_auto_facts():
    init_db()
    with connect() as c:
        c.execute("DELETE FROM memories WHERE tags LIKE 'auto:%'")
    yield
    with connect() as c:
        c.execute("DELETE FROM memories WHERE tags LIKE 'auto:%'")
    providers.TRANSPORT = None


# ---------------------------------------------------------- structured facts
def test_live_sentence_is_three_structured_facts():
    facts = extract_facts(LIVE)
    assert [(f["field"], f["topic"], f["value"]) for f in facts] == [
        ("home", "home", "المعادي"),
        ("color", "fav:color", "الأزرق"),
        ("goal", "goal", "أتعلم برمجة"),
    ]
    assert [f["text"] for f in facts] == [
        "ساكن في المعادي", "لوني المفضل الأزرق", "هدفي أتعلم برمجة"]


def test_capture_saves_goal_as_its_own_row_and_acks_clean_egyptian():
    saved = fast_path.capture_facts(LIVE)
    assert [f["topic"] for f in saved] == ["home", "fav:color", "goal"]
    rows = {row["tags"]: row for row in memory.auto_facts()}
    assert rows["auto:home"]["content"] == "ساكن في المعادي"
    assert rows["auto:fav:color"]["content"] == "لوني المفضل الأزرق"
    assert rows["auto:fav:color"]["kind"] == "preference"
    assert rows["auto:goal"]["content"] == "هدفي أتعلم برمجة"
    ack = fast_path.fact_acknowledgement(LIVE, saved)
    assert ack == ("تمام، حفظتها وهفتكرها حتى في محادثة جديدة: "
                   "إنت ساكن في المعادي، ولونك المفضل الأزرق، "
                   "وهدفك تتعلم برمجة.")


def test_recall_one_question_many_facts_in_asked_order():
    fast_path.capture_facts(LIVE)
    assert fast_path.recall_answer("هدفي ايه؟") == \
        "أيوه فاكر: هدفك تتعلم برمجة."
    assert fast_path.recall_answer("لوني المفضل ايه؟") == \
        "أيوه فاكر: لونك المفضل الأزرق."
    multi = fast_path.recall_answer(
        "انا ساكن فين وبحب لون ايه وهدفي ايه؟")
    assert multi == ("أيوه فاكر: إنت ساكن في المعادي، "
                     "ولونك المفضل الأزرق، وهدفك تتعلم برمجة.")
    # Asked in the other order, answered in the other order.
    multi = fast_path.recall_answer("هدفي ايه وساكن فين؟")
    assert multi.index("هدفك") < multi.index("المعادي")
    assert fast_path.recall_answer("فاكرني؟") == (
        "أيوه فاكرك: إنت ساكن في المعادي، ولونك المفضل الأزرق، "
        "وهدفك تتعلم برمجة.")


def test_goal_and_colour_corrections_replace_not_stack():
    fast_path.capture_facts(LIVE)
    fast_path.capture_facts("لأ هدفي أبقى مصمم ولوني المفضل أخضر")
    assert fast_path.recall_answer("هدفي ايه؟") == \
        "أيوه فاكر: هدفك تبقى مصمم."
    answer = fast_path.recall_answer("لوني المفضل ايه؟")
    assert "أخضر" in answer and "أزرق" not in answer
    topics = [row["tags"] for row in memory.auto_facts()]
    assert topics.count("auto:goal") == 1
    assert topics.count("auto:fav:color") == 1


def test_legacy_raw_row_heals_on_read():
    # Exactly what the live build saved before this fix: one raw row.
    memory.upsert_auto_fact(
        "بحب اللون الأزرق وهدفي أتعلم برمجة", "preference", "fav:color")
    assert fast_path.recall_answer("هدفي ايه؟") == \
        "أيوه فاكر: هدفك تتعلم برمجة."
    assert fast_path.recall_answer("لوني المفضل ايه؟") == \
        "أيوه فاكر: لونك المفضل الأزرق."


def test_preference_and_summary_keep_goal_separate():
    facts = extract_facts("بحب الشاي بالنعناع وهدفي أتعلم برمجة")
    assert facts[0]["field"] == "preference"
    assert facts[0]["value"] == "الشاي بالنعناع"
    summary = "\n".join(_fact_lines(
        [{"id": 1, "role": "user", "content": LIVE}]))
    assert "ساكن في المعادي" in summary
    assert "لوني المفضل الأزرق" in summary
    assert "هدفي أتعلم برمجة" in summary
    assert "الأزرق وهدفي" not in summary  # never glued again
    # A question about the goal states nothing.
    assert fast_path.capture_facts("هو هدفي أتعلم برمجة؟") == []


def test_capture_and_recall_are_fast():
    started = time.perf_counter()
    fast_path.capture_facts(LIVE)
    for question in ("ساكن فين؟", "هدفي ايه؟",
                     "ساكن فين وبحب لون ايه وهدفي ايه؟"):
        assert fast_path.recall_answer(question)
    assert time.perf_counter() - started < 0.5


# ------------------------------------------------------------------ Egyptian
def test_clean_reply_fixes_common_egyptian_garbles():
    out = providers.clean_reply(
        "أنا بعترف إني أقدر أعترف صور وعقل بيتفهم الكلام ده كويس أوي")
    assert "أعرف أصور" in out and "عقل بيفهم" in out
    assert "يعترف صور" not in out and "بيتفهم" not in out
    out = providers.clean_reply(
        "مرحباً، كيف يمكنني مساعدتك اليوم؟ أنا موجود هنا لمساعدتك "
        "في أي شيء، ولقد تم إنشاء الملف ويجب عليك أن تراجعه الآن")
    for word in ("أقدر أساعدك إزاي", "أنا هنا عشان أساعدك", "أي حاجة",
                 "اتعمل الملف", "لازم تراجعه", "دلوقتي"):
        assert word in out, out
    out = providers.clean_reply(
        "هل تريد أن أكتب الكود الذي طلبته؟ لا أستطيع فتحه أحياناً")
    assert "عايز أكتب" in out and "مقدرش" in out and "ساعات" in out
    assert "الذي" not in out and "هل تريد" not in out


def test_clean_reply_keeps_legit_uses_code_and_links():
    legit = providers.clean_reply(
        "هو يعترف بغلطه والكلام بيتفهم بسرعة لما يكون واضح وبسيط")
    assert "يعترف بغلطه" in legit and "بيتفهم بسرعة" in legit
    code = providers.clean_reply(
        "بص الكود `يعترف صور  x  =  1` والرابط "
        "https://example.com/يعترف-صور تمام كده وبعدين نكمل")
    assert "`يعترف صور  x  =  1`" in code
    assert "https://example.com/يعترف-صور" in code
    fenced = providers.clean_reply(
        "```\nيعترف صور\n    indented  code\n``` وده شرح بسيط للكود")
    assert "يعترف صور\n    indented  code" in fenced
    english = "Hello, this is a normal English answer."
    assert providers.clean_reply(english) == english


def test_clean_reply_is_fast():
    text = ("مرحباً، ماذا تريد الآن؟ يمكنك أن تفعل ذلك أيضاً، وهذا "
            "جيد جداً لأن الوقت مناسب، وسوف تذهب غداً إلى المدرسة. " * 20)
    started = time.perf_counter()
    for _ in range(100):
        providers.clean_reply(text)
    # Was ~725ms for this loop before the substring pre-checks.
    assert time.perf_counter() - started < 1.0


# ------------------------------------------------------------- keyless race
@pytest.fixture()
def keyless(monkeypatch):
    monkeypatch.setattr(config, "KEYLESS_FALLBACK_ENABLED", True)
    monkeypatch.setattr(config, "OLLAMA_ENABLED", False)
    monkeypatch.setattr(providers, "KEYLESS_HEDGE_SECONDS", 0.05)
    provider_settings.update(choice_name="auto")
    providers.clear_health_cache()
    yield
    providers.TRANSPORT = None
    providers.clear_health_cache()
    if config.PROVIDER_SETTINGS_PATH and \
            os.path.exists(config.PROVIDER_SETTINGS_PATH):
        os.remove(config.PROVIDER_SETTINGS_PATH)
    provider_settings._state = None


class _Delayed(httpx.AsyncBaseTransport):
    """Keyless providers with fixed latencies, counted per provider."""

    def __init__(self, delays, *, stream=False):
        self.delays = delays
        self.stream = stream
        self.calls = {"kilo": 0, "pollinations": 0}

    async def handle_async_request(self, request):
        name = "kilo" if "kilo.ai" in str(request.url) else "pollinations"
        self.calls[name] += 1
        await asyncio.sleep(self.delays[name])
        text = f"رد {name}"
        if self.stream:
            body = (f'data: {{"choices":[{{"delta":{{"content":"{text}"}},'
                    f'"finish_reason":"stop"}}]}}\n\ndata: [DONE]\n\n')
            return httpx.Response(
                200, text=body, request=request,
                headers={"content-type": "text/event-stream"})
        return httpx.Response(
            200, request=request,
            json={"model": "free",
                  "choices": [{"message": {"content": text}}]})


def test_hedged_race_slow_first_provider_no_longer_sets_latency(keyless):
    transport = _Delayed({"kilo": 0.45, "pollinations": 0.02})
    providers.TRANSPORT = transport
    started = time.perf_counter()
    answer = asyncio.run(
        providers.chat([{"role": "user", "content": "اهلا"}]))
    elapsed = time.perf_counter() - started
    # Sequential order paid Kilo's full 0.45s; the hedge pays 0.05+0.02.
    assert answer.provider == "pollinations" and answer.hedged
    assert elapsed < 0.3, f"race took {elapsed:.2f}s"
    assert answer.latency_ms is not None and answer.latency_ms < 300
    stats = providers.last_race_stats()
    assert stats["winner"] == "pollinations" and stats["hedged"]
    assert stats["elapsed_ms"] < 300


def test_fast_first_provider_costs_one_free_request(keyless):
    transport = _Delayed({"kilo": 0.01, "pollinations": 0.01})
    providers.TRANSPORT = transport
    answer = asyncio.run(
        providers.chat([{"role": "user", "content": "اهلا"}]))
    assert answer.provider == "kilo" and not answer.hedged
    assert transport.calls == {"kilo": 1, "pollinations": 0}


def test_race_empty_kilo_twice_still_falls_back_with_notice(
        keyless, monkeypatch):
    # A hedge window longer than the empty-retry backoff, so the retry
    # happens before Pollinations is hedged in (the production default).
    monkeypatch.setattr(providers, "KEYLESS_HEDGE_SECONDS", 5.0)
    calls = {"kilo": 0}

    def handler(request):
        if "kilo.ai" in str(request.url):
            calls["kilo"] += 1
            return httpx.Response(200, json={
                "model": "free",
                "choices": [{"message": {"content": ""},
                             "finish_reason": "length"}]})
        return httpx.Response(200, json={
            "model": "free",
            "choices": [{"message": {"content": "أهلًا من Pollinations"}}]})

    providers.TRANSPORT = httpx.MockTransport(handler)
    answer = asyncio.run(
        providers.chat([{"role": "user", "content": "اهلا"}]))
    assert answer.provider == "pollinations"
    assert calls["kilo"] == 2  # one empty retry, as before
    assert answer.fell_back and answer.notice


def test_race_both_keyless_fail_is_unavailable_not_invented(keyless):
    def handler(request):
        return httpx.Response(503, json={"error": {"code": "unavailable"}})

    providers.TRANSPORT = httpx.MockTransport(handler)
    with pytest.raises(providers.ProviderUnavailable) as caught:
        asyncio.run(providers.chat([{"role": "user", "content": "اهلا"}]))
    tried = {attempt["provider"] for attempt in caught.value.attempts}
    assert tried == {"kilo", "pollinations"}


def test_hedged_stream_first_piece_wins(keyless):
    transport = _Delayed({"kilo": 0.45, "pollinations": 0.02}, stream=True)
    providers.TRANSPORT = transport
    seen = {}

    async def collect():
        started = time.perf_counter()
        pieces = []
        async for piece in providers.chat_stream(
                [{"role": "user", "content": "اهلا"}],
                on_answer=lambda name: seen.setdefault("provider", name)):
            if not pieces:
                seen["first_ms"] = (time.perf_counter() - started) * 1000
            pieces.append(piece)
        return "".join(pieces)

    assert "pollinations" in asyncio.run(collect())
    assert seen["provider"] == "pollinations"
    assert seen["first_ms"] < 300, seen
    stats = providers.last_race_stats()
    assert stats["streamed"] and stats["winner"] == "pollinations"
