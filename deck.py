"""
Deck mode for TabletPad: runs the actions behind the tablet's macro keys.

Keys are defined in deck.json (edit it to change any key). The tablet only
sends a key's id; the action itself is looked up here, so only actions written
in deck.json can run.

Action types ("do"):
  keys    press a shortcut, e.g. "ctrl+shift+esc", "win+d", "playpause"
  text    type a piece of text
  app     open an app by (part of) its Start-menu name, e.g. "SketchUp"
  open    open a file or folder, e.g. "D:\\Claude"
  url     open a web address or ms-settings: page
  lock / sleep / screens_off / mute / mic_mute
  plan    switch the Windows power plan whose name contains the text
  multi   run several steps in order ("steps": [...]; {"do":"wait","ms":500})
  timer   (handled on the tablet) countdown, "minutes": 25
"""
import glob
import json
import os
import re
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "lib"))
CONFIG_PATH = os.path.join(HERE, "deck.json")
IS_WINDOWS = sys.platform == "win32"
NO_WINDOW = 0x08000000 if IS_WINDOWS else 0
log = print

# ---------------------------------------------------------------- keyboard / mouse

VK = {"ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "esc": 0x1B, "enter": 0x0D,
      "tab": 0x09, "space": 0x20, "backspace": 0x08, "delete": 0x2E, "insert": 0x2D,
      "printscreen": 0x2C, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
      "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "plus": 0xBB, "minus": 0xBD,
      "volup": 0xAF, "voldown": 0xAE, "volmute": 0xAD, "playpause": 0xB3, "next": 0xB0,
      "prev": 0xB1, "stop": 0xB2}
for _i in range(26):
    VK[chr(97 + _i)] = 0x41 + _i
for _i in range(10):
    VK[str(_i)] = 0x30 + _i
for _i in range(1, 13):
    VK["f%d" % _i] = 0x6F + _i
EXTENDED = {0x2E, 0x2D, 0x24, 0x23, 0x21, 0x22, 0x25, 0x26, 0x27, 0x28, 0x5B}

if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    ULONG_PTR = ctypes.c_size_t

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]

    class _U(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _U)]

    def _send(inp):
        user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))

    def _key(vk, up=False, scan=0, flags=0):
        inp = INPUT(type=1)
        f = flags | (0x0002 if up else 0) | (0x0001 if vk in EXTENDED else 0)
        inp.u.ki = KEYBDINPUT(vk, scan, f, 0, 0)
        _send(inp)

    def wheel(clicks):
        inp = INPUT(type=0)
        inp.u.mi = MOUSEINPUT(0, 0, ctypes.c_ulong(int(120 * clicks)).value, 0x0800, 0, 0)
        _send(inp)

    def type_text(text):
        for ch in text:
            if ch == "\n":
                _key(0x0D); _key(0x0D, up=True)
                continue
            data = ch.encode("utf-16-le")
            for i in range(0, len(data), 2):
                code = data[i] | (data[i + 1] << 8)
                _key(0, scan=code, flags=0x0004)
                _key(0, up=True, scan=code, flags=0x0004)
else:
    def _key(vk, up=False, scan=0, flags=0):
        log("key %#x %s" % (vk, "up" if up else "down"))

    def wheel(clicks):
        log("wheel %s" % clicks)

    def type_text(text):
        log("type %r" % text)


def send_combo(combo):
    names = [n.strip().lower() for n in combo.split("+") if n.strip()]
    vks = []
    for n in names:
        if n not in VK:
            raise ValueError("unknown key '%s'" % n)
        vks.append(VK[n])
    for v in vks:
        _key(v)
    for v in reversed(vks):
        _key(v, up=True)


# ---------------------------------------------------------------- audio (pycaw)

def _audio(fn):
    """Run a Core Audio call on this thread (COM must be initialised per thread)."""
    try:
        import comtypes
        from pycaw.pycaw import AudioUtilities
    except Exception as e:
        raise RuntimeError("audio control unavailable (%s)" % e)
    comtypes.CoInitialize()
    try:
        return fn(AudioUtilities)
    finally:
        comtypes.CoUninitialize()


def _mic(AU):
    return AU.CreateDevice(AU.GetMicrophone())


