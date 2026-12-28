"""eFootball screen understanding + safe Division workflow support.

Honest scope:

* This module *understands supplied screens*: label/element lists from
  the paired companion's accessibility/OCR output, and screenshot PNGs
  (decoded with the stdlib; OCR only if ``tesseract`` is installed).
  It classifies the screen (home / division / lobby / in-match / shop
  / unknown), locates the Division target with coordinates when the
  observation carries them, and recommends the next *human-confirmed*
  step. It never taps by itself.
* **No autonomous match play, no anti-detection, no protection
  bypass.** Playing online matches by automation violates the game's
  terms and risks an account ban; that is not implemented and
  ``independent_play`` is always ``False``. Even menu navigation
  assistance is not risk-free: no one can promise "no ban". The safe
  design here is per-tap explicit confirmation, stop-before-match,
  and a hard stop on in-match / purchase screens.
* **Self-play study** = offline analysis of screenshots/labels the
  user supplies (state, what a human should look at, training plan).
  The human plays; the agent coaches from evidence, it does not play.
"""

from __future__ import annotations

import hashlib
import shutil
import struct
import subprocess
import zlib

# Screen-state keyword sets (English + Arabic UI labels).
_STATES = {
    "in_match": ["kick off", "half time", "full time", "pause menu",
                 "substitutions", "match plan", "الشوط", "تبديلات"],
    "division": ["division", "divisions", "promotion", "relegation",
                 "phase", "الدرجة", "الدوري", "الصعود"],
    "match_lobby": ["matchmaking", "searching for opponent",
                    "connecting", "جاري البحث", "الاتصال"],
    "shop": ["shop", "store", "coins", "purchase", "المتجر", "عملات"],
    "home": ["home", "events", "campaign", "my team", "contract",
             "الرئيسية", "الأحداث", "فريقي"],
}
# Never recommend tapping these, whatever the workflow wants.
FORBIDDEN_LABELS = [
    "buy", "purchase", "pay", "coins", "checkout", "subscribe",
    "شراء", "ادفع", "اشتراك", "تأكيد الشراء",
]
DIVISION_LABELS = ["division", "divisions", "الدرجة", "الدوري"]


def _norm_elements(elements, labels, screen):
    out = []
    for el in elements or []:
        if not isinstance(el, dict):
            continue
        label = str(el.get("label") or el.get("text") or "").strip()[:120]
        if not label:
            continue
        item = {"label": label,
                "confidence": el.get("confidence")}
        box = el.get("bbox") or el.get("bounds")
        x, y = el.get("x"), el.get("y")
        if box and len(box) == 4:
            x = (float(box[0]) + float(box[2])) / 2
            y = (float(box[1]) + float(box[3])) / 2
            item["bbox"] = [float(v) for v in box]
        if x is not None and y is not None:
            x, y = float(x), float(y)
            # Normalise pixel coordinates when a screen size is known.
            if screen and (x > 1.5 or y > 1.5):
                x = x / max(1, float(screen.get("width", 1)))
                y = y / max(1, float(screen.get("height", 1)))
            item["center"] = {"x": round(min(max(x, 0.0), 1.0), 4),
                              "y": round(min(max(y, 0.0), 1.0), 4)}
        out.append(item)
    for label in labels or []:
        text = str(label).strip()[:120]
        if text and not any(e["label"] == text for e in out):
            out.append({"label": text, "confidence": None})
    return out[:200]


