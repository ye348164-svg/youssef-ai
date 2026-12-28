"""Real virtual-computer runtime + virtual-Android probe/control.

What is real here (stdlib only, free, no paid service):

* **Software framebuffer** — an actual RGB pixel buffer rendered on the
  server from the session's real state (terminal scrollback, fetched
  browser page, workspace files, mouse position, active view) and
  PNG-encoded with zlib. Clicking the taskbar switches views; typing
  goes to the terminal PTY or the browser address bar. It is a real,
  viewable, interactive screen — of this session, not a stock image.
* **X11 + Chromium GUI** — when ``Xvfb`` + ``ffmpeg`` (x11grab) +
  Chromium + ``xdotool`` exist and the X11/browser opt-ins are set, a
  real X server and a real Chromium window run per owner session.
  The actual screen is captured to PNG and mouse/keyboard input is
  injected into X with xdotool, so clicking/typing in the frame
  really drives the browser. GUI navigation only accepts public
  http(s) hosts (resolved addresses must be globally routable).
* **Terminal** — a real PTY running ``/bin/sh`` in the user's isolated
  workspace, scrubbed environment, rlimits. Interactive shell is code
  execution, so it is double-gated: ``VIRTUAL_TERMINAL_ENABLED=1``
  (operator opt-in) AND owner-or-local (enforced by the route). On the
  public server a regular account never gets a shell.
* **Browser** — navigation really fetches the page through the
  SSRF-safe web tool when web access is explicitly enabled, and the
  fetched title/text become the browser view state. There is no
  Chromium rendering unless a browser binary exists (probe reports
  it); page *layout* is not rendered, readable text is.
* **Virtual Android phone** — probed honestly: KVM, adb, emulator,
  Java, SDK/system images, RAM/disk. If (and only if) an emulator/AVD
  or adb device is actually present and ``VIRTUAL_ANDROID_ENABLED=1``,
  it can be started headless and driven/screenshot via adb. On free
  hosting (no /dev/kvm, no SDK, ~512MB-1GB RAM) that is not possible
  and the probe says exactly which pieces are missing instead of
  pretending an Android phone exists. eFootball additionally needs an
  ARM-capable image/Play services; an x86 emulator is not a promise
  the game runs, and automating it risks the account (see
  ``app.efootball_vision``).
"""

from __future__ import annotations

import hashlib
import json
import ipaddress
import os
import platform
import re
import shutil
import signal
import socket
import struct
import subprocess
import threading
import time
import uuid
import zlib
from urllib.parse import urlparse
from pathlib import Path

from . import config

SESSION_TTL_SECONDS = 1800
MAX_SESSIONS_GLOBAL = 4
MAX_TERMINAL_BYTES = 262_144
DEFAULT_WIDTH, DEFAULT_HEIGHT = 1280, 720

# 8x8 bitmap glyphs for ASCII 32..126, 1bpp rows, derived from DejaVu
# Sans Mono (permissive license). Non-ASCII renders as '?' in the
# framebuffer; the JSON terminal/browser channels carry full Unicode.
_FONT_HEX = (
    "00000000000000000000303030303000000038383800000000002828fc38fc50"
    "000010785070381c0000e0a0e8305c140000704060f49cc80000303030000000"
    "0010102020202020002020101010101000004830304800000000003030fc3030"
    "0000000000000000000000000000300000000000000000000000081810102020"
    "0000304848784848000070101010101000007848081030600000704808380848"
    "000018381858fc18000078407008080800003860407848480000780818101020"
    "0000784848784848000070484878081800000000300000000000000030000000"
    "0000000c30c0300c00000000fc00fc00000000c0380c38c00000780818302000"
    "0000384c9ca4a4a4000030307848784c0000784848784c4c0000386840404068"
    "00007048484c4848000078404078404000007c404078404000003848c0dccc4c"
    "00004c4c4c7c4c4c0000783030303030000038080808089800004c5870705048"
    "00004040404040400000ccccfcb4848400004868687858580000784848cc4848"
    "0000784c4c784040000078484ccc4c4800007848487058480000704840300848"
    "0000fc303030303000004848484848480000cc484848783000008484b4fc7878"
    "00004c68303030480000cc483030303000007c08101020400030202020202020"
    "0000404020201010003010101010101000003078480000000000000000000000"
    "002030000000000000000000780878480040404078484c480000000038604060"
    "000808087848c848000000007848fc400018302078202020000000007848c848"
    "0040404078484848001000007010101000100000701010100040404048707058"
    "006020202020202000000000f8fcb4b400000000784848480000000078484848"
    "0000000078484c480000000078484848000000003c2020200000000078403808"
    "00002020f820202000000000484848480000000048486830000000008484fc78"
    "0000000048303078000000004c48683000000000780000200018303030603030"
    "003030303030303000603030301830300000000000649800"
)
_FONT = bytes.fromhex(_FONT_HEX)


class RuntimeError_(Exception):
    pass


class Blocked(RuntimeError_):
    """Capability honestly unavailable; ``blockers`` says why."""

    def __init__(self, message, blockers=None):
        super().__init__(message)
        self.blockers = list(blockers or [message])


# ------------------------------------------------------------------ probe
def _meminfo() -> dict:
    out = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, _, rest = line.partition(":")
            parts = rest.split()
            if parts and parts[0].isdigit():
                out[key] = int(parts[0]) * 1024
    except OSError:
        pass
    return out


def _which(*names):
    for name in names:
        path = shutil.which(name)
        if path:
            return path
    return None