def get_audio_state():
    def f(AU):
        sp, mic = AU.GetSpeakers(), _mic(AU)
        return {"volume": round(sp.volume_percent), "muted": bool(sp.EndpointVolume.GetMute()),
                "mic": round(mic.volume_percent), "mic_muted": bool(mic.EndpointVolume.GetMute())}
    return _audio(f)


def toggle_mute(which):
    def f(AU):
        dev = _mic(AU) if which == "mic" else AU.GetSpeakers()
        ev = dev.EndpointVolume
        new = not bool(ev.GetMute())
        ev.SetMute(new, None)
        return new
    return _audio(f)


def set_level(which, percent):
    def f(AU):
        dev = _mic(AU) if which == "mic" else AU.GetSpeakers()
        dev.volume_percent = float(percent)
    _audio(f)


# ---------------------------------------------------------------- brightness (built-in screen)

_brightness = {"value": None}


def _ps(cmd, timeout=8):
    try:
        return subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True,
                              text=True, timeout=timeout, creationflags=NO_WINDOW).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def read_brightness():
    out = _ps("(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness).CurrentBrightness")
    try:
        _brightness["value"] = int(out.split()[0])
    except (ValueError, IndexError):
        _brightness["value"] = None
    return _brightness["value"]


_bright_lock = threading.Lock()
_bright_pending = [None]


def set_brightness(v):
    """Apply the latest requested brightness (drags send many values; only the last matters)."""
    _bright_pending[0] = int(max(0, min(100, float(v))))
    _brightness["value"] = _bright_pending[0]
    if not _bright_lock.acquire(False):
        return
    try:
        while _bright_pending[0] is not None:
            val, _bright_pending[0] = _bright_pending[0], None
            _ps("(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods)"
                ".WmiSetBrightness(1,%d)" % val)
    finally:
        _bright_lock.release()


# ---------------------------------------------------------------- apps

_app_cache = {"lnk": None, "store": None}


def _shortcuts():
    if _app_cache["lnk"] is None:
        roots = [os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), r"Microsoft\Windows\Start Menu\Programs"),
                 os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs"),
                 os.path.join(os.environ.get("PUBLIC", r"C:\Users\Public"), "Desktop"),
                 os.path.join(os.path.expanduser("~"), "Desktop"),
                 os.path.join(os.path.expanduser("~"), "OneDrive", "Desktop")]
        found = []
        for r in roots:
            found += glob.glob(os.path.join(r, "**", "*.lnk"), recursive=True)
        _app_cache["lnk"] = found
    return _app_cache["lnk"]


def _store_apps():
    if _app_cache["store"] is None:
        out = _ps("Get-StartApps | ConvertTo-Json -Compress", timeout=20)
        try:
            data = json.loads(out) if out else []
            _app_cache["store"] = data if isinstance(data, list) else [data]
        except ValueError:
            _app_cache["store"] = []
    return _app_cache["store"]


def _score(name, query):
    n, q = name.lower(), query.lower()
    if q not in n:
        return None
    bad = ("uninstall", "readme", "help", "manual", "license", "release notes", "website")
    if any(b in n for b in bad):
        return None
    return len(n)  # shorter = closer match


def launch_app(query):
    best = None
    for p in _shortcuts():
        s = _score(os.path.splitext(os.path.basename(p))[0], query)
        if s is not None and (best is None or s < best[0]):
            best = (s, p)
    if best:
        os.startfile(best[1])
        return "Opened " + os.path.splitext(os.path.basename(best[1]))[0]
    for a in _store_apps():
        s = _score(a.get("Name", ""), query)
        if s is not None and (best is None or s < best[0]):
            best = (s, a)
    if best:
        subprocess.Popen(["explorer.exe", "shell:AppsFolder\\" + best[1]["AppID"]], creationflags=NO_WINDOW)
        return "Opened " + best[1]["Name"]
    raise RuntimeError("App not found: " + query)


# ---------------------------------------------------------------- power plan