def analyze_observation(labels=None, elements=None, screen=None,
                        target_label="Division") -> dict:
    """Classify a supplied screen observation; recommend, never tap."""
    els = _norm_elements(elements, labels, screen)
    texts = [e["label"].lower() for e in els]
    joined = " | ".join(texts)

    scores = {}
    for state, keywords in _STATES.items():
        scores[state] = sum(1 for kw in keywords if kw in joined)
    # In-match evidence wins over everything: automation stops there.
    if scores["in_match"]:
        state = "in_match"
    else:
        state = max(scores, key=scores.get) if max(scores.values()) \
            else "unknown"

    target = (target_label or "Division").strip().lower()
    target_el = next(
        (e for e in els
         if target in e["label"].lower()
         or any(d in e["label"].lower() for d in DIVISION_LABELS)),
        None)
    forbidden = [e["label"] for e in els
                 if any(f in e["label"].lower() for f in FORBIDDEN_LABELS)]

    if state == "in_match":
        action, reason = "stop", (
            "in-match screen: no automation; the human plays. "
            "Automated online play risks an account ban.")
    elif forbidden:
        # A "Shop" menu button alone is not a purchase screen; actual
        # buy/pay/coins elements are the hard stop.
        action, reason = "stop", (
            "purchase elements present "
            f"({forbidden}); never tap these automatically.")
    elif target_el is not None and state != "division":
        action, reason = "tap_target_after_confirmation", (
            f"target {target_el['label']!r} observed; a tap may be "
            "queued only with its own explicit confirmation.")
    elif state == "division":
        action, reason = "verify", (
            "already on a Division screen; verify phase/rank from the "
            "observation, then stop before matchmaking unless the "
            "human starts it.")
    elif state == "match_lobby":
        action, reason = "stop", (
            "matchmaking/lobby: stop; starting or playing a match is "
            "the human's action.")
    else:
        action, reason = "observe_again", (
            "target label not observed; capture a fresh screen "
            "observation instead of guessing a tap.")

    confidence = ("high" if scores.get(state, 0) >= 2 else
                  "medium" if scores.get(state, 0) == 1 else "low")
    next_human_ar = {
        "stop": "وقف هنا: الشاشة دي ما ينفعش معاها أتمتة؛ العب/قرر بنفسك.",
        "tap_target_after_confirmation":
            "لو متأكد إن ده زرار Division، أكد الدوسة بنفسك مرة واحدة.",
        "verify": "راجع مرحلة Division ونقطك، وابدأ الماتش بنفسك لما تجهز.",
        "observe_again": "خد ملاحظة شاشة أوضح؛ مفيش دوسة بالتخمين.",
    }[action]
    return {
        "screen_state": state,
        "confidence": confidence,
        "next_human_step_ar": next_human_ar,
        "state_scores": scores,
        "elements": els,
        "target": ({"label": target_el["label"],
                    "center": target_el.get("center"),
                    "confidence": target_el.get("confidence")}
                   if target_el else None),
        "target_found": target_el is not None,
        "forbidden_elements": forbidden,
        "recommended_action": action,
        "reason": reason,
        "independent_play": False,
        "ban_risk_note": "no automation here can promise 'no ban'; "
                         "per-tap confirmation + stop-before-match "
                         "reduces risk, it does not erase it",
    }