def probe() -> dict:
    """Explicit capability probe. Never claims what is not present."""
    mem = _meminfo()
    try:
        disk_free = shutil.disk_usage(config.WORKSPACE_DIR
                                      if os.path.isdir(config.WORKSPACE_DIR)
                                      else ".").free
    except OSError:
        disk_free = 0
    xvfb = _which("Xvfb")
    ffmpeg = _which("ffmpeg")
    browser = _which("chromium", "chromium-browser", "google-chrome",
                     "google-chrome-stable", "firefox")
    chromium = _which("chromium", "chromium-browser", "google-chrome",
                      "google-chrome-stable")
    xdotool = _which("xdotool")
    docker = _which("docker", "podman")
    waydroid = _which("waydroid")
    binder = any(os.path.exists(x) for x in
                 ("/dev/binder", "/dev/binderfs/binder"))
    adb = _which("adb")
    emulator = _which("emulator")
    java = _which("java")
    sdk = os.getenv("ANDROID_HOME") or os.getenv("ANDROID_SDK_ROOT") or ""
    system_images = []
    if sdk and os.path.isdir(sdk):
        system_images = [str(p) for p in
                         Path(sdk).glob("system-images/*/*/*")][:10]
    avds = []
    avd_home = Path(os.path.expanduser("~/.android/avd"))
    if avd_home.is_dir():
        avds = sorted(p.stem for p in avd_home.glob("*.ini"))
    kvm = os.path.exists("/dev/kvm") and os.access("/dev/kvm", os.R_OK | os.W_OK)
    mem_total = mem.get("MemTotal", 0)
    mem_avail = mem.get("MemAvailable", 0)

    android_blockers = []
    if not kvm:
        android_blockers.append(
            "no usable /dev/kvm: hardware acceleration unavailable, "
            "software emulation of Android is impractically slow")
    if not emulator:
        android_blockers.append("Android emulator binary not installed")
    if not adb:
        android_blockers.append("adb not installed")
    if not java:
        android_blockers.append("Java runtime not installed (SDK tools need it)")
    if not system_images:
        android_blockers.append("no Android system image installed")
    if not avds:
        android_blockers.append("no AVD (virtual device definition) created")
    if mem_total and mem_total < 3 * 1024**3:
        android_blockers.append(
            f"RAM {mem_total // 1024**2}MB total: an emulator + eFootball "
            "needs roughly 3GB+ free, free tiers give far less")
    if disk_free < 6 * 1024**3:
        android_blockers.append(
            f"disk free {disk_free // 1024**2}MB: SDK+system image+AVD "
            "needs roughly 6GB+")
    if platform.machine() not in ("x86_64", "AMD64", "aarch64", "arm64"):
        android_blockers.append(f"unsupported CPU arch {platform.machine()}")
    android_possible = not android_blockers

    x11_possible = bool(xvfb and ffmpeg)
    return {
        "host": {
            "arch": platform.machine(), "os": platform.system(),
            "cpu_count": os.cpu_count(),
            "ram_total_mb": mem_total // 1024**2 if mem_total else None,
            "ram_available_mb": mem_avail // 1024**2 if mem_avail else None,
            "disk_free_mb": disk_free // 1024**2,
            "kvm": kvm,
        },
        "virtual_computer": {
            "software_framebuffer": True,
            "framebuffer_note": "real RGB buffer rendered from live "
                                "session state, PNG over HTTP; ASCII "
                                "glyphs in-frame, full Unicode in JSON",
            "x11_framebuffer": {
                "binaries_present": x11_possible,
                "enabled": bool(config.VIRTUAL_X11_ENABLED),
                "xvfb": xvfb, "ffmpeg_x11grab": ffmpeg,
                "blockers": ([] if x11_possible else
                             ["Xvfb and/or ffmpeg not installed"]) +
                            ([] if config.VIRTUAL_X11_ENABLED else
                             ["VIRTUAL_X11_ENABLED=1 not set"]),
                "input_injection": bool(xdotool),
                "xdotool": xdotool,
                "input_note": ("xdotool mouse/key injection into X"
                               if xdotool else
                               "xdotool not installed: X is view-only"),
            },
            "terminal_pty": {
                "enabled": bool(config.VIRTUAL_TERMINAL_ENABLED),
                "shell": _which("sh"),
                "gate": "VIRTUAL_TERMINAL_ENABLED=1 AND owner-or-local",
                "blockers": [] if config.VIRTUAL_TERMINAL_ENABLED else
                            ["VIRTUAL_TERMINAL_ENABLED=1 not set"],
            },
            "browser": {
                "rendering_binary": browser,
                "chromium_binary": chromium,
                "gui_enabled": bool(config.VIRTUAL_BROWSER_ENABLED),
                "gui_interactive": bool(chromium and xdotool and xvfb
                                        and ffmpeg),
                "gui_gate": "VIRTUAL_BROWSER_ENABLED=1 AND "
                            "VIRTUAL_X11_ENABLED=1 AND owner-or-local",
                "layout_rendering": bool(chromium),
                "fetch_and_text": bool(
                    config.WEB_ACCESS_ENABLED
                    or config.external_service_enabled("web")),
                "blockers": ([] if browser else
                             ["no Chromium/Firefox binary: pages are "
                              "fetched as readable text, not laid out"]) +
                            ([] if (config.WEB_ACCESS_ENABLED
                                    or config.external_service_enabled("web"))
                             else ["WEB_ACCESS_ENABLED=1 not set: "
                                   "navigation records state only"]) +
                            ([] if xdotool else
                             ["xdotool not installed: GUI input "
                              "injection unavailable"]) +
                            ([] if config.VIRTUAL_BROWSER_ENABLED else
                             ["VIRTUAL_BROWSER_ENABLED=1 not set"]),
            },
        },
        "virtual_phone_android": {
            "possible": android_possible,
            "enabled": bool(config.VIRTUAL_ANDROID_ENABLED),
            "adb": adb, "emulator": emulator, "java": java,
            "container_runtime": docker, "waydroid": waydroid,
            "binder_device": binder,
            "alternative_runtimes": {
                "redroid": {
                    "possible": bool(docker and binder and adb),
                    "note": "needs a privileged container + binder "
                            "kernel support; image is never pulled "
                            "silently (large download, operator opt-in)"},
                "waydroid": {
                    "possible": bool(waydroid and binder),
                    "note": "needs binder/ashmem kernel modules; "
                            "not available on ordinary free hosting"},
            },
            "sdk": sdk or None, "system_images": system_images,
            "avds": avds, "kvm": kvm,
            "blockers": android_blockers +
                        ([] if config.VIRTUAL_ANDROID_ENABLED else
                         ["VIRTUAL_ANDROID_ENABLED=1 not set"]),
            "partial_available": [
                "persisted virtual-phone state model + command queue "
                "(app.virtual_devices)",
                "screen understanding on supplied screenshots/labels "
                "(app.efootball_vision)",
                "paired physical phone via companion (app.phone_control)",
            ],
            "minimum_requirements": {
                "kvm": "/dev/kvm readable+writable (nested virtualization or bare metal)",
                "cpu": "x86_64 or arm64, 4 vCPU recommended",
                "ram_gb": 4, "disk_free_gb": 10,
                "software": "JDK 17, Android SDK cmdline-tools, emulator, platform-tools (adb), one system image, one AVD",
                "env": "VIRTUAL_ANDROID_ENABLED=1 and ANDROID_HOME set",
            },
            "hosting_options_researched": [
                {"option": "GitHub Actions ubuntu x64 (public repo)",
                 "kvm": True, "persistent": False,
                 "note": "free CI runners expose /dev/kvm; jobs are ephemeral (hours), so this proves boot/install/screenshot but is NOT a persistent phone; workflows permission was missing for this repo app"},
                {"option": "Oracle Always Free Ampere A1",
                 "kvm": False, "persistent": True,
                 "note": "ARM free shapes do not support nested virtualization/KVM; also card verification blocked signup earlier"},
                {"option": "Railway free trial (current)",
                 "kvm": False, "persistent": True,
                 "note": "container hosting, no /dev/kvm or binder, ~0.5GB RAM"},
                {"option": "Any VPS/bare-metal with nested virt enabled",
                 "kvm": True, "persistent": True,
                 "note": "minimum real persistent route; paid plans found, none free+no-card verified"},
            ],
            "efootball_note": "even with an emulator, eFootball is an "
                              "ARM/Play-services game; running it in an "
                              "x86 emulator is not guaranteed, and "
                              "automating online play risks a ban",
        },
        "free": True,
        "paid_services_required": [],
    }


