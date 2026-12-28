from app import identity, providers
from app.supabase_client import _session_payload

def test_unconfirmed_owner_email_is_not_owner(monkeypatch):
    monkeypatch.setenv("OWNER_EMAILS", "owner@example.com")
    assert identity.is_owner({"email":"owner@example.com","supabase_id":"x","email_confirmed":False}) is False
    assert identity.is_owner({"email":"owner@example.com","supabase_id":"x","email_confirmed":True}) is True

def test_session_payload_email_confirmation():
    p=_session_payload({"access_token":"t","user":{"id":"1","email":"a@b.c"}})
    assert p["email_confirmed"] is False and p["needs_email_confirmation"] is True
    p=_session_payload({"access_token":"t","user":{"id":"1","email":"a@b.c","email_confirmed_at":"2026-01-01"}})
    assert p["email_confirmed"] is True and p["needs_email_confirmation"] is False

def test_egyptian_understanding_prompt_and_cleanup():
    assert "الأخطاء الإملائية والفرانكو" in providers.SYSTEM_PROMPT
    out=providers.clean_reply("بالطبع، كيف حالك اليوم؟ لا يوجد شيء، سوف أخبرك غداً.")
    assert "بالطبع" not in out and "كيف حالك" not in out and "لا يوجد" not in out
    assert "عامل إيه" in out and "مفيش" in out
