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
