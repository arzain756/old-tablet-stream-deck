"""
TabletPad - turn an old Android tablet into a wireless drawing pad for a Windows PC.

Run this on the PC, then open the address it prints in the tablet's browser.
Touching the tablet moves and clicks the PC's mouse, so any app that accepts
mouse drawing (Photoshop, Krita, SketchUp, AutoCAD...) works with it.

No extra packages needed: standard Python 3 only.

Options:
  --port 8765                  network port (default 8765)
  --region X Y W H             map the tablet to only this part of the screen,
                               in pixels, e.g. --region 300 150 1200 800
                               (default: the whole main screen)
"""
import argparse
import base64
import hashlib
import json
import os
import socket
import socketserver
import struct
import sys
import threading

# ---------------------------------------------------------------- mouse/keys

IS_WINDOWS = sys.platform == "win32"

if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    try:  # make screen sizes real pixels, not scaled ones
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass

    ULONG_PTR = ctypes.c_size_t

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                    ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ULONG_PTR)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                    ("wParamH", wintypes.WORD)]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]

    user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)

    def screen_size():
        return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)

    SEND_STATS = {"ok": 0, "fail": 0, "err": 0}

    def _send(inp):
        n = user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
        if n == 1:
            SEND_STATS["ok"] += 1
        else:
            SEND_STATS["fail"] += 1
            SEND_STATS["err"] = ctypes.get_last_error()

    def mouse(flags, px=0, py=0):
        # map onto the whole virtual desktop, so every monitor can be used
        vx, vy = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
        vw, vh = user32.GetSystemMetrics(78), user32.GetSystemMetrics(79)
        inp = INPUT(type=0)
        inp.u.mi = MOUSEINPUT(int((px - vx) * 65535 / max(vw - 1, 1)),
                              int((py - vy) * 65535 / max(vh - 1, 1)),
                              0, flags | 0x8000 | 0x4000 | 0x0001, 0, 0)  # ABSOLUTE|VIRTUALDESK|MOVE
        _send(inp)

    def cursor_pos():
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        return pt.x, pt.y

    def raw_mouse(flags, dx=0, dy=0):
        inp = INPUT(type=0)
        inp.u.mi = MOUSEINPUT(int(dx), int(dy), 0, flags, 0, 0)
        _send(inp)

    def key(vk, up=False):
        inp = INPUT(type=1)
        inp.u.ki = KEYBDINPUT(vk, 0, 0x0002 if up else 0, 0, 0)
        _send(inp)
else:
    # Test mode on non-Windows machines: just print what would happen.
    def screen_size():
        return 1920, 1080

    def mouse(flags, px=0, py=0):
        print("mouse flags=%#x at %d,%d" % (flags, px, py))

    _fake_cursor = [100, 100]

    def cursor_pos():
        _fake_cursor[0] += 500
        _fake_cursor[1] += 300
        return tuple(_fake_cursor)

    def raw_mouse(flags, dx=0, dy=0):
        print("raw mouse flags=%#x d=%d,%d" % (flags, dx, dy))

    def key(vk, up=False):
        print("key %#x %s" % (vk, "up" if up else "down"))

LEFTDOWN, LEFTUP, RIGHTDOWN, RIGHTUP = 0x0002, 0x0004, 0x0008, 0x0010
VK = {"ctrl": 0x11, "shift": 0x10, "z": 0x5A, "y": 0x59,
      "esc": 0x1B, "enter": 0x0D, "space": 0x20}
SHORTCUTS = {
    "undo": ["ctrl", "z"],
    "redo": ["ctrl", "y"],
    "esc": ["esc"],
    "enter": ["enter"],
}


def press_combo(names):
    for n in names:
        key(VK[n])
    for n in reversed(names):
        key(VK[n], up=True)


