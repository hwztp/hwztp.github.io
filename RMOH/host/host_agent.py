# -*- coding: utf-8 -*-
"""RMOH v5 호스트 에이전트 (Windows 전용, 추가 설치 필요 없음)"""
import ctypes, hmac, json, os, sys, threading, time, webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

if sys.platform != "win32":
    print("이 프로그램은 Windows에서만 동작해요.")
    input("엔터를 누르면 종료돼요.")
    sys.exit(1)

from ctypes import wintypes

PORT = 8765
ORIGIN = f"http://127.0.0.1:{PORT}"
HERE = os.path.dirname(os.path.abspath(__file__))
WATCHDOG_SEC = 3.0  # 이 시간 동안 신호가 없으면 눌린 키/버튼을 모두 뗌

# ---------------- Windows 입력 주입 ----------------
user32 = ctypes.WinDLL("user32", use_last_error=True)
ULONG_PTR = ctypes.c_size_t

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP = 0x0020, 0x0040
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x0800, 0x1000
MOUSEEVENTF_ABSOLUTE = 0x8000
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_SCANCODE = 0x1, 0x2, 0x8


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT


# ---------------- 호스트 커서 숨기기 (화면 공유에 커서가 안 찍히게) ----------------
user32.CreateCursor.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_void_p, ctypes.c_void_p)
user32.CreateCursor.restype = ctypes.c_void_p
user32.SetSystemCursor.argtypes = (ctypes.c_void_p, wintypes.DWORD)
user32.SystemParametersInfoW.argtypes = (wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT)
CURSOR_IDS = (32512, 32513, 32514, 32515, 32516, 32640, 32641, 32642, 32643, 32644,
              32645, 32646, 32648, 32649, 32650, 32651)
_AND = (ctypes.c_ubyte * 128)(*([0xFF] * 128))  # 전부 투명
_XOR = (ctypes.c_ubyte * 128)()


def hide_cursor():
    for cid in CURSOR_IDS:
        cur = user32.CreateCursor(None, 0, 0, 32, 32, _AND, _XOR)
        if cur:
            user32.SetSystemCursor(cur, cid)


def show_cursor():
    user32.SystemParametersInfoW(0x0057, 0, None, 0)  # SPI_SETCURSORS: 원래 커서로 복구


# ---------------- 현재 커서 모양 → 클라이언트 CSS cursor 이름 ----------------
class CURSORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("hCursor", ctypes.c_void_p), ("ptScreenPos", wintypes.POINT)]


user32.GetCursorInfo.argtypes = (ctypes.POINTER(CURSORINFO),)
user32.LoadCursorW.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
user32.LoadCursorW.restype = ctypes.c_void_p
CURSOR_CSS = {32512: "default", 32513: "text", 32514: "wait", 32515: "crosshair", 32642: "nwse-resize",
              32643: "nesw-resize", 32644: "ew-resize", 32645: "ns-resize", 32646: "move",
              32648: "not-allowed", 32649: "pointer", 32650: "progress", 32651: "help"}
# SetSystemCursor는 핸들은 그대로 두고 그림만 바꾸므로, 숨긴 상태에서도 핸들 비교가 통함
CURSOR_BY_HANDLE = {user32.LoadCursorW(None, ctypes.c_void_p(cid)): css for cid, css in CURSOR_CSS.items()}


def cursor_name():
    ci = CURSORINFO(cbSize=ctypes.sizeof(CURSORINFO))
    if not user32.GetCursorInfo(ctypes.byref(ci)):
        return "default"
    return CURSOR_BY_HANDLE.get(ci.hCursor, "default")  # 프로그램 전용 커서는 기본 화살표로


def _send(*items):
    if items:
        arr = (INPUT * len(items))(*items)
        user32.SendInput(len(items), arr, ctypes.sizeof(INPUT))


def mouse_input(flags, dx=0, dy=0, data=0):
    i = INPUT(type=INPUT_MOUSE)
    i.u.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, 0)
    return i


# 브라우저 KeyboardEvent.code -> (스캔코드, 확장키 여부)
SCAN_KEYS = {}
for _i, _c in enumerate("QWERTYUIOP"):
    SCAN_KEYS["Key" + _c] = (0x10 + _i, False)
for _i, _c in enumerate("ASDFGHJKL"):
    SCAN_KEYS["Key" + _c] = (0x1E + _i, False)
for _i, _c in enumerate("ZXCVBNM"):
    SCAN_KEYS["Key" + _c] = (0x2C + _i, False)
for _i in range(1, 10):
    SCAN_KEYS[f"Digit{_i}"] = (0x01 + _i, False)