def set_plan(query):
    out = subprocess.run(["powercfg", "/list"], capture_output=True, text=True,
                         creationflags=NO_WINDOW).stdout
    for m in re.finditer(r"([0-9a-fA-F-]{36})\s+\((.*?)\)", out):
        if query.lower() in m.group(2).lower():
            subprocess.run(["powercfg", "/setactive", m.group(1)], creationflags=NO_WINDOW)
            return "Power plan: " + m.group(2)
    raise RuntimeError("No power plan matching '%s'" % query)


# ---------------------------------------------------------------- config + running keys

_config = {"data": None, "mtime": 0, "keys": {}}


def load_config():
    """Read deck.json (re-read automatically when the file changes) and give every key an id."""
    try:
        mt = os.path.getmtime(CONFIG_PATH)
    except OSError:
        return {}
    if _config["data"] is None or mt != _config["mtime"]:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            data = json.load(f)
        keys = {}

        def tag(k, kid):
            if isinstance(k, dict):
                k["id"] = kid
                keys[kid] = k

        for lname, lay in data.get("layouts", {}).items():
            for pi, page in enumerate(lay.get("pages", [])):
                for ki, k in enumerate(page.get("keys", [])):
                    tag(k, "%s.%d.%d" % (lname, pi, ki))
            if "big" in lay:
                tag(lay["big"], lname + ".big")
        _config.update(data=data, mtime=mt, keys=keys)
    return _config["data"]


def run_spec(k):
    do = k.get("do")
    if do == "keys":
        send_combo(k["keys"]); return k.get("label", "")
    if do == "text":
        type_text(k["text"]); return "Typed"
    if do == "app":
        return launch_app(k["app"])
    if do == "open":
        p = os.path.expandvars(os.path.expanduser(k["path"]))
        os.startfile(p); return "Opened " + p
    if do == "url":
        os.startfile(k["url"]); return "Opened"
    if do == "lock":
        ctypes.windll.user32.LockWorkStation(); return "Locked"
    if do == "screens_off":
        ctypes.windll.user32.PostMessageW(0xFFFF, 0x0112, 0xF170, 2); return "Screens off"
    if do == "sleep":
        threading.Timer(1.0, lambda: ctypes.windll.powrprof.SetSuspendState(0, 0, 0)).start()
        return "Going to sleep"
    if do == "mute":
        return "Sound muted" if toggle_mute("speakers") else "Sound on"
    if do == "mic_mute":
        return "Mic muted" if toggle_mute("mic") else "Mic on"
    if do == "plan":
        return set_plan(k["plan"])
    if do == "wait":
        time.sleep(k.get("ms", 500) / 1000.0); return ""
    if do == "multi":
        done = []
        for step in k.get("steps", []):
            r = run_spec(step)
            if r:
                done.append(r)
        return " \u2192 ".join(done) or "Done"
    raise RuntimeError("Unknown action: %s" % do)


def act(key_id):
    load_config()
    k = _config["keys"].get(key_id)
    if not k:
        return {"ok": False, "msg": "Unknown key"}
    try:
        msg = run_spec(k)
        log("Deck: %s -> %s" % (k.get("label"), msg))
        return {"ok": True, "msg": msg}
    except Exception as e:
        log("Deck: %s FAILED: %s" % (k.get("label"), e))
        return {"ok": False, "msg": str(e)}


def dial(name, value):
    try:
        if name in ("volume", "mic"):
            set_level("mic" if name == "mic" else "speakers", value)
        elif name == "brightness":
            threading.Thread(target=set_brightness, args=(value,), daemon=True).start()
        elif name == "zoom":           # relative: +n zooms in, -n zooms out (Ctrl + mouse wheel)
            n = int(value)
            if n:
                _key(VK["ctrl"]); wheel(n); _key(VK["ctrl"], up=True)
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "msg": str(e)}


def state():
    s = {}
    try:
        s.update(get_audio_state())
    except Exception as e:
        s["audio_error"] = str(e)
    s["brightness"] = _brightness["value"]
    return s


def start(logger=None):
    global log
    if logger:
        log = logger
    if IS_WINDOWS:
        threading.Thread(target=read_brightness, daemon=True).start()
        threading.Thread(target=_shortcuts, daemon=True).start()
        threading.Thread(target=_store_apps, daemon=True).start()