class Pad:
    """Turns tablet messages into mouse/keyboard actions on the PC."""

    def __init__(self, server, notify):
        self.server = server          # holds the current drawing area (shared)
        self.notify = notify          # sends a message back to the tablet
        self.corner1 = None
        self.left_down = False
        self.space_down = False
        self.rem_x = 0.0
        self.rem_y = 0.0

    def _px(self, x, y):
        rx, ry, rw, rh = self.server.region
        x = min(max(float(x), 0.0), 1.0)
        y = min(max(float(y), 0.0), 1.0)
        return rx + x * (rw - 1), ry + y * (rh - 1)

    def handle(self, msg):
        p = msg.split(",")
        cmd = p[0]
        if cmd == "d" and len(p) >= 4:            # finger down
            px, py = self._px(p[1], p[2])
            mode = p[3]
            if mode == "draw":
                mouse(LEFTDOWN, px, py)
                self.left_down = True
            elif mode == "pan":                    # hold Space + drag (Photoshop/Krita)
                key(VK["space"])
                self.space_down = True
                mouse(LEFTDOWN, px, py)
                self.left_down = True
            elif mode == "right":
                mouse(RIGHTDOWN, px, py)
                mouse(RIGHTUP, px, py)
            else:                                  # hover: just move
                mouse(0, px, py)
        elif cmd == "m" and len(p) >= 3:           # finger moved
            px, py = self._px(p[1], p[2])
            mouse(0, px, py)
        # ---- trackpad (relative) mode: works from wherever the cursor is
        elif cmd == "r" and len(p) >= 3:           # move by dx,dy
            self.rem_x += float(p[1])
            self.rem_y += float(p[2])
            dx, dy = int(self.rem_x), int(self.rem_y)
            self.rem_x -= dx
            self.rem_y -= dy
            if dx or dy:
                raw_mouse(0x0001, dx, dy)
        elif cmd == "D":                           # press left button in place
            raw_mouse(LEFTDOWN)
            self.left_down = True
        elif cmd == "P":                           # Space + left button in place
            key(VK["space"])
            self.space_down = True
            raw_mouse(LEFTDOWN)
            self.left_down = True
        elif cmd == "t" and len(p) >= 2:           # tap = click in place
            if p[1] == "right":
                raw_mouse(RIGHTDOWN)
                raw_mouse(RIGHTUP)
            else:
                raw_mouse(LEFTDOWN)
                raw_mouse(LEFTUP)
        # ---- set the drawing area from the PC cursor (temporary)
        elif cmd == "c1":
            self.corner1 = cursor_pos()
            self.notify({"msg": "Corner 1 set at %d,%d. Now put the cursor on the opposite corner and tap Corner 2." % self.corner1})
        elif cmd == "c2":
            if not self.corner1:
                self.notify({"msg": "Tap Corner 1 first."})
                return
            x2, y2 = cursor_pos()
            x1, y1 = self.corner1
            w, h = abs(x2 - x1), abs(y2 - y1)
            if w < 20 or h < 20:
                self.notify({"msg": "Area too small. Try again."})
                return
            self.server.region = (min(x1, x2), min(y1, y2), w, h)
            log("Drawing area set to x=%d y=%d %dx%d" % self.server.region)
            self.notify({"aspect": w / float(h), "msg": "Drawing area set: %dx%d" % (w, h)})
        elif cmd == "cfull":
            self.server.region = self.server.full_region
            r = self.server.region
            self.notify({"aspect": r[2] / float(r[3]), "msg": "Back to the whole main screen."})
        elif cmd == "u":                           # finger up
            self.release()
        elif cmd == "k" and len(p) >= 2 and p[1] in SHORTCUTS:
            self.release()
            press_combo(SHORTCUTS[p[1]])

    def release(self):
        if self.left_down:
            _left_up_here()
            self.left_down = False
        if self.space_down:
            key(VK["space"], up=True)
            self.space_down = False


def _left_up_here():
    # Release the button where the cursor already is (don't jump it).
    raw_mouse(LEFTUP)


# ---------------------------------------------------------------- websocket

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def recv_exact(conn, n):
    buf = b""
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return buf


def read_frame(conn):
    head = recv_exact(conn, 2)
    if head is None:
        return None, None
    op = head[0] & 0x0F
    masked = head[1] & 0x80
    length = head[1] & 0x7F
    if length == 126:
        ext = recv_exact(conn, 2)
        if ext is None:
            return None, None
        length = struct.unpack(">H", ext)[0]
    elif length == 127:
        ext = recv_exact(conn, 8)
        if ext is None:
            return None, None
        length = struct.unpack(">Q", ext)[0]
    if length > 1 << 20:
        return None, None
    mask = recv_exact(conn, 4) if masked else b"\0\0\0\0"
    data = recv_exact(conn, length) if length else b""
    if mask is None or data is None:
        return None, None
    if masked:
        data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
    return op, data


def send_frame(conn, op, data):
    n = len(data)
    if n < 126:
        header = struct.pack(">BB", 0x80 | op, n)
    elif n < 65536:
        header = struct.pack(">BBH", 0x80 | op, 126, n)
    else:
        header = struct.pack(">BBQ", 0x80 | op, 127, n)
    conn.sendall(header + data)


