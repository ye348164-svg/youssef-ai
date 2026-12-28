"""Check that a tool result is really what the step asked for.

A tool that returns without raising has not necessarily done anything: a write
can report success and leave no file, a read can return an empty string, a list
can come back as a string. Each check here looks at the world the tool was
supposed to change, not at the tool's own claim.
"""

from pathlib import Path

from ..tools.workspace import resolve_path


def verify_result(tool: str, args: dict, output) -> tuple[bool, str]:
    """Return (ok, reason). A reason is always safe to show: no arguments, no content."""
    try:
        if tool == "workspace_write":
            return _verify_write(args, output)
        if tool == "workspace_read":
            return _verify_read(output)
        if tool == "workspace_list":
            return _verify_list(output)
        if tool == "calculator":
            return _verify_calculation(output)
        if tool == "web_fetch":
            return _verify_fetch(output)
        if tool == "memory_search":
            return _verify_memory_search(output)
        if tool == "memory_save":
            return _verify_memory_save(output)
        if tool == "code_search":
            return _verify_code_search(output)
        if tool == "code_test":
            return _verify_code_test(output)
        if tool == "project_scaffold":
            return _verify_scaffold(output)
        if tool == "project_build":
            return _verify_build(output)
        if tool == "workspace_zip":
            return _verify_zip(output)
        if tool == "project_verify":
            if isinstance(output, dict) and output.get("ok") is True:
                return True, "every project check passed"
            return False, "project checks failed"
        if tool == "media_info":
            return _verify_media_info(output)
        if tool == "chart_svg":
            return _verify_chart(args, output)
        if tool in ("video_slideshow", "video_generate", "text_video"):
            return _verify_video(args, output)
        if tool == "device_status":
            return _verify_device_status(output)
        if tool == "web_search":
            return _verify_web_search(args, output)
        if tool == "reminder_create":
            return _verify_reminder_create(args, output)
        if tool == "reminder_list":
            return _verify_reminder_list(output)
        if tool == "csv_create":
            return _verify_csv_create(args, output)
        if tool == "csv_summary":
            return _verify_csv_summary(args, output)
        if tool == "image_poster":
            return _verify_poster(args, output)
        if tool == "phone_command":
            return _verify_phone_command(args, output)
        if tool == "text_extract":
            return _verify_text_extract(args, output)
    except Exception as exc:  # noqa: BLE001 - a failed check is a failed step, never a crash
        return False, f"the result could not be verified ({type(exc).__name__})"
    if output is None:
        return False, "the tool returned nothing"
    return True, "the tool returned a result"


def _verify_write(args: dict, output) -> tuple[bool, str]:
    path = args.get("path")
    if not isinstance(path, str) or not path:
        return False, "the write did not name a file"
    target = resolve_path(path)
    if not Path(target).exists():
        return False, "the write reported success but the file is not there"
    expected = args.get("content")
    if not isinstance(expected, str) or expected == "":
        return False, "the write carried no content, so the file would be empty"
    on_disk = Path(target).read_text(encoding="utf-8", errors="replace")
    if on_disk != expected:
        return False, "the file on disk does not match what was written"
    return True, "the file is there with the expected content"


def _verify_read(output) -> tuple[bool, str]:
    if not isinstance(output, str):
        return False, "the read did not return text"
    return True, "the read returned text"


def _verify_list(output) -> tuple[bool, str]:
    if isinstance(output, dict):
        entries = output.get("entries")
        if isinstance(entries, list) and output.get("count") == len(entries):
            return True, "the listing returned entries that match its own count"
        return False, "the listing did not return a consistent entries list"
    if isinstance(output, list):
        return True, "the listing returned a list"
    return False, "the listing did not return a list"


def _verify_calculation(output) -> tuple[bool, str]:
    if isinstance(output, bool) or output is None:
        return False, "the calculator returned no number"
    if not isinstance(output, (int, float)):
        return False, "the calculator did not return a number"
    return True, "the calculator returned a number"


def _verify_fetch(output) -> tuple[bool, str]:
    if not isinstance(output, dict):
        return False, "the fetch did not return a page"
    status = output.get("status")
    if not isinstance(status, int) or not 200 <= status < 400:
        return False, "the fetch did not return a successful status"
    if not isinstance(output.get("text"), str):
        return False, "the fetch returned no readable text"
    if not isinstance(output.get("url"), str) or not output["url"]:
        return False, "the fetch did not name the page it read"
    return True, "the page was fetched and its text extracted"


def _verify_memory_search(output) -> tuple[bool, str]:
    if not isinstance(output, dict) or not isinstance(output.get("results"), list):
        return False, "the memory search did not return a result list"
    if output.get("count") != len(output["results"]):
        return False, "the memory search count does not match its results"
    return True, "the memory search returned a consistent result list"