for _i in range(1, 11):
    SCAN_KEYS[f"F{_i}"] = (0x3A + _i, False)
SCAN_KEYS.update({
    "Digit0": (0x0B, False), "F11": (0x57, False), "F12": (0x58, False),
    "Escape": (0x01, False), "Minus": (0x0C, False), "Equal": (0x0D, False),
    "Backspace": (0x0E, False), "Tab": (0x0F, False), "BracketLeft": (0x1A, False),
    "BracketRight": (0x1B, False), "Enter": (0x1C, False), "ControlLeft": (0x1D, False),
    "Semicolon": (0x27, False), "Quote": (0x28, False), "Backquote": (0x29, False),
    "ShiftLeft": (0x2A, False), "Backslash": (0x2B, False), "Comma": (0x33, False),
    "Period": (0x34, False), "Slash": (0x35, False), "ShiftRight": (0x36, False),
    "AltLeft": (0x38, False), "Space": (0x39, False), "CapsLock": (0x3A, False),
    "ScrollLock": (0x46, False), "IntlBackslash": (0x56, False),
    "Numpad7": (0x47, False), "Numpad8": (0x48, False), "Numpad9": (0x49, False),
    "Numpad4": (0x4B, False), "Numpad5": (0x4C, False), "Numpad6": (0x4D, False),
    "Numpad1": (0x4F, False), "Numpad2": (0x50, False), "Numpad3": (0x51, False),
    "Numpad0": (0x52, False), "NumpadDecimal": (0x53, False), "NumpadAdd": (0x4E, False),
    "NumpadSubtract": (0x4A, False), "NumpadMultiply": (0x37, False),
    "NumpadDivide": (0x35, True), "NumpadEnter": (0x1C, True),
    "ControlRight": (0x1D, True), "AltRight": (0x38, True), "PrintScreen": (0x37, True),
    "Home": (0x47, True), "ArrowUp": (0x48, True), "PageUp": (0x49, True),
    "ArrowLeft": (0x4B, True), "ArrowRight": (0x4D, True), "End": (0x4F, True),
    "ArrowDown": (0x50, True), "PageDown": (0x51, True), "Insert": (0x52, True),
    "Delete": (0x53, True), "MetaLeft": (0x5B, True), "MetaRight": (0x5C, True),
    "ContextMenu": (0x5D, True),
})
# 가상키로 보내는 게 더 확실한 키 (한/영, 한자 등)
VK_KEYS = {"Lang1": 0x15, "Lang2": 0x19, "KanaMode": 0x15, "NumLock": 0x90, "Pause": 0x13}


def key_input(code, up):
    if code in VK_KEYS:
        k = KEYBDINPUT(VK_KEYS[code], 0, KEYEVENTF_KEYUP if up else 0, 0, 0)
    elif code in SCAN_KEYS:
        sc, ext = SCAN_KEYS[code]
        flags = KEYEVENTF_SCANCODE | (KEYEVENTF_EXTENDEDKEY if ext else 0) | (KEYEVENTF_KEYUP if up else 0)
        k = KEYBDINPUT(0, sc, flags, 0, 0)
    else:
        return None
    i = INPUT(type=INPUT_KEYBOARD)
    i.u.ki = k
    return i