# ------------------------------------------------------- PNG screenshot
def _decode_png(data: bytes):
    """Minimal stdlib PNG decoder: 8-bit gray/RGB/RGBA, non-interlaced.

    Returns (width, height, rows-of-RGB-bytes sampled) or raises
    ValueError with the reason — a screenshot we cannot decode is
    reported, not guessed at.
    """
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("not a PNG file")
    pos, idat, header = 8, b"", None
    palette = None
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        kind = data[pos + 4:pos + 8]
        chunk = data[pos + 8:pos + 8 + length]
        if kind == b"IHDR":
            header = struct.unpack(">IIBBBBB", chunk[:13])
        elif kind == b"PLTE":
            palette = chunk
        elif kind == b"IDAT":
            idat += chunk
        elif kind == b"IEND":
            break
        pos += 12 + length
    if header is None:
        raise ValueError("PNG has no IHDR")
    width, height, depth, color, _c, _f, interlace = header
    if depth != 8 or interlace:
        raise ValueError(
            f"unsupported PNG (bit_depth={depth}, interlace={interlace}); "
            "8-bit non-interlaced only")
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color)
    if channels is None:
        raise ValueError(f"unsupported PNG color type {color}")
    raw = zlib.decompress(idat)
    stride = width * channels
    rows, prev, offset = [], bytearray(stride), 0
    for _y in range(height):
        ftype = raw[offset]
        line = bytearray(raw[offset + 1:offset + 1 + stride])
        offset += 1 + stride
        for i in range(stride):
            left = line[i - channels] if i >= channels else 0
            up = prev[i]
            up_left = prev[i - channels] if i >= channels else 0
            if ftype == 1:
                line[i] = (line[i] + left) & 0xFF
            elif ftype == 2:
                line[i] = (line[i] + up) & 0xFF
            elif ftype == 3:
                line[i] = (line[i] + (left + up) // 2) & 0xFF
            elif ftype == 4:
                p = left + up - up_left
                pa, pb, pc = abs(p - left), abs(p - up), abs(p - up_left)
                pred = left if pa <= pb and pa <= pc else \
                    up if pb <= pc else up_left
                line[i] = (line[i] + pred) & 0xFF
            elif ftype != 0:
                raise ValueError(f"unsupported PNG filter {ftype}")
        rows.append(bytes(line))
        prev = line
    return width, height, channels, color, palette, rows


def analyze_screenshot(png: bytes) -> dict:
    """Pixel-level understanding of a supplied screenshot.

    OCR runs only when tesseract is actually installed; otherwise the
    result says so and label understanding must come from the
    companion. Green-pitch ratio is a heuristic signal for an
    in-match screen, labelled as a heuristic, not proof.
    """
    width, height, channels, color, palette, rows = _decode_png(png)
    step_x = max(1, width // 160)
    step_y = max(1, height // 160)
    total = green = bright = 0
    sum_rgb = [0, 0, 0]
    for y in range(0, height, step_y):
        row = rows[y]
        for x in range(0, width, step_x):
            i = x * channels
            if color == 3 and palette:
                idx = row[i] * 3
                r, g, b = palette[idx:idx + 3]
            elif channels == 1:
                r = g = b = row[i]
            else:
                r, g, b = row[i], row[i + 1], row[i + 2]
            total += 1
            sum_rgb[0] += r
            sum_rgb[1] += g
            sum_rgb[2] += b
            if g > 90 and g > r + 25 and g > b + 25:
                green += 1
            if r + g + b > 600:
                bright += 1
    green_ratio = round(green / total, 4) if total else 0
    ocr = {"available": bool(shutil.which("tesseract")), "labels": []}
    if ocr["available"]:
        try:
            result = subprocess.run(
                ["tesseract", "stdin", "stdout", "--psm", "11"],
                input=png, capture_output=True, timeout=30)
            ocr["labels"] = [ln.strip()[:120] for ln in
                             result.stdout.decode("utf-8", "replace")
                             .splitlines() if ln.strip()][:100]
        except (OSError, subprocess.TimeoutExpired) as exc:
            ocr["error"] = str(exc)
    analysis = analyze_observation(labels=ocr["labels"])
    likely_in_match = green_ratio > 0.35
    return {
        "width": width, "height": height,
        "sha256": hashlib.sha256(png).hexdigest(),
        "mean_rgb": [round(s / total) if total else 0 for s in sum_rgb],
        "green_pitch_ratio": green_ratio,
        "bright_ratio": round(bright / total, 4) if total else 0,
        "likely_in_match_heuristic": likely_in_match,
        "heuristic_note": "green ratio >0.35 suggests a pitch view; "
                          "it is a signal, not proof of match state",
        "ocr": ocr,
        "label_analysis": analysis,
        "independent_play": False,
    }


def study(observation: dict) -> dict:
    """Offline coaching from evidence. The human plays, always."""
    state = observation.get("screen_state", "unknown")
    advice = {
        "home": ["Open Division manually or confirm the Division tap; "
                 "check team condition/arrows before queueing."],
        "division": ["Read phase + points needed for promotion; play "
                     "when focused, stop after two straight losses "
                     "instead of tilting."],
        "match_lobby": ["Match is starting: human hands on controls. "
                        "Decide formation/instructions now."],
        "in_match": ["No automation. Review after: chances created vs "
                     "conceded, where goals came from, stamina subs "
                     "around minute 60-70."],
        "shop": ["Do not spend to chase Division; squad/team play "
                 "matters more than packs."],
        "unknown": ["Supply a clearer screenshot/labels; no advice is "
                    "invented from an unread screen."],
    }.get(state, [])
    advice_ar = {
        "home": ["راجع حالة اللعيبة والأسهم قبل Division."],
        "division": ["شوف فاضلك كام نقطة على الصعود، العب وانت مركز، ووقف بعد خسارتين ورا بعض."],
        "match_lobby": ["الماتش بيبدأ: ايدك انت على التحكم."],
        "in_match": ["مفيش أتمتة جوه الماتش؛ راجع بعد الماتش وبدل المجهدين حوالين الدقيقة 60-70."],
        "shop": ["ما تصرفش عشان تلحق Division."],
        "unknown": ["ابعت ملاحظة أوضح؛ مش هنخترع نصيحة."],
    }.get(state, [])
    return {
        "screen_state": state,
        "advice_for_human": advice,
        "advice_for_human_ar": advice_ar,
        "training_plan": [
            "Practice vs AI / training mode for passing patterns and "
            "finishing (manual play, no automation).",
            "Division sessions: short blocks, review one replay per "
            "session, note one repeatable mistake to fix next time.",
            "Track results yourself (W/D/L, goals for/against) so "
            "progress is evidence, not a claim.",
        ],
        "automation_policy": {
            "independent_play": False,
            "match_automation": "not implemented; online-match "
                                "automation risks a ban",
            "menu_navigation": "per-tap human confirmation, "
                               "stop-before-match, hard stop on "
                               "in-match/purchase screens",
            "no_ban_guarantee": True,
        },
    }