def _verify_memory_save(output) -> tuple[bool, str]:
    if not isinstance(output, dict):
        return False, "the memory save did not report an outcome"
    if output.get("saved") is True and isinstance(output.get("id"), int):
        return True, "the memory was stored"
    if output.get("duplicate_of") is not None:
        return True, "the memory already existed and was not stored twice"
    return False, "the memory was not stored"


def _verify_code_search(output) -> tuple[bool, str]:
    if not isinstance(output, dict) or not isinstance(output.get("matches"), list):
        return False, "the code search did not return matches"
    if output.get("count") != len(output["matches"]):
        return False, "the code search count does not match its matches"
    return True, "the code search returned consistent matches"


def _verify_code_test(output) -> tuple[bool, str]:
    if not isinstance(output, dict) or not isinstance(output.get("exit_code"), int):
        return False, "the test run did not report an exit code"
    if output["exit_code"] != 0:
        return False, f"the test suite failed with exit code {output['exit_code']}"
    return True, "the test suite passed"


def _verify_scaffold(output) -> tuple[bool, str]:
    if not isinstance(output, dict) or not output.get("files"):
        return False, "the scaffold did not report files"
    for relative in output["files"]:
        if not Path(resolve_path(relative)).is_file():
            return False, "a scaffolded file is not on disk"
    return True, "every scaffolded file is on disk"


def _verify_build(output) -> tuple[bool, str]:
    if not isinstance(output, dict) or not output.get("files"):
        return False, "the build did not report files"
    for relative in output["files"]:
        if not Path(resolve_path(relative)).is_file():
            return False, "a built file is not on disk"
    if not (output.get("tests") or {}).get("ok"):
        return False, "the build did not pass its tests"
    if output.get("zip") and not Path(resolve_path(output["zip"])).is_file():
        return False, "the delivery ZIP is not on disk"
    return True, "multi-file project built, tested and on disk"


def _verify_zip(output) -> tuple[bool, str]:
    import zipfile

    if not isinstance(output, dict) or not output.get("zip"):
        return False, "the zip tool did not report a ZIP"
    target = Path(resolve_path(output["zip"]))
    if not target.is_file() or target.stat().st_size == 0:
        return False, "the ZIP is not on disk"
    try:
        with zipfile.ZipFile(target) as archive:
            if archive.testzip() is not None or not archive.namelist():
                return False, "the ZIP is corrupt or empty"
    except zipfile.BadZipFile:
        return False, "the ZIP is corrupt"
    return True, "the ZIP is valid and downloadable"


def _verify_media_info(output) -> tuple[bool, str]:
    if not isinstance(output, dict) or not output.get("kind"):
        return False, "the media inspection did not identify the file"
    return True, "the file was identified from its bytes"


def _verify_chart(args: dict, output) -> tuple[bool, str]:
    path = args.get("path")
    if not isinstance(path, str) or not Path(resolve_path(path)).is_file():
        return False, "the chart file is not on disk"
    if not isinstance(output, dict) or not output.get("points"):
        return False, "the chart did not report its points"
    return True, "the chart file is on disk"


def _verify_video(args: dict, output) -> tuple[bool, str]:
    path = args.get("output")
    if not isinstance(path, str) or not Path(resolve_path(path)).is_file():
        return False, "the video file is not on disk"
    target = Path(resolve_path(path))
    if target.stat().st_size == 0:
        return False, "the video file is empty"
    with target.open("rb") as handle:
        head = handle.read(12)
    if len(head) < 12 or head[4:8] != b"ftyp":
        return False, "the video file is not a real MP4"
    return True, "the video file is a real MP4 on disk"


def _verify_device_status(output) -> tuple[bool, str]:
    if not isinstance(output, dict) or not output:
        return False, "the environment probe returned nothing"
    return True, "the environment was probed"


# ---------------------------------------------------------- practical tools
# The practical tools (app.tools.practical) used to fall through to "the tool
# returned a result". Each check below re-reads the world the tool changed:
# the file on disk, the reminder row, the queued phone command.

