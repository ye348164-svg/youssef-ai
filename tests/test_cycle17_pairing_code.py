"""Cycle 17: visible create-pairing-code flow in app and web settings."""
import re
from pathlib import Path

from app import config

ROOT = Path(__file__).resolve().parents[1]


def test_registered_user_can_create_six_digit_pairing_code(client, monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "public")
    guest = client.post("/api/users/guest", json={"name": "pair-user", "age": 20})
    assert guest.status_code == 200, guest.text
    headers = {"Authorization": f"Bearer {guest.json()['token']}"}

    created = client.post("/api/phone/pairing", headers=headers, json={})
    assert created.status_code == 200, created.text
    body = created.json()
    assert re.fullmatch(r"\d{6}", body["code"])
    assert body["expires_in_seconds"] == 600

    paired = client.post(
        "/api/phone/pair", json={"code": body["code"], "name": "test phone"}
    )
    assert paired.status_code == 200, paired.text
    assert paired.json()["device_token"]


def test_android_settings_has_create_show_copy_then_pair():
    java = (
        ROOT / "android-app/app/src/main/java/com/youssefai/app/MainActivity.java"
    ).read_text(encoding="utf-8")
    for needle in (
        "إنشاء رمز إقران",
        '"/api/phone/pairing"',
        '"Bearer " + Store.session(this)',
        "pairingCode.setText(created)",
        "الرمز صالح لمدة",
        "نسخ الرمز",
        "ClipboardManager",
        "رمز الإقران (6 أرقام)",
        "اقرن التليفون",
    ):
        assert needle in java
    assert java.index("إنشاء رمز إقران") < java.index("رمز الإقران (6 أرقام)")
    assert java.index("رمز الإقران (6 أرقام)") < java.index(
        'primaryButton("اقرن التليفون")'
    )


def test_web_settings_has_create_show_copy_then_pair(client):
    html = client.get("/").text
    for needle in (
        'id="phone-pairing-create"',
        "إنشاء رمز إقران",
        "fetch('/api/phone/pairing'",
        'id="phone-pairing-code"',
        "font-size:52px",
        'id="phone-pairing-expiry"',
        'id="phone-pairing-copy"',
        "نسخ الرمز",
        'id="phone-pairing-input"',
        'id="phone-pair"',
        "اقرن التليفون",
    ):
        assert needle in html
    assert html.index('id="phone-pairing-create"') < html.index(
        'id="phone-pairing-input"'
    )
    assert html.index('id="phone-pairing-input"') < html.index('id="phone-pair"')
