"""Android hardening that can be checked without the SDK: manifest and code."""

import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NS = "{http://schemas.android.com/apk/res/android}"


def test_cleartext_is_loopback_only():
    manifest = ET.parse(ROOT / "phone/app/AndroidManifest.xml").getroot()
    app = manifest.find("application")
    assert app.get(f"{NS}usesCleartextTraffic") is None
    assert app.get(f"{NS}networkSecurityConfig") == "@xml/network_security_config"
    assert app.get(f"{NS}allowBackup") == "false"
    config = ET.parse(ROOT / "phone/app/res/xml/network_security_config.xml").getroot()
    base = config.find("base-config")
    assert base.get("cleartextTrafficPermitted") == "false"
    domains = [d.text for d in config.find("domain-config").findall("domain")]
    assert domains == ["127.0.0.1", "localhost"]


def test_webview_cannot_navigate_away_with_its_bridges():
    java = (ROOT / "phone/app/java/com/youssefai/phone/MainActivity.java").read_text(encoding="utf-8")
    assert "shouldOverrideUrlLoading" in java
    assert '"127.0.0.1".equals(host)' in java
    assert "ACTION_VIEW" in java
    assert "setAllowFileAccess(false)" in java
    assert "setAllowContentAccess(false)" in java
