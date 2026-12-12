"""
PC vitals collector for TabletPad.

Reads CPU, RAM, disk, network and NVIDIA GPU stats once a second in the
background. Uses psutil when it is installed (Start TabletPad.bat installs it),
and falls back to basic Windows calls otherwise.

CPU temperature: Windows does not expose it to normal programs. If
LibreHardwareMonitor is running with its "Remote Web Server" turned on
(port 8085), the CPU temperature is read from it. Otherwise it shows as "--".
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request

IS_WINDOWS = sys.platform == "win32"
NO_WINDOW = 0x08000000 if IS_WINDOWS else 0

# psutil is bundled in the "lib" folder next to this file (no pip needed)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
try:
    import psutil
except ImportError:
    psutil = None


# ---------------------------------------------------------------- fallbacks

if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    class _FILETIME(ctypes.Structure):
        _fields_ = [("lo", wintypes.DWORD), ("hi", wintypes.DWORD)]

    class _MEMSTAT(ctypes.Structure):
        _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    def _ft(f):
        return (f.hi << 32) | f.lo

    _last_times = [None]

    def fallback_cpu_percent():
        idle, kern, user = _FILETIME(), _FILETIME(), _FILETIME()
        ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kern), ctypes.byref(user))
        now = (_ft(idle), _ft(kern), _ft(user))
        prev, _last_times[0] = _last_times[0], now
        if not prev:
            return 0.0
        d_idle = now[0] - prev[0]
        d_total = (now[1] - prev[1]) + (now[2] - prev[2])
        return max(0.0, min(100.0, 100.0 * (1 - d_idle / float(d_total)))) if d_total else 0.0

    def fallback_ram():
        m = _MEMSTAT()
        m.dwLength = ctypes.sizeof(_MEMSTAT)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        used = m.ullTotalPhys - m.ullAvailPhys
        return used, m.ullTotalPhys
else:
    def fallback_cpu_percent():
        return 0.0

    def fallback_ram():
        return 0, 1


def cpu_name():
    if IS_WINDOWS:
        try:
            import winreg
            k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                               r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
            return " ".join(winreg.QueryValueEx(k, "ProcessorNameString")[0].split())
        except OSError:
            pass
    return "CPU"


def system_model():
    if IS_WINDOWS:
        try:
            import winreg
            k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS")
            maker = winreg.QueryValueEx(k, "SystemManufacturer")[0]
            model = winreg.QueryValueEx(k, "SystemProductName")[0]
            return "%s %s" % (maker, model)
        except OSError:
            pass
    return "unknown"


OVERLAYS = {
    "961cc777-2547-4f9d-8174-7d86181b8a7a": "best power efficiency",
    "00000000-0000-0000-0000-000000000000": "balanced",
    "3af9b8d9-7c97-431d-ad78-34a8bfea439f": "better performance",
    "ded574b5-45a0-4f42-8737-46345c09c238": "best performance",
}


def power_overlay():
    """Windows 'Power mode' slider (Settings > Power), which laptop mode apps often change."""
    if not IS_WINDOWS:
        return ""
    try:
        import uuid
        buf = (ctypes.c_ubyte * 16)()
        fn = ctypes.windll.powrprof.PowerGetEffectiveOverlayScheme
        if fn(ctypes.byref(buf)) != 0:
            return ""
        g = str(uuid.UUID(bytes_le=bytes(buf)))
        return OVERLAYS.get(g, g)
    except Exception:
        return ""


def _run(args, timeout=5):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                              creationflags=NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


# ---------------------------------------------------------------- collector

GPU_FIELDS_SETS = [
    # newest drivers
    "name,utilization.gpu,temperature.gpu,memory.used,memory.total,power.draw,clocks.gr,power.limit,"
    "clocks_event_reasons.hw_thermal_slowdown,clocks_event_reasons.sw_thermal_slowdown,"
    "clocks_event_reasons.hw_power_brake_slowdown",
    # older drivers
    "name,utilization.gpu,temperature.gpu,memory.used,memory.total,power.draw,clocks.gr,power.limit,"
    "clocks_throttle_reasons.hw_thermal_slowdown,clocks_throttle_reasons.sw_thermal_slowdown,"
    "clocks_throttle_reasons.hw_power_brake_slowdown",
    # minimal
    "name,utilization.gpu,temperature.gpu,memory.used,memory.total,power.draw,clocks.gr,power.limit",
    "name,utilization.gpu,temperature.gpu,memory.used,memory.total,power.draw,clocks.gr",
]


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


class Vitals:
    def __init__(self, log=None):
        self.log = log or (lambda t: None)
        self.lock = threading.Lock()
        self.data = {"cpu_name": cpu_name(), "ok": False}
        self.gpu = {}
        self.cpu_temp = None
        self.power_plan = ""
        self.overlay = ""
        self.model = system_model()
        self.log("PC model: %s" % self.model)
        self._net = None
        self._disk = None
        if psutil:
            psutil.cpu_percent(None)

    def start(self):
        for fn in (self._loop, self._gpu_loop, self._temp_loop, self._plan_loop):
            threading.Thread(target=fn, daemon=True).start()
        return self

    def snapshot(self):
        with self.lock:
            return json.dumps(self.data)

    # -- CPU / RAM / disk / network, every second
    def _loop(self):
        while True:
            try:
                self._collect()
            except Exception as e:  # never let the dashboard die
                with self.lock:
                    self.data["error"] = str(e)
            time.sleep(1.0)

    def _collect(self):
        d = {"cpu_name": self.data.get("cpu_name"), "time": time.time(), "ok": True,
             "psutil": bool(psutil)}
        if psutil:
            d["cpu"] = psutil.cpu_percent(None)
            f = psutil.cpu_freq()
            d["cpu_mhz"] = f.current if f else None
            d["cores"] = psutil.cpu_count(logical=True)
            vm = psutil.virtual_memory()
            d["ram_used"], d["ram_total"] = vm.used, vm.total
            try:
                du = psutil.disk_usage("C:\\" if IS_WINDOWS else "/")
                d["disk_pct"] = du.percent
                d["disk_free"] = du.free
            except OSError:
                pass
            now = time.time()
            try:
                io = psutil.disk_io_counters()
                if io and self._disk:
                    dt = now - self._disk[0]
                    d["disk_read"] = (io.read_bytes - self._disk[1]) / dt
                    d["disk_write"] = (io.write_bytes - self._disk[2]) / dt
                if io:
                    self._disk = (now, io.read_bytes, io.write_bytes)
            except Exception:
                pass
            net = psutil.net_io_counters()
            if self._net:
                dt = now - self._net[0]
                d["net_down"] = (net.bytes_recv - self._net[1]) / dt
                d["net_up"] = (net.bytes_sent - self._net[2]) / dt
            self._net = (now, net.bytes_recv, net.bytes_sent)
        else:
            d["cpu"] = fallback_cpu_percent()
            d["ram_used"], d["ram_total"] = fallback_ram()
        d["ram_pct"] = 100.0 * d["ram_used"] / d["ram_total"] if d.get("ram_total") else None
        d["cpu_temp"] = self.cpu_temp
        d["gpu"] = dict(self.gpu)
        d["power_plan"] = self.power_plan
        d["overlay"] = self.overlay
        d["mode"] = self._mode(d)
        d["turbo"] = d["mode"] == "turbo"
        g = d["gpu"]
        d["throttling"] = bool(g.get("thermal_throttle")) or (
            (d["cpu_temp"] or 0) >= 95) or ((g.get("temp") or 0) >= 87)
        with self.lock:
            self.data = d

    def _mode(self, d):
        """Guess Quiet / Auto / Turbo from what Windows and the GPU report."""
        text = (self.power_plan or "").lower()
        # Lenovo Legion plans: "Legion Quiet Mode" / "Legion Balance Mode" / "Legion Performance Mode"
        if re.search(r"quiet|silent|eco|saver", text):
            return "quiet"
        if re.search(r"turbo|performance|ultimate|extreme|beast", text):
            return "turbo"
        if re.search(r"balance|auto", text):
            return "auto"
        if self.overlay == "best power efficiency":
            return "quiet"
        if self.overlay == "best performance":
            return "turbo"
        return "auto"

    # -- NVIDIA GPU via nvidia-smi, streaming once a second
    def _gpu_loop(self):
        exe = "nvidia-smi"
        if IS_WINDOWS:
            for cand in (r"C:\Windows\System32\nvidia-smi.exe",
                         r"C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe"):
                if os.path.exists(cand):
                    exe = cand
                    break
        for fields in GPU_FIELDS_SETS:
            test = _run([exe, "--query-gpu=" + fields, "--format=csv,noheader,nounits"])
            if test.strip() and "Field" not in test and "not a valid" not in test:
                break
        else:
            with self.lock:
                self.gpu = {"available": False}
            return
        names = fields.split(",")
        while True:
            try:
                p = subprocess.Popen([exe, "--query-gpu=" + fields, "--format=csv,noheader,nounits",
                                      "-lms", "1000"], stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, text=True, creationflags=NO_WINDOW)
                for line in p.stdout:
                    vals = [v.strip() for v in line.split(",")]
                    if len(vals) < len(names):
                        continue
                    r = dict(zip(names, vals))
                    flags = [v for k, v in r.items() if "slowdown" in k]
                    g = {
                        "available": True,
                        "name": r.get("name"),
                        "util": _num(r.get("utilization.gpu")),
                        "temp": _num(r.get("temperature.gpu")),
                        "vram_used": _num(r.get("memory.used")),
                        "vram_total": _num(r.get("memory.total")),
                        "power": _num(r.get("power.draw")),
                        "clock": _num(r.get("clocks.gr")),
                        "power_limit": _num(r.get("power.limit")),
                        "thermal_throttle": any(f.lower() == "active" for f in flags),
                    }
                    if g["vram_used"] is not None and g["vram_total"]:
                        g["vram_pct"] = 100.0 * g["vram_used"] / g["vram_total"]
                    self.gpu = g
            except Exception:
                pass
            time.sleep(5)  # nvidia-smi stopped; try again shortly

    # -- CPU temperature from LibreHardwareMonitor's web server, if it runs
    def _temp_loop(self):
        state = None
        while True:
            t = None
            try:
                with urllib.request.urlopen("http://127.0.0.1:8085/data.json", timeout=0.5) as r:
                    t = _find_cpu_temp(json.load(r))
                new = "LibreHardwareMonitor OK, CPU temp = %s" % t
            except Exception as e:
                t = None
                new = "LibreHardwareMonitor not reachable on port 8085 (%s)" % type(e).__name__
            if new.split(",")[0] != (state or "").split(",")[0]:
                self.log(new)
                state = new
            self.cpu_temp = t
            time.sleep(2 if t is not None else 10)

    # -- Windows power plan name (used to detect "Turbo" / performance mode)
    def _plan_loop(self):
        last = None
        while True:
            if IS_WINDOWS:
                out = _run(["powercfg", "/getactivescheme"])
                m = re.search(r"\((.*)\)", out)
                self.power_plan = m.group(1).strip() if m else ""
                self.overlay = power_overlay()
            g = self.gpu or {}
            sig = "plan=%r overlay=%r gpu_found=%s gpu_power_limit=%s" % (
                self.power_plan, self.overlay, g.get("available"), g.get("power_limit"))
            if sig != last:
                self.log("MODE SIGNALS %s %s" % (time.strftime("%H:%M:%S"), sig))
                last = sig
            time.sleep(2)


def _find_cpu_temp(tree):
    """Walk LibreHardwareMonitor's sensor tree for the CPU package temperature."""
    best = [None, 0]

    def walk(node, in_cpu):
        text = node.get("Text", "")
        img = node.get("ImageURL", "")
        cpu_here = in_cpu or "cpu" in img.lower()
        val = node.get("Value", "")
        if cpu_here and "°C" in val:
            score = 3 if "package" in text.lower() or "tctl" in text.lower() else (
                2 if "core" in text.lower() and "max" in text.lower() else 1)
            try:
                v = float(val.replace("°C", "").replace(",", ".").strip())
            except ValueError:
                v = None
            if v is not None and score > best[1]:
                best[0], best[1] = v, score
        for c in node.get("Children", []):
            walk(c, cpu_here)

    walk(tree, False)
    return best[0]