def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _verify_web_search(args: dict, output) -> tuple[bool, str]:
    from urllib.parse import urlsplit

    if not isinstance(output, dict) or not isinstance(output.get("results"), list):
        return False, "the web search did not return a result list"
    results = output["results"]
    if output.get("count") != len(results):
        return False, "the web search count does not match its results"
    query = args.get("query")
    if isinstance(query, str) and query.strip() and \
            str(output.get("query") or "").strip() != query.strip():
        return False, "the web search answered a different query"
    limit = args.get("limit")
    if _is_int(limit) and len(results) > max(1, min(limit, 10)):
        return False, "the web search returned more results than asked"
    for result in results:
        if not isinstance(result, dict):
            return False, "a web search result was not an object"
        if not isinstance(result.get("title"), str):
            return False, "a web search result had no title"
        parts = urlsplit(str(result.get("url") or ""))
        if parts.scheme not in ("http", "https") or not parts.hostname \
                or parts.username or parts.password:
            return False, "a web search result had no safe link"
        if "snippet" in result and not isinstance(result["snippet"], str):
            return False, "a web search result had a malformed snippet"
    return True, "the web search returned consistent results with safe links"


def _current_user_id():
    try:
        from ..users import current_user_id

        return current_user_id()
    except Exception:
        return None


def _verify_reminder_create(args: dict, output) -> tuple[bool, str]:
    if not isinstance(output, dict) or output.get("saved") is not True:
        return False, "the reminder did not report being saved"
    if not _is_int(output.get("id")) or output["id"] <= 0:
        return False, "the reminder did not report a stored id"
    title = str(args.get("title") or "").strip()
    if title and str(output.get("title") or "").strip() != title:
        return False, "the saved reminder has a different title"
    # The row itself, for this user, with the title the step asked for
    # (stored truncated to 300 chars by the tool).
    from ..db import connect

    with connect() as c:
        row = c.execute(
            "SELECT title, due FROM reminders WHERE id=? AND user_id IS ?",
            (output["id"], _current_user_id()),
        ).fetchone()
    if row is None:
        return False, "the reminder is not stored for this user"
    if title and row["title"] != title[:300]:
        return False, "the stored reminder has a different title"
    due = str(args.get("due") or "")
    if due and str(row["due"] or "") != due[:80]:
        return False, "the stored reminder has a different due value"
    return True, "the reminder row is stored for this user"


def _verify_reminder_list(output) -> tuple[bool, str]:
    if not isinstance(output, dict) or not isinstance(output.get("reminders"), list):
        return False, "the reminder list did not return reminders"
    if output.get("count") != len(output["reminders"]):
        return False, "the reminder count does not match its list"
    for reminder in output["reminders"]:
        if not isinstance(reminder, dict) or not _is_int(reminder.get("id")) \
                or not isinstance(reminder.get("title"), str):
            return False, "a listed reminder was malformed"
    return True, "the reminder list is consistent"


def _read_csv_rows(path: str):
    import csv
    import io

    target = Path(resolve_path(path))
    if not target.is_file():
        return None, None
    text = target.read_text(encoding="utf-8-sig", errors="replace")
    return target, list(csv.reader(io.StringIO(text)))


def _expected_csv_rows(data) -> list:
    rows = []
    for line in str(data or "").replace(";", ",").splitlines():
        cells = [cell.strip() for cell in line.split(",")]
        if any(cells):
            rows.append(cells)
    return rows


def _verify_csv_create(args: dict, output) -> tuple[bool, str]:
    path = args.get("path")
    if not isinstance(path, str) or not path.lower().endswith(".csv"):
        return False, "the CSV step did not name a .csv file"
    if not isinstance(output, dict) or output.get("path") != path:
        return False, "the CSV tool reported a different file"
    target, rows = _read_csv_rows(path)
    if target is None or not rows:
        return False, "the CSV file is not on disk"
    if output.get("rows") != len(rows):
        return False, "the CSV row count does not match the file"
    if output.get("columns") != max(len(row) for row in rows):
        return False, "the CSV column count does not match the file"
    if output.get("bytes") != target.stat().st_size:
        return False, "the CSV byte count does not match the file"
    expected = _expected_csv_rows(args.get("data"))
    if expected and rows != expected:
        return False, "the CSV on disk does not match the data that was asked for"
    return True, "the CSV file is on disk with the requested rows"