# -------------------------------------------------------------------- PNG
def encode_png(width: int, height: int, rgb: bytes) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    stride = width * 3
    raw = b"".join(b"\x00" + rgb[y * stride:(y + 1) * stride]
                   for y in range(height))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height,
                                         8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6))
            + chunk(b"IEND", b""))


class Framebuffer:
    """A real RGB pixel buffer with rect/text drawing."""

    def __init__(self, width=DEFAULT_WIDTH, height=DEFAULT_HEIGHT):
        self.width = max(320, min(int(width), 1920))
        self.height = max(240, min(int(height), 1200))
        self.pixels = bytearray(self.width * self.height * 3)

    def fill(self, color):
        self.pixels[:] = bytes(color) * (self.width * self.height)

    def rect(self, x, y, w, h, color):
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(self.width, x + w), min(self.height, y + h)
        if x1 <= x0 or y1 <= y0:
            return
        row = bytes(color) * (x1 - x0)
        for yy in range(y0, y1):
            start = (yy * self.width + x0) * 3
            self.pixels[start:start + len(row)] = row

    def text(self, x, y, s, color=(230, 237, 243), scale=2):
        cx = x
        for ch in str(s):
            code = ord(ch)
            if code < 32 or code > 126:
                code = 63  # '?'
            glyph = _FONT[(code - 32) * 8:(code - 32) * 8 + 8]
            for gy in range(8):
                bits = glyph[gy]
                for gx in range(8):
                    if bits & (1 << (7 - gx)):
                        self.rect(cx + gx * scale, y + gy * scale,
                                  scale, scale, color)
            cx += 8 * scale + 2
        return cx

    def text_width(self, s, scale=2):
        return len(str(s)) * (8 * scale + 2)

    def png(self) -> bytes:
        return encode_png(self.width, self.height, bytes(self.pixels))

    def sha256(self) -> str:
        return hashlib.sha256(bytes(self.pixels)).hexdigest()


_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|\r")


def clean_terminal_text(raw: bytes) -> str:
    return _ANSI.sub("", raw.decode("utf-8", "replace"))


