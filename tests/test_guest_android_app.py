"""Guest onboarding (name + age) and the native Android chat app sources."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_guest_name_age_creates_isolated_account_and_chat(client):
    r = client.post("/api/users/guest", json={"name": "يوسف إسلام", "age": 15})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["guest"] is True and data["display_name"] == "يوسف إسلام"
    assert data["age"] == 15 and data["token"]
    headers = {"Authorization": f"Bearer {data['token']}"}
    me = client.get("/api/users/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["display_name"] == "يوسف إسلام" and me.json()["age"] == 15
    chat = client.post("/api/chat", json={"message": "سلام"}, headers=headers)
    assert chat.status_code == 200, chat.text
    assert chat.json()["answer"] and chat.json()["conversation_id"]
    # Another guest cannot read the first guest's conversation.
    other = client.post("/api/users/guest", json={"name": "ضيف تاني", "age": 20}).json()
    oh = {"Authorization": f"Bearer {other['token']}"}
    cid = chat.json()["conversation_id"]
    assert client.get(f"/api/conversations/{cid}", headers=oh).status_code == 404


def test_guest_validation(client):
    assert client.post("/api/users/guest", json={"name": "ي", "age": 15}).status_code == 422
    assert client.post("/api/users/guest", json={"name": "يوسف", "age": 2}).status_code == 422
    assert client.post("/api/users/guest", json={"name": "يوسف", "age": 999}).status_code == 422


def test_android_app_is_native_chat_first():
    base = ROOT / "android-app" / "app" / "src" / "main"
    manifest = (base / "AndroidManifest.xml").read_text(encoding="utf-8")
    main = (base / "java/com/youssefai/app/MainActivity.java").read_text(encoding="utf-8")
    assert 'android:label="X AI"' in manifest and "android.webkit" not in main
    assert "اسمك إيه؟" in main and "سنك كام؟" in main and "ابدأ" in main
    assert "/api/users/guest" in main and "/api/chat" in main
    assert "railway.app" not in main
    assert "رابط السيرفر" in main
    assert "التحكم في التليفون" in main  # settings section, not first screen
    assert (base / "res/mipmap-xxxhdpi/ic_launcher.png").is_file()


def test_permission_asked_only_when_needed():
    main = (ROOT / "android-app/app/src/main/java/com/youssefai/app"
            / "MainActivity.java").read_text(encoding="utf-8")
    assert "needsPhoneControl" in main
    assert "افتح الإعدادات" in main
    assert "محتاج إذن التحكم مرة واحدة" in main