HERE = os.path.dirname(os.path.abspath(__file__))
PAGES = {"/": "home.html", "/pad": "pad.html", "/vitals": "vitals.html", "/deck": "deck.html"}
DECK = None  # deck module, loaded in main()
VITALS = None  # started in main()
input_lock = threading.Lock()


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        conn = self.request
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = conn.recv(4096)
            if not chunk or len(data) > 65536:
                return
            data += chunk
        head = data.split(b"\r\n\r\n", 1)[0].decode("latin-1")
        lines = head.split("\r\n")
        headers = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        if headers.get("upgrade", "").lower() == "websocket":
            self.websocket(conn, headers)
            return
        parts = lines[0].split(" ")
        full = parts[1] if len(parts) > 1 else "/"
        path, _, qs = full.partition("?")
        from urllib.parse import parse_qs
        q = {k: v[0] for k, v in parse_qs(qs).items()}
        ctype = b"application/json"
        if path == "/stats":
            body = (VITALS.snapshot() if VITALS else "{}").encode()
        elif path in ("/deck.json", "/act", "/dial", "/deckstate"):
            if not DECK:
                res = {"ok": False, "msg": "Deck not available"}
            elif path == "/deck.json":
                try:
                    res = DECK.load_config()
                except Exception as e:
                    res = {"error": "deck.json has a mistake: %s" % e}
            elif path == "/act":
                res = DECK.act(q.get("id", ""))
            elif path == "/dial":
                res = DECK.dial(q.get("name", ""), q.get("value", "0"))
            else:
                res = DECK.state()
            body = json.dumps(res).encode()
        elif path in PAGES:
            with open(os.path.join(HERE, PAGES[path]), "rb") as f:
                body = f.read()
            ctype = b"text/html; charset=utf-8"
        else:
            conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            return
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: " + ctype + b"\r\n"
                     b"Cache-Control: no-store\r\nConnection: close\r\n"
                     b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)

    def websocket(self, conn, headers):
        k = headers.get("sec-websocket-key", "")
        accept = base64.b64encode(hashlib.sha1((k + GUID).encode()).digest()).decode()
        conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                      "Connection: Upgrade\r\nSec-WebSocket-Accept: %s\r\n\r\n" % accept).encode())
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        region = self.server.region
        send_lock = threading.Lock()

        def notify(obj):
            with send_lock:
                try:
                    send_frame(conn, 1, json.dumps(obj).encode())
                except OSError:
                    pass

        notify({"aspect": region[2] / float(region[3])})
        print("Tablet connected from %s" % self.client_address[0])
        log("Tablet connected from %s" % self.client_address[0])
        pad = Pad(self.server, notify)
        count = 0
        try:
            while True:
                op, payload = read_frame(conn)
                if op is None or op == 8:
                    break
                if op == 9:
                    send_frame(conn, 10, payload)
                elif op == 1:
                    for msg in payload.decode("utf-8", "ignore").split(";"):
                        if msg:
                            count += 1
                            if count <= 5 or count % 100 == 0 or msg[0] in "ck":
                                stats = SEND_STATS if IS_WINDOWS else {}
                                log("msg %d: %s  input=%s" % (count, msg, stats))
                            with input_lock:
                                pad.handle(msg)
        except (ConnectionError, OSError):
            pass
        finally:
            with input_lock:
                pad.release()
            print("Tablet disconnected")
            log("Tablet disconnected after %d messages" % count)


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.168.1.1", 80))  # no data is sent; just picks the Wi-Fi address
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def main():
    ap = argparse.ArgumentParser(description="Use an Android tablet as a drawing pad for this PC.")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--region", type=int, nargs=4, metavar=("X", "Y", "W", "H"))
    args = ap.parse_args()

    sw, sh = screen_size()
    log("Main screen size: %dx%d" % (sw, sh))
    region = tuple(args.region) if args.region else (0, 0, sw, sh)

    global VITALS
    try:
        import vitals
        VITALS = vitals.Vitals(log).start()
        log("Vitals running (psutil: %s)" % bool(vitals.psutil))
    except Exception as e:
        log("Vitals could not start: %r" % e)

    global DECK
    try:
        import deck
        deck.start(log)
        DECK = deck
    except Exception as e:
        log("Deck could not start: %r" % e)

    server = Server(("0.0.0.0", args.port), Handler)
    server.region = region
    server.full_region = region
    print("=" * 52)
    print(" TabletPad is running")
    print(" On the tablet's browser, open:")
    print("     http://%s:%d" % (lan_ip(), args.port))
    print(" Screen area: x=%d y=%d  %dx%d" % region)
    print(" Press Ctrl+C here to stop.")
    print("=" * 52)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "startup_log.txt")


def log(text):
    try:
        with open(LOG_PATH, "a") as f:
            f.write(text + "\n")
    except OSError:
        pass


if __name__ == "__main__":
    try:
        log("Address for the tablet: http://%s:8765 (unless --port was changed)" % lan_ip())
        main()
    except Exception:
        import traceback
        err = traceback.format_exc()
        print(err)
        log("ERROR:\n" + err)