# ---------------------------------------------------------------- sessions
class ComputerSession:
    def __init__(self, user_id, width, height, workspace: Path):
        self.id = uuid.uuid4().hex
        self.user_id = str(user_id)
        self.workspace = workspace
        self.fb = Framebuffer(width, height)
        self.view = "terminal"  # terminal | browser | files
        self.mouse = {"x": 40, "y": 40}
        self.created_at = time.time()
        self.last_seen = time.time()
        self.lock = threading.Lock()
        # terminal
        self.term_proc = None
        self.term_master = None
        self.term_output = bytearray()
        self.term_seq = 0
        self.term_error = None
        # browser
        self.browser = {"url": "", "title": "", "text": "",
                        "status": None, "fetched": False,
                        "history": [], "error": None, "address_bar": "",
                        "gui_running": False}
        # x11
        self.xvfb_proc = None
        self.display = None
        self.x11_error = None
        # chromium GUI
        self.browser_proc = None
        self.browser_error = None
        self.gui_allowed = False

    # ---------------------------------------------------------- terminal
    def start_terminal(self):
        if self.term_proc and self.term_proc.poll() is None:
            return
        import pty
        import resource

        from .tools.sandbox import scrub_environment

        master, slave = pty.openpty()
        env = scrub_environment()
        env["TERM"] = "xterm-256color"
        if self.display:
            env["DISPLAY"] = f":{self.display}"

        def limits():
            os.setsid()
            for res, soft in ((resource.RLIMIT_CPU, 600),
                              (resource.RLIMIT_NOFILE, 256),
                              (resource.RLIMIT_FSIZE, 50 * 1024 * 1024)):
                try:
                    _s, hard = resource.getrlimit(res)
                    resource.setrlimit(
                        res, (soft, hard if hard != resource.RLIM_INFINITY
                              else soft))
                except (ValueError, OSError):
                    pass

        try:
            self.term_proc = subprocess.Popen(
                ["/bin/sh", "-i"], stdin=slave, stdout=slave,
                stderr=slave, cwd=str(self.workspace), env=env,
                preexec_fn=limits, close_fds=True)
        finally:
            os.close(slave)
        os.set_blocking(master, False)
        self.term_master = master
        threading.Thread(target=self._term_reader, daemon=True).start()

    def _term_reader(self):
        master = self.term_master
        while master is not None and self.term_master == master:
            try:
                import select
                ready, _, _ = select.select([master], [], [], 0.5)
                if not ready:
                    if self.term_proc and self.term_proc.poll() is not None:
                        break
                    continue
                data = os.read(master, 65536)
            except (OSError, TypeError, ValueError):
                break
            if not data:
                break
            with self.lock:
                self.term_output.extend(data)
                if len(self.term_output) > MAX_TERMINAL_BYTES:
                    del self.term_output[:-MAX_TERMINAL_BYTES]
                self.term_seq += len(data)

    def terminal_write(self, data: str):
        if self.term_master is None or not self.term_proc \
                or self.term_proc.poll() is not None:
            raise Blocked("terminal is not running in this session",
                          [self.term_error or
                           "start the session with terminal enabled "
                           "(owner-or-local + VIRTUAL_TERMINAL_ENABLED=1)"])
        os.write(self.term_master, data.encode()[:8192])

    def terminal_text(self, tail_lines=200):
        with self.lock:
            text = clean_terminal_text(bytes(self.term_output))
        return "\n".join(text.splitlines()[-tail_lines:])

    # --------------------------------------------------------------- x11
    def start_x11(self):
        if self.xvfb_proc and self.xvfb_proc.poll() is None:
            return
        xvfb = shutil.which("Xvfb")
        if not xvfb or not shutil.which("ffmpeg"):
            raise Blocked("X11 framebuffer unavailable",
                          probe()["virtual_computer"]
                          ["x11_framebuffer"]["blockers"])
        for display in range(90, 130):
            if os.path.exists(f"/tmp/.X{display}-lock"):
                continue
            proc = subprocess.Popen(
                [xvfb, f":{display}", "-screen", "0",
                 f"{self.fb.width}x{self.fb.height}x24", "-nolisten", "tcp"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True)
            socket = f"/tmp/.X11-unix/X{display}"
            for _ in range(50):
                if os.path.exists(socket) and proc.poll() is None:
                    self.xvfb_proc, self.display = proc, display
                    return
                if proc.poll() is not None:
                    break
                time.sleep(0.1)
            proc.kill()
        raise Blocked("could not start Xvfb on any free display")

    def x11_frame_png(self) -> bytes:
        if not self.display or not self.xvfb_proc \
                or self.xvfb_proc.poll() is not None:
            raise Blocked("X11 server is not running in this session",
                          [self.x11_error or
                           "enable VIRTUAL_X11_ENABLED=1 and restart "
                           "the session"])
        result = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error",
             "-f", "x11grab", "-video_size",
             f"{self.fb.width}x{self.fb.height}", "-i", f":{self.display}",
             "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
            capture_output=True, timeout=15)
        if result.returncode != 0 or not result.stdout.startswith(b"\x89PNG"):
            raise Blocked("x11grab capture failed",
                          [result.stderr.decode("utf-8", "replace")[:300]])
        return result.stdout


    # ------------------------------------------------------- chromium GUI
    def _xdotool(self, *args, timeout=10):
        tool = shutil.which("xdotool")
        if not tool or self.display is None:
            raise Blocked("GUI input injection unavailable",
                          ["xdotool and a running X11 display required"])
        env = dict(os.environ, DISPLAY=f":{self.display}")
        result = subprocess.run([tool, *args], capture_output=True,
                                timeout=timeout, env=env)
        if result.returncode != 0:
            raise Blocked("xdotool input failed",
                          [result.stderr.decode("utf-8", "replace")[:300]])
        return result

    @staticmethod
    def validate_public_url(url: str) -> str:
        """GUI browser may only reach public http(s) hosts.

        Every resolved address must be globally routable, so the
        virtual computer cannot be used to reach loopback/LAN/cloud
        metadata services. (Redirects inside Chromium remain a
        residual risk; GUI is owner-or-local gated for that reason.)
        """
        from . import virtual_devices as vd
        try:
            clean = vd._validate_url(url)
        except vd.VirtualDeviceError as exc:
            raise Blocked(str(exc), [str(exc)])
        host = urlparse(clean).hostname or ""
        if host.lower() in ("localhost",) or host.endswith(".local"):
            raise Blocked("GUI browser refuses local hosts", [host])
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            literal = None
        if literal is not None and not literal.is_global:
            raise Blocked("GUI browser refuses non-public addresses",
                          [host])
        try:
            infos = socket.getaddrinfo(host, None)
        except OSError as exc:
            raise Blocked("GUI browser cannot resolve host",
                          [f"{host}: {exc}"])
        addresses = {info[4][0] for info in infos}
        if not addresses:
            raise Blocked("GUI browser cannot resolve host", [host])
        for address in addresses:
            ip = ipaddress.ip_address(address)
            if not ip.is_global:
                raise Blocked(
                    "GUI browser refuses non-public addresses",
                    [f"{host} resolves to {address}"])
        return clean

    def start_browser_gui(self, url: str = "about:blank") -> dict:
        if not self.gui_allowed:
            raise Blocked("Chromium GUI is owner-or-local only",
                          ["regular public accounts get the fetched "
                           "text browser, never a GUI process"])
        if not config.VIRTUAL_BROWSER_ENABLED:
            raise Blocked("Chromium GUI not enabled",
                          ["VIRTUAL_BROWSER_ENABLED=1 not set"])
        if not config.VIRTUAL_X11_ENABLED:
            raise Blocked("Chromium GUI needs X11",
                          ["VIRTUAL_X11_ENABLED=1 not set"])
        chromium = _which("chromium", "chromium-browser",
                          "google-chrome", "google-chrome-stable")
        if not chromium or not shutil.which("xdotool"):
            raise Blocked("Chromium GUI binaries missing",
                          probe()["virtual_computer"]["browser"]
                          ["blockers"])
        if self.display is None or not self.xvfb_proc \
                or self.xvfb_proc.poll() is not None:
            self.start_x11()
        if url != "about:blank":
            url = self.validate_public_url(url)
        if self.browser_proc and self.browser_proc.poll() is None:
            if url != "about:blank":
                self._xdotool("key", "ctrl+l")
                self._xdotool("type", "--delay", "0", "--", url)
                self._xdotool("key", "Return")
                self.browser.update(url=url, address_bar=url)
            return self.state()
        profile = self.workspace / ".xai-browser-profile"
        if profile.is_symlink():
            raise Blocked("browser profile is a symlink; refusing", [])
        profile.mkdir(parents=True, exist_ok=True)
        home = self.workspace / ".xai-home"
        home.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, DISPLAY=f":{self.display}",
                   HOME=str(home))
        self.browser_proc = subprocess.Popen(
            [chromium, "--no-sandbox", "--disable-dev-shm-usage",
             "--disable-gpu", "--no-first-run",
             "--disable-extensions", "--mute-audio",
             f"--window-size={self.fb.width},{self.fb.height}",
             "--start-maximized",
             f"--user-data-dir={profile}", url],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=env, start_new_session=True)
        self.view = "browser"
        if url != "about:blank":
            self.browser.update(url=url, address_bar=url)
        self.browser_error = None
        return self.state()

    def gui_input(self, event: dict) -> dict:
        """Inject a real mouse/key event into the Chromium window."""
        if not self.browser_proc or self.browser_proc.poll() is not None:
            raise Blocked("Chromium GUI is not running",
                          [self.browser_error or
                           "start it via browser/start (owner-or-local)"])
        kind = str(event.get("type") or "")
        self.last_seen = time.time()
        if kind in ("mouse_move", "click", "right_click", "double_click"):
            x = max(0, min(int(event.get("x", 0)), self.fb.width - 1))
            y = max(0, min(int(event.get("y", 0)), self.fb.height - 1))
            self.mouse = {"x": x, "y": y}
            self._xdotool("mousemove", str(x), str(y))
            if kind != "mouse_move":
                button = "3" if kind == "right_click" else "1"
                args = ["click"]
                if kind == "double_click":
                    args += ["--repeat", "2"]
                self._xdotool(*args, button)
        elif kind == "scroll":
            delta = int(event.get("y", 0) or 0)
            button = "5" if delta >= 0 else "4"
            for _ in range(max(1, min(abs(delta) // 120 or 1, 10))):
                self._xdotool("click", button)
        elif kind == "text":
            self._xdotool("type", "--delay", "0", "--",
                          str(event.get("text") or "")[:4096])
        elif kind == "key":
            key = str(event.get("key") or "")
            mapping = {"Enter": "Return", "Backspace": "BackSpace",
                       "Tab": "Tab", "Escape": "Escape",
                       "ArrowUp": "Up", "ArrowDown": "Down",
                       "ArrowRight": "Right", "ArrowLeft": "Left",
                       "ctrl+l": "ctrl+l", "ctrl+t": "ctrl+t",
                       "ctrl+w": "ctrl+w", "ctrl+r": "ctrl+r",
                       "alt+Left": "alt+Left", "alt+Right": "alt+Right"}
            if key not in mapping and len(key) != 1:
                raise RuntimeError_(f"unsupported GUI key: {key}")
            self._xdotool("key", mapping.get(key, key))
        else:
            raise RuntimeError_(f"unknown GUI input type: {kind}")
        return {"ok": True, "view": self.view, "mouse": self.mouse,
                "browser_url": self.browser["url"]}

    # ----------------------------------------------------------- browser
    def navigate(self, url: str, fetch: bool = True) -> dict:
        from . import virtual_devices as vd
        clean = vd._validate_url(url)  # http(s), no credentials
        if self.browser["url"]:
            self.browser["history"] = (
                self.browser["history"] + [self.browser["url"]])[-50:]
        self.browser.update(url=clean, address_bar=clean, error=None,
                            fetched=False, title="", text="", status=None)
        self.view = "browser"
        if self.gui_allowed and config.VIRTUAL_BROWSER_ENABLED:
            try:
                self.start_browser_gui(clean)
                self.browser["gui_running"] = True
            except Blocked as exc:
                self.browser_error = "; ".join(exc.blockers)
                self.browser["gui_running"] = False
        if fetch:
            from .tools.base import ToolError
            from .tools.web import fetch_url
            try:
                page = fetch_url(clean)  # SSRF-safe; gate inside
            except ToolError as exc:
                self.browser["error"] = str(exc)
            else:
                self.browser.update(
                    url=page["url"], address_bar=page["url"],
                    title=page["title"], text=page["text"][:20000],
                    status=page["status"], fetched=True)
        return dict(self.browser)

    # ------------------------------------------------------------ render
    def render(self) -> Framebuffer:
        fb = self.fb
        fb.fill((13, 17, 23))
        # top bar
        fb.rect(0, 0, fb.width, 36, (22, 27, 34))
        fb.text(12, 10, "X AI Virtual Computer", (88, 166, 255), 2)
        clock = time.strftime("%H:%M:%S")
        fb.text(fb.width - fb.text_width(clock) - 12, 10, clock,
                (139, 148, 158), 2)
        # taskbar buttons (clickable regions, see handle_input)
        self._buttons = []
        x = 12
        for name, label in (("terminal", "Terminal"),
                            ("browser", "Browser"), ("files", "Files")):
            w = fb.text_width(label) + 24
            active = self.view == name
            fb.rect(x, fb.height - 44, w, 34,
                    (31, 111, 235) if active else (33, 38, 45))
            fb.text(x + 12, fb.height - 35, label, (255, 255, 255), 2)
            self._buttons.append((name, x, fb.height - 44, w, 34))
            x += w + 10
        status = (f"view={self.view} term="
                  f"{'on' if self.term_proc and self.term_proc.poll() is None else 'off'}"
                  f" x11={':' + str(self.display) if self.display else 'off'}")
        fb.text(x + 6, fb.height - 35, status, (139, 148, 158), 2)

        cols = max(20, (fb.width - 24) // 18)
        rows = max(5, (fb.height - 110) // 20)
        if self.view == "terminal":
            lines = self.terminal_text(rows).splitlines() or [
                "(terminal off: owner-or-local + "
                "VIRTUAL_TERMINAL_ENABLED=1 required)"]
            for i, line in enumerate(lines[-rows:]):
                fb.text(12, 48 + i * 20, line[:cols], (126, 231, 135), 2)
        elif self.view == "browser":
            fb.rect(12, 46, fb.width - 24, 34, (33, 38, 45))
            fb.text(20, 55, (self.browser["address_bar"]
                             or "type URL then Enter")[:cols],
                    (230, 237, 243), 2)
            head = self.browser["title"] or (
                f"HTTP {self.browser['status']}" if self.browser["status"]
                else "not fetched")
            fb.text(12, 92, head[:cols], (88, 166, 255), 2)
            body = self.browser["error"] or self.browser["text"] or \
                "(no page fetched yet)"
            wrapped = []
            for para in body.splitlines():
                while len(para) > cols:
                    wrapped.append(para[:cols])
                    para = para[cols:]
                wrapped.append(para)
            for i, line in enumerate(wrapped[:rows - 3]):
                fb.text(12, 120 + i * 20, line,
                        (248, 81, 73) if self.browser["error"]
                        else (201, 209, 217), 2)
        else:  # files: real workspace listing
            fb.text(12, 48, str(self.workspace)[:cols], (88, 166, 255), 2)
            try:
                entries = sorted(self.workspace.iterdir(),
                                 key=lambda p: p.name)[:rows - 2]
            except OSError:
                entries = []
            for i, entry in enumerate(entries):
                kind = "DIR " if entry.is_dir() else "FILE"
                size = "" if entry.is_dir() else f" {entry.stat().st_size}B"
                fb.text(12, 76 + i * 20,
                        f"{kind} {entry.name}{size}"[:cols],
                        (201, 209, 217), 2)
        # mouse cursor (real position state)
        mx, my = self.mouse["x"], self.mouse["y"]
        for i in range(14):
            fb.rect(mx, my + i, max(1, 10 - i // 2), 1, (255, 255, 255))
        return fb

    def handle_input(self, event: dict) -> dict:
        kind = str(event.get("type") or "")
        self.last_seen = time.time()
        if kind in ("mouse_move", "click"):
            x = max(0, min(int(event.get("x", 0)), self.fb.width - 1))
            y = max(0, min(int(event.get("y", 0)), self.fb.height - 1))
            self.mouse = {"x": x, "y": y}
            if kind == "click":
                self.render()  # refresh button geometry
                for name, bx, by, bw, bh in self._buttons:
                    if bx <= x < bx + bw and by <= y < by + bh:
                        self.view = name
                        break
            return {"view": self.view, "mouse": self.mouse}
        if kind == "text":
            text = str(event.get("text") or "")[:8192]
            if self.view == "terminal":
                self.terminal_write(text)
            elif self.view == "browser":
                self.browser["address_bar"] = (
                    self.browser["address_bar"] + text)[:2048]
            return {"view": self.view}
        if kind == "key":
            key = str(event.get("key") or "")
            if self.view == "browser":
                if key == "Enter":
                    url = self.browser["address_bar"].strip()
                    if url and "://" not in url:
                        url = "https://" + url
                    if url:
                        self.navigate(url)
                elif key == "Backspace":
                    self.browser["address_bar"] = \
                        self.browser["address_bar"][:-1]
                elif len(key) == 1:
                    self.browser["address_bar"] += key
            elif self.view == "terminal":
                mapping = {"Enter": "\r", "Backspace": "\x7f",
                           "Tab": "\t", "Escape": "\x1b",
                           "ArrowUp": "\x1b[A", "ArrowDown": "\x1b[B",
                           "ArrowRight": "\x1b[C", "ArrowLeft": "\x1b[D",
                           "ctrl-c": "\x03", "ctrl-d": "\x04"}
                self.terminal_write(mapping.get(key, key[:1]))
            return {"view": self.view, "browser_url": self.browser["url"]}
        raise RuntimeError_(f"unknown input type: {kind}")

    def state(self) -> dict:
        return {
            "id": self.id, "view": self.view, "mouse": self.mouse,
            "width": self.fb.width, "height": self.fb.height,
            "created_at": self.created_at, "last_seen": self.last_seen,
            "terminal": {
                "running": bool(self.term_proc
                                and self.term_proc.poll() is None),
                "pid": self.term_proc.pid if self.term_proc else None,
                "output_bytes_seq": self.term_seq,
                "error": self.term_error,
            },
            "browser": {k: v for k, v in self.browser.items()
                        if k != "text"} | {
                            "text_chars": len(self.browser["text"])},
            "x11": {"display": self.display, "error": self.x11_error},
            "chromium_gui": {
                "running": bool(self.browser_proc
                                and self.browser_proc.poll() is None),
                "pid": self.browser_proc.pid if self.browser_proc else None,
                "error": self.browser_error,
                "frame_source": "x11",
            },
            "framebuffer": "software (real session state); "
                           "?source=x11 for the X server frame",
        }

    def close(self):
        for proc in (self.browser_proc, self.term_proc, self.xvfb_proc):
            if proc and proc.poll() is None:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except (ProcessLookupError, PermissionError, OSError):
                    proc.terminate()
        if self.term_master is not None:
            try:
                os.close(self.term_master)
            except OSError:
                pass
            self.term_master = None


_SESSIONS: dict[str, ComputerSession] = {}
_SESSIONS_LOCK = threading.Lock()


def _reap():
    now = time.time()
    with _SESSIONS_LOCK:
        stale = [s for s in _SESSIONS.values()
                 if now - s.last_seen > SESSION_TTL_SECONDS]
        for s in stale:
            _SESSIONS.pop(s.id, None)
    for s in stale:
        s.close()


def start_session(user_id, *, width=DEFAULT_WIDTH, height=DEFAULT_HEIGHT,
                  terminal_allowed=False, x11_allowed=False,
                  browser_allowed=False) -> dict:
    """Start (or reuse the caller's live) virtual-computer session.

    ``terminal_allowed``/``x11_allowed`` are decided by the route
    (owner-or-local); the env opt-ins are checked here as well, so no
    caller can talk its way into a shell the operator did not enable.
    """
    from .tools.sandbox import workspace_root
    _reap()
    with _SESSIONS_LOCK:
        for s in _SESSIONS.values():
            if s.user_id == str(user_id):
                s.last_seen = time.time()
                s.gui_allowed = bool(browser_allowed)
                return s.state() | {"reused": True}
        if len(_SESSIONS) >= MAX_SESSIONS_GLOBAL:
            raise Blocked(
                "virtual-computer session cap reached on this server",
                [f"max {MAX_SESSIONS_GLOBAL} concurrent sessions "
                 "(free-tier RAM); close one or wait for TTL"])
        session = ComputerSession(user_id, width, height, workspace_root())
        session.gui_allowed = bool(browser_allowed)
        _SESSIONS[session.id] = session
    if x11_allowed and config.VIRTUAL_X11_ENABLED:
        try:
            session.start_x11()
        except Blocked as exc:
            session.x11_error = "; ".join(exc.blockers)
    elif x11_allowed:
        session.x11_error = "VIRTUAL_X11_ENABLED=1 not set"
    if terminal_allowed and config.VIRTUAL_TERMINAL_ENABLED:
        try:
            session.start_terminal()
        except OSError as exc:
            session.term_error = str(exc)
    elif terminal_allowed:
        session.term_error = "VIRTUAL_TERMINAL_ENABLED=1 not set"
    else:
        session.term_error = "terminal is owner-or-local only"
    return session.state() | {"reused": False}


def get_session(user_id, session_id) -> ComputerSession:
    _reap()
    with _SESSIONS_LOCK:
        session = _SESSIONS.get(session_id)
    if session is None or session.user_id != str(user_id):
        raise RuntimeError_("virtual-computer session not found")
    session.last_seen = time.time()
    return session


def close_session(user_id, session_id) -> bool:
    with _SESSIONS_LOCK:
        session = _SESSIONS.get(session_id)
        if session is None or session.user_id != str(user_id):
            return False
        _SESSIONS.pop(session_id, None)
    session.close()
    return True


# --------------------------------------------------------- Android (adb)
_ANDROID_PROC = {"proc": None, "avd": None}


def _adb_devices(timeout=10):
    """List adb devices without selecting or touching any device."""
    adb = shutil.which("adb")
    if not adb:
        raise Blocked("adb not installed",
                      probe()["virtual_phone_android"]["blockers"])
    result = subprocess.run([adb, "devices"], capture_output=True,
                            timeout=timeout)
    return result.stdout.decode("utf-8", "replace")


def _virtual_serial(devices=None):
    """Return one explicitly selected emulator serial, never a physical phone.

    This feature is for X AI's own virtual Android. Physical devices are
    deliberately excluded so a stale/misconfigured ADB connection cannot
    receive game or touch commands.
    """
    if devices is None:
        raw = _adb_devices()
        devices = []
        for line in raw.splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2:
                devices.append({"serial": parts[0], "state": parts[1]})
    online = [d["serial"] for d in devices
              if d.get("state") == "device"
              and str(d.get("serial", "")).startswith("emulator-")]
    configured = os.getenv("ANDROID_SERIAL", "").strip()
    if configured:
        if not configured.startswith("emulator-"):
            raise Blocked("ANDROID_SERIAL must identify an Android Emulator",
                          ["physical ADB devices are not controlled by the virtual-phone engine",
                           "set ANDROID_SERIAL to an emulator-NNNN serial"])
        if configured not in online:
            raise Blocked("configured Android Emulator is not online",
                          [f"ANDROID_SERIAL={configured}",
                           "start the AVD and wait until adb reports state=device"])
        return configured
    if len(online) > 1:
        raise Blocked("multiple Android emulators are connected; set ANDROID_SERIAL",
                      ["online emulators: " + ", ".join(online[:8]),
                       "set ANDROID_SERIAL to the intended emulator serial"])
    if not online:
        physical = [d.get("serial") for d in devices
                    if d.get("state") == "device"]
        extra = (["physical/non-emulator devices were detected but are intentionally ignored: "
                  + ", ".join(str(x) for x in physical[:8])] if physical else [])
        raise Blocked("no online virtual Android Emulator is connected",
                      ["start an AVD on a KVM-capable host"] + extra)
    return online[0]


def _adb(*args, timeout=20, binary=False):
    """Run adb only against one unambiguous Android Emulator serial."""
    adb = shutil.which("adb")
    if not adb:
        raise Blocked("adb not installed",
                      probe()["virtual_phone_android"]["blockers"])
    if args and args[0] == "devices":
        result = subprocess.run([adb, *args], capture_output=True,
                                timeout=timeout)
    else:
        serial = _virtual_serial()
        result = subprocess.run([adb, "-s", serial, *args],
                                capture_output=True, timeout=timeout)
    if binary:
        return result
    return {"returncode": result.returncode,
            "stdout": result.stdout.decode("utf-8", "replace")[:4000],
            "stderr": result.stderr.decode("utf-8", "replace")[:1000]}


def android_status() -> dict:
    info = probe()["virtual_phone_android"]
    devices = []
    if info["adb"]:
        raw = _adb_devices(timeout=10)
        for line in raw.splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2:
                devices.append({"serial": parts[0], "state": parts[1],
                                "kind": "emulator" if parts[0].startswith("emulator-")
                                else "physical_or_remote"})
    virtual_devices = [d for d in devices
                       if d["kind"] == "emulator" and d["state"] == "device"]
    selected = None
    selection_error = None
    try:
        selected = _virtual_serial(devices)
    except Blocked as exc:
        selection_error = str(exc)
    proc = _ANDROID_PROC["proc"]
    return info | {
        "devices": devices,
        "virtual_emulator_devices": virtual_devices,
        "selected_serial": selected,
        "selection_error": selection_error,
        "emulator_running": bool(proc and proc.poll() is None) or bool(virtual_devices),
        "avd": _ANDROID_PROC["avd"],
    }


def android_start(avd: str | None = None) -> dict:
    status = android_status()
    if status.get("selected_serial"):
        return status | {"reused": True,
                         "note": "the selected Android Emulator is already online"}
    if status.get("virtual_emulator_devices") and not status.get("selected_serial"):
        raise Blocked("multiple emulators or an ambiguous emulator selection",
                      [status.get("selection_error") or "set ANDROID_SERIAL"])
    info = probe()["virtual_phone_android"]
    if not config.VIRTUAL_ANDROID_ENABLED:
        raise Blocked("virtual Android not enabled",
                      ["VIRTUAL_ANDROID_ENABLED=1 not set"] +
                      info["blockers"])
    if not info["possible"]:
        raise Blocked("virtual Android cannot run on this host",
                      info["blockers"])
    chosen = avd or (info["avds"][0] if info["avds"] else None)
    if chosen not in info["avds"]:
        raise Blocked(f"AVD {chosen!r} does not exist",
                      [f"available AVDs: {info['avds']}"])
    if _ANDROID_PROC["proc"] and _ANDROID_PROC["proc"].poll() is None:
        return android_status() | {"reused": True}
    _ANDROID_PROC["proc"] = subprocess.Popen(
        [info["emulator"], "-avd", chosen, "-no-window", "-no-audio",
         "-gpu", "swiftshader_indirect", "-no-boot-anim"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True)
    _ANDROID_PROC["avd"] = chosen
    _save_android_state({"avd": chosen, "running": True})
    return android_status() | {
        "reused": False,
        "note": "boot takes minutes; poll status until an adb device "
                "is 'device' and sys.boot_completed=1"}


def android_stop() -> dict:
    proc = _ANDROID_PROC["proc"]
    stopped_by_adb = False
    if proc and proc.poll() is None:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            proc.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    proc.kill()
                except OSError:
                    pass
    else:
        # After an API/server restart the emulator may outlive its parent
        # process. Use the pinned emulator serial to stop only that AVD.
        try:
            status = android_status()
            if status.get("selected_serial"):
                _adb("emu", "kill", timeout=10)
                stopped_by_adb = True
        except (Blocked, OSError, subprocess.TimeoutExpired):
            pass
    _ANDROID_PROC["proc"] = None
    _ANDROID_PROC["avd"] = None
    _save_android_state({"running": False, "boot_completed": False})
    return android_status() | {"stopped_by_adb": stopped_by_adb}


def android_screenshot_png() -> bytes:
    status = android_status()
    if not status.get("selected_serial"):
        raise Blocked("no ready virtual Android Emulator over adb",
                      [status.get("selection_error") or "emulator not booted yet"])
    result = _adb("exec-out", "screencap", "-p", timeout=30, binary=True)
    if result.returncode != 0 or not result.stdout.startswith(b"\x89PNG"):
        raise Blocked("adb screencap failed",
                      [result.stderr.decode("utf-8", "replace")[:300]])
    return result.stdout


def android_input(action: str, **kw) -> dict:
    """Real adb input. Only reachable with a ready device (see above)."""
    status = android_status()
    if not status.get("selected_serial"):
        raise Blocked("no ready virtual Android Emulator over adb",
                      [status.get("selection_error") or "emulator not booted yet"])
    if action == "tap":
        args = ["shell", "input", "tap",
                str(int(kw["x"])), str(int(kw["y"]))]
    elif action == "swipe":
        args = ["shell", "input", "swipe", str(int(kw["x1"])),
                str(int(kw["y1"])), str(int(kw["x2"])), str(int(kw["y2"])),
                str(int(kw.get("ms", 300)))]
    elif action == "key":
        allowed = {"HOME", "BACK", "ENTER", "APP_SWITCH", "POWER"}
        key = str(kw.get("key", "")).upper()
        if key not in allowed:
            raise RuntimeError_(f"key must be one of {sorted(allowed)}")
        args = ["shell", "input", "keyevent", f"KEYCODE_{key}"]
    elif action == "open_app":
        from . import phone_control
        package = phone_control.resolve_app(str(kw.get("app", "")))["package"]
        if not package:
            raise RuntimeError_("unknown app package")
        args = ["shell", "monkey", "-p", package, "-c",
                "android.intent.category.LAUNCHER", "1"]
    else:
        raise RuntimeError_(f"unknown android input action: {action}")
    return _adb(*args, timeout=30)


# ------------------------------------------- persistent Android session
def _android_state_path() -> Path:
    base = Path(os.getenv("VIRTUAL_ANDROID_STATE_DIR")
                or (Path(config.WORKSPACE_DIR) / "virtual-android"))
    return base / "session.json"


def _save_android_state(extra: dict) -> dict:
    path = _android_state_path()
    state = {}
    try:
        state = json.loads(path.read_text())
    except (OSError, ValueError):
        state = {}
    state.update(extra)
    state["updated_at"] = int(time.time())
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state))
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(path)
    except OSError:
        pass
    return state


def android_saved_session() -> dict:
    """Session state that survives server restart (AVD, last actions)."""
    try:
        return json.loads(_android_state_path().read_text())
    except (OSError, ValueError):
        return {"avd": None, "note": "no saved virtual Android session yet"}


def android_boot_completed() -> dict:
    status = android_status()
    if not status.get("selected_serial"):
        return {"boot_completed": False, "devices": status["devices"],
                "blockers": [status.get("selection_error") or "no emulator"]}
    out = _adb("shell", "getprop", "sys.boot_completed", timeout=15)
    boot_flag = out["stdout"].strip() == "1"
    anim = _adb("shell", "getprop", "init.svc.bootanim", timeout=10)
    animation_stopped = anim["stdout"].strip() in ("", "stopped")
    done = boot_flag and animation_stopped
    _save_android_state({"boot_completed": done})
    return {"boot_completed": done, "boot_property": boot_flag,
            "boot_animation_stopped": animation_stopped,
            "devices": status["devices"]}


def android_install_apk(apk_path: str) -> dict:
    """Install a real APK from the server workspace onto the device."""
    status = android_status()
    if not status.get("selected_serial"):
        raise Blocked("no ready virtual Android Emulator over adb",
                      [status.get("selection_error") or "emulator not booted yet"])
    root = Path(config.WORKSPACE_DIR).resolve()
    target = (root / apk_path).resolve()
    if root not in target.parents or target.suffix.lower() != ".apk" \
            or not target.is_file():
        raise RuntimeError_("apk_path must be an existing .apk inside "
                            "the server workspace")
    result = _adb("install", "-r", str(target), timeout=180)
    ok = "Success" in result["stdout"]
    _save_android_state({"last_install": {"apk": target.name, "ok": ok}})
    return result | {"installed": ok, "apk": target.name}


def android_wait_for_boot(timeout_seconds: int = 180,
                          poll_interval: float = 2.0) -> dict:
    """Wait for the selected virtual emulator to finish booting.

    This is a bounded operator/API action; it never waits indefinitely.
    """
    timeout_seconds = max(1, min(int(timeout_seconds), 300))
    poll_interval = max(0.25, min(float(poll_interval), 5.0))
    deadline = time.monotonic() + timeout_seconds
    last = None
    while time.monotonic() < deadline:
        last = android_boot_completed()
        if last.get("boot_completed"):
            return last | {"timed_out": False}
        time.sleep(poll_interval)
    return (last or {"boot_completed": False}) | {
        "timed_out": True,
        "timeout_seconds": timeout_seconds,
    }


def android_launch_efootball() -> dict:
    """Launch the installed eFootball package; does not automate gameplay."""
    status = android_status()
    if not status.get("selected_serial"):
        raise Blocked("no ready virtual Android Emulator",
                      [status.get("selection_error") or "emulator unavailable"])
    packages = _adb("shell", "pm", "list", "packages", timeout=20)["stdout"]
    package = "jp.konami.pesam"
    if not any(line.strip() == f"package:{package}"
               for line in packages.splitlines()):
        raise Blocked("eFootball is not installed on the virtual device",
                      [f"install the official package {package} first"])
    result = _adb("shell", "monkey", "-p", package, "-c",
                  "android.intent.category.LAUNCHER", "1", timeout=45)
    ok = result["returncode"] == 0 and "No activities found" not in result["stdout"]
    _save_android_state({"last_efootball_launch": {
        "attempted": True, "command_ok": ok, "at": int(time.time())}})
    return result | {"launch_command_accepted": ok,
                     "gameplay_automated": False,
                     "note": "launch acceptance is not proof the game reached its main menu"}


def efootball_compatibility() -> dict:
    """Inspect a ready device; do not infer compatibility from an AVD name."""
    info = probe()["virtual_phone_android"]
    status = android_status()
    ready = bool(status.get("selected_serial"))
    installed = None
    abi_list = None
    play_services = None
    play_store = None
    model = None
    if ready:
        out = _adb("shell", "pm", "list", "packages",
                   "jp.konami.pesam", timeout=20)
        installed = any(line.strip() == "package:jp.konami.pesam"
                        for line in out["stdout"].splitlines())
        abi_list = _adb("shell", "getprop", "ro.product.cpu.abilist",
                        timeout=10)["stdout"].strip() or None
        model = _adb("shell", "getprop", "ro.product.model",
                     timeout=10)["stdout"].strip() or None
        packages = _adb("shell", "pm", "list", "packages", timeout=20)["stdout"]
        play_services = "package:com.google.android.gms" in packages
        play_store = "package:com.android.vending" in packages
    arm64_supported = ("arm64-v8a" in abi_list.split(",")) if abi_list else None
    blockers = list(info["blockers"])
    if ready and not arm64_supported:
        blockers.append("device does not report arm64-v8a; eFootball native ABI compatibility is unconfirmed")
    if ready and not play_services:
        blockers.append("Google Play services package not detected")
    if ready and not play_store:
        blockers.append("Google Play Store package not detected")
    if ready and installed is False:
        blockers.append("eFootball package jp.konami.pesam is not installed")
    return {
        "emulator_possible_here": info["possible"],
        "device_ready": bool(ready),
        "device_model": model,
        "device_abis": abi_list,
        "arm64_supported": arm64_supported,
        "google_play_services_detected": play_services,
        "google_play_store_detected": play_store,
        "efootball_installed": installed,
        "compatibility_confirmed": bool(ready and arm64_supported
                                         and play_services and play_store
                                         and installed),
        "blockers": blockers,
        "requirements": [
            "ARM64 ABI support or a verified compatible translation layer",
            "Google Play services and Play Store for supported account login",
            "4GB+ RAM and GPU acceleration for playable frame rates",
            "user signs in personally; no password handling, no 2FA bypass",
        ],
        "independent_online_play": False,
        "note": "Compatibility checks do not guarantee game launch. "
                "Menu navigation/coaching only; automating online matches "
                "or bypassing anti-cheat is not implemented.",
    }