BTN = {0: (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
       1: (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
       2: (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP)}

# ---------------- 상태 ----------------
lock = threading.Lock()
state = {"password": None, "last_seen": 0.0, "connected": False,
         "keys": set(), "buttons": set(), "rejected": 0, "cursor_hidden": False}


def restore_cursor():
    show_cursor()
    state["cursor_hidden"] = False


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def release_all():
    items = [key_input(c, True) for c in state["keys"]]
    items = [i for i in items if i is not None]
    items += [mouse_input(BTN[b][1]) for b in state["buttons"]]
    state["keys"].clear()
    state["buttons"].clear()
    _send(*items)


def handle(m):
    t = m.get("t")
    if t == "mv":
        dx = clamp(int(m.get("dx", 0)), -3000, 3000)
        dy = clamp(int(m.get("dy", 0)), -3000, 3000)
        if dx or dy:
            _send(mouse_input(MOUSEEVENTF_MOVE, dx, dy))
    elif t == "ma":  # 오버레이 방식: 화면 비율 좌표(0~1)로 바로 이동 (주 모니터 기준)
        x = clamp(float(m.get("x", 0)), 0.0, 1.0)
        y = clamp(float(m.get("y", 0)), 0.0, 1.0)
        _send(mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, round(x * 65535), round(y * 65535)))
    elif t in ("md", "mu"):
        b = int(m.get("b", 0))
        if b not in BTN:
            return
        down = t == "md"
        _send(mouse_input(BTN[b][0] if down else BTN[b][1]))
        if down:
            state["buttons"].add(b)
        else:
            state["buttons"].discard(b)
    elif t == "wh":
        dy = clamp(int(m.get("dy", 0)), -1200, 1200)
        dx = clamp(int(m.get("dx", 0)), -1200, 1200)
        if dy:
            _send(mouse_input(MOUSEEVENTF_WHEEL, data=dy))
        if dx:
            _send(mouse_input(MOUSEEVENTF_HWHEEL, data=dx))
    elif t in ("kd", "ku"):
        code = str(m.get("c", ""))
        up = t == "ku"
        i = key_input(code, up)
        if i is None:
            return
        _send(i)
        if up:
            state["keys"].discard(code)
        else:
            state["keys"].add(code)
    elif t == "rel":
        release_all()
    elif t == "cur":  # 오버레이 조작 중에는 호스트 커서를 숨김
        hide = not m.get("v", 1)
        if hide != state["cursor_hidden"]:
            hide_cursor() if hide else show_cursor()
            state["cursor_hidden"] = hide
            print("[커서] 호스트 커서를 숨겼어요." if hide else "[커서] 호스트 커서를 다시 보이게 했어요.")


# ---------------- 로컬 웹 서버 (이 PC 안에서만 접속 가능) ----------------
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _reply(self, code):
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _host_ok(self):
        return self.headers.get("Host") == f"127.0.0.1:{PORT}"

    def do_GET(self):
        if not self._host_ok():
            return self._reply(403)
        if self.path in ("/", "/host.html"):
            with open(os.path.join(HERE, "host.html"), "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        else:
            self._reply(404)

    def do_POST(self):
        # 다른 웹사이트가 몰래 신호를 보내지 못하게 출처 확인
        if not self._host_ok() or self.headers.get("Origin") != ORIGIN:
            return self._reply(403)
        n = int(self.headers.get("Content-Length") or 0)
        if n > 65536:
            return self._reply(413)
        try:
            data = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self._reply(400)

        if self.path == "/config":
            pw = str(data.get("password", ""))
            if len(pw) < 6:
                return self._reply(400)
            with lock:
                state["password"] = pw
                release_all()
            print("[설정] 비밀번호 등록 완료. 클라이언트 접속을 기다리는 중...")
            return self._reply(204)

        if self.path == "/input":
            with lock:
                pw = state["password"]
                k = str(data.get("k", ""))
                if not pw or not hmac.compare_digest(k.encode(), pw.encode()):
                    state["rejected"] += 1
                    if state["rejected"] in (1, 10, 100, 1000):
                        print(f"[경고] 비밀번호가 틀린 조작 신호를 무시했어요 (누적 {state['rejected']}회)")
                    return self._reply(403)
                state["last_seen"] = time.time()
                if not state["connected"]:
                    state["connected"] = True
                    print("[연결] 클라이언트 조작 신호를 받기 시작했어요.")
                msgs = data.get("m", [])
                if isinstance(msgs, list):
                    for m in msgs[:500]:
                        if isinstance(m, dict):
                            try:
                                handle(m)
                            except Exception as e:
                                print("[오류]", e)
            body = json.dumps({"c": cursor_name()}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        self._reply(404)


def watchdog():
    while True:
        time.sleep(0.5)
        with lock:
            if state["connected"] and time.time() - state["last_seen"] > WATCHDOG_SEC:
                release_all()
                restore_cursor()
                state["connected"] = False
                print("[연결] 조작 신호가 끊겨서 눌려 있던 키와 버튼을 모두 뗐어요.")


def main():
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        print(f"[오류] {PORT}번 포트가 이미 사용 중이에요. 에이전트가 이미 켜져 있는지 확인하세요.")
        input("엔터를 누르면 종료돼요.")
        return
    restore_cursor()  # 지난번에 비정상 종료돼서 커서가 숨겨져 있었다면 복구
    # 검은 창을 X로 닫아도 커서가 돌아오게
    global _CTRL_HANDLER
    _CTRL_HANDLER = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)(lambda ev: (show_cursor(), False)[1])
    ctypes.windll.kernel32.SetConsoleCtrlHandler(_CTRL_HANDLER, True)
    threading.Thread(target=watchdog, daemon=True).start()
    print("=== RMOH v5 호스트 에이전트 ===")
    print("이 검은 창은 켜 둔 채로 두세요. 끄면 조작이 멈춰요.")
    print(f"브라우저에서 {ORIGIN} 페이지가 열려요.\n")
    webbrowser.open(ORIGIN + "/")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        with lock:
            release_all()
            restore_cursor()


if __name__ == "__main__":
    main()