def _verify_csv_summary(args: dict, output) -> tuple[bool, str]:
    path = args.get("path")
    if not isinstance(path, str) or not path:
        return False, "the CSV summary did not name a file"
    if not isinstance(output, dict) or output.get("path") != path:
        return False, "the CSV summary reported a different file"
    _target, rows = _read_csv_rows(path)
    if rows is None:
        return False, "the summarized CSV is not on disk"
    if not rows:
        if output.get("rows") == 0 and output.get("columns") == 0:
            return True, "the empty CSV was summarized as empty"
        return False, "the CSV summary does not match the empty file"
    header = rows[0]
    if output.get("rows") != len(rows) - 1 or output.get("columns") != len(header):
        return False, "the CSV summary dimensions do not match the file"
    if output.get("header") != header:
        return False, "the CSV summary header does not match the file"
    numeric = output.get("numeric")
    if not isinstance(numeric, dict):
        return False, "the CSV summary had no numeric analysis"
    for index, name in enumerate(header):
        values = []
        for row in rows[1:]:
            if index < len(row):
                try:
                    values.append(float(row[index].replace(",", "")))
                except ValueError:
                    pass
        key = name or f"column_{index + 1}"
        if not values:
            if key in numeric:
                return False, "the CSV summary invented a numeric column"
            continue
        stats = numeric.get(key)
        if not isinstance(stats, dict) or stats.get("count") != len(values) \
                or abs(float(stats.get("sum", 0)) - sum(values)) > 1e-9 \
                or abs(float(stats.get("min", 0)) - min(values)) > 1e-9 \
                or abs(float(stats.get("max", 0)) - max(values)) > 1e-9:
            return False, "the CSV summary numbers do not match the file"
    return True, "the CSV summary matches the file on disk"


def _verify_poster(args: dict, output) -> tuple[bool, str]:
    import html as _html

    path = args.get("path")
    if not isinstance(path, str) or not path.lower().endswith(".svg"):
        return False, "the poster step did not name a .svg file"
    if not isinstance(output, dict) or output.get("path") != path \
            or output.get("format") != "svg":
        return False, "the poster tool reported a different file"
    target = Path(resolve_path(path))
    if not target.is_file() or target.stat().st_size == 0:
        return False, "the poster file is not on disk"
    if output.get("bytes") != target.stat().st_size:
        return False, "the poster byte count does not match the file"
    svg = target.read_text(encoding="utf-8", errors="replace")
    if "<svg" not in svg or "</svg>" not in svg:
        return False, "the poster file is not an SVG image"
    title = str(args.get("title") or "").strip()
    if title and _html.escape(title[:90]) not in svg:
        return False, "the poster does not carry the requested title"
    if not _is_int(output.get("width")) or not _is_int(output.get("height")) \
            or output["width"] <= 0 or output["height"] <= 0:
        return False, "the poster did not report real dimensions"
    return True, "the poster SVG is on disk with the requested title"


_PHONE_TYPES = {"open": "open_app", "open_app": "open_app",
                "send": "send_message", "send_message": "send_message",
                "type": "type_text", "type_text": "type_text",
                "back": "back", "home": "home"}


def _verify_phone_command(args: dict, output) -> tuple[bool, str]:
    if not isinstance(output, dict) or not isinstance(output.get("command_id"), str) \
            or not output["command_id"]:
        return False, "the phone command was not queued with an id"
    status = output.get("status")
    if status not in ("pending", "awaiting_confirmation"):
        return False, "the phone command was not left pending or awaiting confirmation"
    if output.get("needs_confirmation") is not (status == "awaiting_confirmation"):
        return False, "the phone command confirmation flag is inconsistent"
    # The queued row itself: this user's command, the asked-for type, and a
    # status that has not failed/cancelled/expired since it was queued.
    import json as _json

    from ..db import connect

    user_id = str(_current_user_id() or "local")
    with connect() as c:
        row = c.execute(
            "SELECT type, payload, status FROM phone_commands "
            "WHERE id=? AND user_id=?",
            (output["command_id"], user_id),
        ).fetchone()
    if row is None:
        return False, "the phone command is not queued for this user"
    expected_type = _PHONE_TYPES.get(str(args.get("action") or "").strip().lower())
    if expected_type and row["type"] != expected_type:
        return False, "the queued phone command has a different type"
    if row["status"] in ("failed", "cancelled", "expired"):
        return False, "the queued phone command already failed or was cancelled"
    app = str(args.get("app") or "").strip()
    if app and expected_type in ("open_app", "send_message"):
        try:
            payload = _json.loads(row["payload"] or "{}")
        except ValueError:
            payload = {}
        if str(payload.get("app") or "") != app:
            return False, "the queued phone command names a different app"
    return True, "the phone command is queued for the paired phone"


def _verify_text_extract(args: dict, output) -> tuple[bool, str]:
    path = args.get("path")
    if not isinstance(output, dict) or output.get("path") != path:
        return False, "the text extraction reported a different file"
    if not isinstance(path, str) or not Path(resolve_path(path)).is_file():
        return False, "the extracted file is not on disk"
    text = output.get("text")
    if not isinstance(text, str) or not _is_int(output.get("characters")):
        return False, "the text extraction returned no text"
    if output["characters"] < len(text):
        return False, "the text extraction character count is inconsistent"
    if output.get("truncated") is False and output["characters"] != len(text):
        return False, "the text extraction claims no truncation but dropped text"
    return True, "the extracted text is consistent with its source file"
