# -*- coding: utf-8 -*-
"""RMOH v7.1 호스트 에이전트 (Windows 전용, 추가 설치 필요 없음)
호스트 브라우저 페이지(host.html)가 WebRTC로 받은 조작 신호를 로컬 WebSocket으로 받아 실제 입력으로 넣음."""
import base64, ctypes, hashlib, hmac, json, os, re, secrets, socket, struct, subprocess, sys, threading, time, webbrowser, zlib
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

if sys.platform != "win32":
    print("이 프로그램은 Windows에서만 동작해요.")
    input("엔터를 누르면 종료돼요.")
    sys.exit(1)

from ctypes import wintypes

PORT = int(os.environ.get("RMOH_PORT", "8765"))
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
MOUSEEVENTF_ABSOLUTE, MOUSEEVENTF_VIRTUALDESK = 0x8000, 0x4000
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
state = {"last_seen": 0.0, "connected": False, "ws": None,
         "keys": set(), "buttons": set(), "cursor_hidden": False,
         "seq": 0, "rx": 0, "ry": 0}  # seq: 늦게 도착한 옛 위치 무시용, rx/ry: 마우스 잠금 누적 이동량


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


def seq_ok(m):
    # 이동 신호는 순서 없이·재전송 없이 오므로, 더 새 번호만 받음
    s = int(m.get("s", 0))
    if s <= state["seq"]:
        return False
    state["seq"] = s
    return True


def move_abs(m):  # 오버레이 방식: 화면 비율 좌표(0~1)로 바로 이동 (지금 보고 있는 모니터 기준)
    x = clamp(float(m.get("x", 0)), 0.0, 1.0)
    y = clamp(float(m.get("y", 0)), 0.0, 1.0)
    mon = state.get("mon")
    if mon:  # 주 모니터가 아닌 화면: 모니터 여러 대를 합친 가상 화면 기준 좌표로 바꿈
        vx, vy, vw, vh = (user32.GetSystemMetrics(i) for i in (76, 77, 78, 79))
        px, py = mon[0] + x * (mon[2] - 1), mon[1] + y * (mon[3] - 1)
        return _send(mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
                                 round((px - vx) * 65535 / max(vw - 1, 1)), round((py - vy) * 65535 / max(vh - 1, 1))))
    _send(mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, round(x * 65535), round(y * 65535)))


def handle(m):
    """신호 하나 처리. 답장이 필요하면 dict를 돌려줌."""
    t = m.get("t")
    if t == "mr":  # 마우스 잠금: 접속 후 누적 이동량. 패킷이 빠져도 다음 패킷에 합쳐져서 움직임이 안 사라짐
        if not seq_ok(m):
            return
        x, y = int(m.get("x", 0)), int(m.get("y", 0))
        dx, dy = clamp(x - state["rx"], -3000, 3000), clamp(y - state["ry"], -3000, 3000)
        state["rx"], state["ry"] = x, y
        if dx or dy:
            _send(mouse_input(MOUSEEVENTF_MOVE, dx, dy))
    elif t == "ma":
        if seq_ok(m):
            move_abs(m)
    elif t == "reset":  # 새 클라이언트 연결
        state["seq"] = state["rx"] = state["ry"] = 0
    elif t == "ping":
        return {"t": "pong", "ts": m.get("ts")}
    elif t in ("md", "mu"):
        b = int(m.get("b", 0))
        if b not in BTN:
            return
        if "x" in m and seq_ok(m):  # 클릭은 자기 위치를 같이 들고 옴
            move_abs(m)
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
    elif t == "mon":  # 호스트 페이지가 지금 보내는 화면의 모니터 위치를 알려 줌 (없으면 주 모니터)
        r = m.get("r")
        state["mon"] = tuple(int(v) for v in r[:4]) if isinstance(r, list) and len(r) >= 4 else None
    elif t == "clip":  # 클라이언트에서 붙여넣기 직전에 보낸 클립보드
        clip_set(str(m.get("v", ""))[:CLIP_MAX])
    elif t == "cur":  # 오버레이 조작 중에는 호스트 커서를 숨김
        hide = not m.get("v", 1)
        if hide != state["cursor_hidden"]:
            hide_cursor() if hide else show_cursor()
            state["cursor_hidden"] = hide
            print("[커서] 호스트 커서를 숨겼어요." if hide else "[커서] 호스트 커서를 다시 보이게 했어요.")



# ---------------- 클립보드 (텍스트) ----------------
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
CF_UNICODETEXT, GMEM_MOVEABLE = 13, 0x0002
user32.OpenClipboard.argtypes = (wintypes.HWND,)
user32.GetClipboardData.argtypes = (wintypes.UINT,)
user32.GetClipboardData.restype = wintypes.HANDLE
user32.SetClipboardData.argtypes = (wintypes.UINT, wintypes.HANDLE)
user32.SetClipboardData.restype = wintypes.HANDLE
user32.IsClipboardFormatAvailable.argtypes = (wintypes.UINT,)
user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
kernel32.GlobalAlloc.argtypes = (wintypes.UINT, ctypes.c_size_t)
kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
kernel32.GlobalLock.argtypes = (wintypes.HGLOBAL,)
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = (wintypes.HGLOBAL,)
kernel32.GlobalFree.argtypes = (wintypes.HGLOBAL,)
CLIP_MAX = 60000  # 글자 수
MSG_MAX = 200000  # 클라이언트로 가는 메시지 한 개의 최대 바이트 (데이터 채널 한계 약 256KB)


def fit_text(text):
    while len(json.dumps(text)) > MSG_MAX - 100:  # 한글은 JSON에서 \uXXXX(6바이트)로 늘어남
        text = text[:len(text) * 3 // 4]
    return text


def clip_open():
    for _ in range(20):  # 다른 프로그램이 잠깐 잡고 있을 수 있음
        if user32.OpenClipboard(None):
            return True
        time.sleep(0.01)
    return False


def clip_get():
    if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT) or not clip_open():
        return None
    try:
        h = user32.GetClipboardData(CF_UNICODETEXT)
        p = kernel32.GlobalLock(h) if h else None
        if not p:
            return None
        try:
            return ctypes.wstring_at(p)
        finally:
            kernel32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()


def clip_set(text):
    buf = ctypes.create_unicode_buffer(text)
    h = kernel32.GlobalAlloc(GMEM_MOVEABLE, ctypes.sizeof(buf))
    p = kernel32.GlobalLock(h) if h else None
    if not p:
        return False
    ctypes.memmove(p, buf, ctypes.sizeof(buf))
    kernel32.GlobalUnlock(h)
    if not clip_open():
        kernel32.GlobalFree(h)
        return False
    try:
        user32.EmptyClipboard()
        if not user32.SetClipboardData(CF_UNICODETEXT, h):
            kernel32.GlobalFree(h)
            return False
        return True
    finally:
        user32.CloseClipboard()
        state["clip_seq"] = user32.GetClipboardSequenceNumber()  # 내가 넣은 건 다시 돌려보내지 않음


def clip_watcher():
    # 호스트에서 복사하면 클라이언트 클립보드로 보냄
    last = user32.GetClipboardSequenceNumber()
    while True:
        time.sleep(0.3)
        seq = user32.GetClipboardSequenceNumber()
        if seq == last:
            continue
        last = seq
        ws = state["ws"]
        if not ws or not state["connected"] or seq == state.get("clip_seq"):
            continue
        text = clip_get()
        if text:
            try:
                ws.send({"t": "clip", "v": fit_text(text[:CLIP_MAX])})
            except OSError:
                pass



# ---------------- 파일 주고받기 (클라이언트 ↔ 이 PC) ----------------
# 클라이언트 → 호스트 페이지(데이터 채널 'f') → 이 에이전트. 48KB 조각, 16조각까지 확인 없이 보냄
FCH, FWIN = 48 * 1024, 16
shell32 = ctypes.WinDLL("shell32")
uploads, downloads = {}, {}


def special_dir(csidl, fallback):
    buf = ctypes.create_unicode_buffer(260)
    if shell32.SHGetFolderPathW(None, csidl, None, 0, buf) == 0 and buf.value:
        return buf.value
    return os.path.join(os.path.expanduser("~"), fallback)


DESKTOP = special_dir(0x10, "Desktop")  # OneDrive로 옮긴 바탕화면도 찾음
RECV_DIR = os.path.join(DESKTOP, "RMOH_받은파일")


def file_roots():
    home = os.path.expanduser("~")
    items = [{"n": n, "d": True, "s": 0, "p": p} for n, p in (
        ("바탕화면", DESKTOP), ("다운로드", os.path.join(home, "Downloads")),
        ("문서", special_dir(0x05, "Documents")), ("받은 파일 (RMOH)", RECV_DIR)) if os.path.isdir(p)]
    mask = kernel32.GetLogicalDrives()
    items += [{"n": f"{chr(65 + i)}: 드라이브", "d": True, "s": 0, "p": f"{chr(65 + i)}:\\"} for i in range(26) if mask >> i & 1]
    return items


def file_list(p):
    if not p:
        return {"t": "fls", "p": "", "up": None, "items": file_roots()}
    p = os.path.abspath(p)
    up = os.path.dirname(p)
    up = "" if up == p else up  # 드라이브 맨 위에서 위로 → 처음 목록
    items, err = [], ""
    try:
        with os.scandir(p) as it:
            for e in it:
                try:
                    d = e.is_dir()
                    items.append({"n": e.name, "d": d, "s": 0 if d else e.stat().st_size, "p": e.path})
                except OSError:
                    pass
    except OSError as ex:
        err = f"열 수 없어요: {ex.strerror or ex}"
    items.sort(key=lambda i: (not i["d"], i["n"].lower()))
    msg = {"t": "fls", "p": p, "up": up, "items": items, "e": err}
    while len(json.dumps(msg)) > MSG_MAX and msg["items"]:  # 데이터 채널 한 메시지 크기 제한 (한글은 JSON에서 6바이트)
        msg["items"] = msg["items"][:len(msg["items"]) * 3 // 4]
        msg["e"] = f"항목이 너무 많아 앞의 {len(msg['items'])}개만 보여요"
    return msg


def unique_path(name):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", os.path.basename(name.replace("\\", "/"))).strip(" .") or "파일"
    os.makedirs(RECV_DIR, exist_ok=True)
    base, ext = os.path.splitext(name)
    path, n = os.path.join(RECV_DIR, name), 1
    while os.path.exists(path) or os.path.exists(path + ".part"):
        path, n = os.path.join(RECV_DIR, f"{base} ({n}){ext}"), n + 1
    return path


def send_file(ws, fid, path):
    d = downloads[fid] = {"acked": 0, "cv": threading.Condition(), "stop": False}
    try:
        with open(path, "rb") as f:
            i = 0
            while True:
                with d["cv"]:
                    while i - d["acked"] >= FWIN and not d["stop"]:
                        if not d["cv"].wait(30):
                            raise OSError("클라이언트 응답이 없어 멈췄어요")
                if d["stop"]:
                    return
                chunk = f.read(FCH)
                if not chunk:
                    break
                ws.send({"t": "fdat", "id": fid, "i": i, "d": base64.b64encode(chunk).decode()})
                i += 1
        ws.send({"t": "fend", "id": fid})
        print(f"[파일] 보냄: {path}")
    except OSError as e:
        try:
            ws.send({"t": "ferr", "id": fid, "e": str(e.strerror or e)})
        except OSError:
            pass
    finally:
        downloads.pop(fid, None)


def file_handle(m, ws):
    t, fid = m.get("t"), m.get("id")
    try:
        if t == "fls":
            ws.send(file_list(str(m.get("p", ""))))
        elif t == "fput":
            path = unique_path(str(m.get("n", "")))
            uploads[fid] = {"f": open(path + ".part", "wb"), "path": path}
            ws.send({"t": "fok", "id": fid})
        elif t == "fdat" and fid in uploads:
            uploads[fid]["f"].write(base64.b64decode(m.get("d", "")))
            ws.send({"t": "fack", "id": fid, "i": m.get("i")})
        elif t == "fend" and fid in uploads:
            u = uploads.pop(fid)
            u["f"].close()
            os.replace(u["path"] + ".part", u["path"])
            print(f"[파일] 받음: {u['path']}")
            ws.send({"t": "fdone", "id": fid, "path": u["path"]})
        elif t == "fget":
            threading.Thread(target=send_file, args=(ws, fid, str(m.get("p", ""))), daemon=True).start()
        elif t == "fack" and fid in downloads:
            d = downloads[fid]
            with d["cv"]:
                d["acked"] = max(d["acked"], int(m.get("i", 0)) + 1)
                d["cv"].notify()
    except (OSError, ValueError) as e:
        u = uploads.pop(fid, None)
        if u:
            u["f"].close()
        ws.send({"t": "ferr", "id": fid, "e": str(getattr(e, "strerror", None) or e)})


def file_cleanup():
    # 연결이 끊기면 받다 만 파일은 지우고, 보내던 것은 멈춤
    for fid, u in list(uploads.items()):
        uploads.pop(fid, None)
        try:
            u["f"].close()
            os.remove(u["path"] + ".part")
        except OSError:
            pass
    for d in list(downloads.values()):
        with d["cv"]:
            d["stop"] = True
            d["cv"].notify()


# ---------------- 모니터 목록 (여러 대일 때 화면 전환용) ----------------
class RECT(ctypes.Structure):
    _fields_ = [("l", wintypes.LONG), ("t", wintypes.LONG), ("r", wintypes.LONG), ("b", wintypes.LONG)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", RECT), ("rcWork", RECT), ("dwFlags", wintypes.DWORD)]


MONENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(RECT), wintypes.LPARAM)
user32.EnumDisplayMonitors.argtypes = (wintypes.HDC, ctypes.c_void_p, MONENUMPROC, wintypes.LPARAM)
user32.GetMonitorInfoW.argtypes = (wintypes.HMONITOR, ctypes.POINTER(MONITORINFO))


def monitors():
    out = []

    def cb(h, dc, r, lp):
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if user32.GetMonitorInfoW(h, ctypes.byref(mi)):
            m = mi.rcMonitor
            out.append({"l": m.l, "t": m.t, "w": m.r - m.l, "h": m.b - m.t, "p": bool(mi.dwFlags & 1)})
        return True

    user32.EnumDisplayMonitors(None, None, MONENUMPROC(cb), 0)
    out.sort(key=lambda m: (not m["p"], m["l"], m["t"]))  # 주 모니터 먼저
    return out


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
        if self.path == "/ws":
            # 다른 웹사이트가 로컬 WebSocket에 붙지 못하게 출처 확인 (WebSocket은 CORS 보호가 없음)
            if self.headers.get("Origin") != ORIGIN or self.headers.get("Upgrade", "").lower() != "websocket":
                return self._reply(403)
            key = self.headers.get("Sec-WebSocket-Key", "")
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", ws_accept(key))
            self.end_headers()
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)  # 작은 신호를 모아 보내지 않게
            self.close_connection = True
            return serve_ws(WS(self.rfile, self.wfile))
        if self.path.split("?")[0] in ("/", "/host.html"):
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

# ---------------- 최소 WebSocket (RFC 6455, 표준 라이브러리만) ----------------
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def ws_accept(key):
    return base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()


class WS:
    def __init__(self, rfile, wfile):
        self.r, self.w, self.wlock = rfile, wfile, threading.Lock()

    def _read(self, n):
        b = self.r.read(n)
        if len(b) < n:
            raise EOFError
        return b

    def recv(self):
        """텍스트 메시지 하나를 돌려줌. 닫히면 None. 큰 메시지(파일 조각)는 브라우저가 여러 프레임으로 나눠 보냄."""
        parts, kind = [], 0
        try:
            while True:
                h = self._read(2)
                op, n = h[0] & 0x0F, h[1] & 0x7F
                if n == 126:
                    n = struct.unpack(">H", self._read(2))[0]
                elif n == 127:
                    n = struct.unpack(">Q", self._read(8))[0]
                if n > 4 << 20:
                    return None
                mask = self._read(4) if h[1] & 0x80 else None
                data = self._read(n)
                if mask and n:  # 한 바이트씩 풀면 느려서 큰 정수 하나로 XOR
                    data = (int.from_bytes(data, "big") ^ int.from_bytes((mask * (n // 4 + 1))[:n], "big")).to_bytes(n, "big")
                if op == 8:
                    return None
                if op == 9:
                    self._frame(10, data)
                    continue
                if op in (1, 2):
                    parts, kind = [data], op
                elif op == 0 and parts:
                    parts.append(data)
                else:
                    continue
                if sum(map(len, parts)) > 4 << 20:
                    return None
                if h[0] & 0x80:
                    if kind == 1:
                        return b"".join(parts).decode("utf-8", "replace")
                    parts = []
        except (EOFError, OSError):
            return None

    def _frame(self, op, data):
        n = len(data)
        if n < 126:
            hdr = struct.pack(">BB", 0x80 | op, n)
        elif n < 65536:
            hdr = struct.pack(">BBH", 0x80 | op, 126, n)
        else:
            hdr = struct.pack(">BBQ", 0x80 | op, 127, n)
        with self.wlock:
            self.w.write(hdr + data)

    def send(self, obj):
        self._frame(1, json.dumps(obj).encode())


def serve_ws(ws):
    with lock:
        state["ws"] = ws
    print("[연결] 호스트 페이지와 연결됐어요.")
    if TURN["port"]:  # 호스트 페이지가 클라이언트에게 내장 중계 서버 정보를 알려 줌
        ws.send({"t": "turn", "port": TURN["port"], "uport": TURN["uport"], "user": TURN["user"], "pass": TURN["pass"]})
    ws.send({"t": "mons", "v": monitors()})
    try:
        while True:
            txt = ws.recv()
            if txt is None:
                break
            try:
                msgs = json.loads(txt)
            except ValueError:
                continue
            if isinstance(msgs, dict):
                msgs = [msgs]
            if not isinstance(msgs, list):
                continue
            # 파일 신호는 입력 잠금 밖에서 처리 (디스크 쓰기가 마우스·키 입력을 늦추지 않게)
            for m in [m for m in msgs if isinstance(m, dict) and str(m.get("t", "")).startswith("f")]:
                file_handle(m, ws)
            msgs = [m for m in msgs if not (isinstance(m, dict) and str(m.get("t", "")).startswith("f"))]
            replies = []
            with lock:
                state["last_seen"] = time.time()
                if not state["connected"]:
                    state["connected"] = True
                    print("[연결] 클라이언트 조작 신호를 받기 시작했어요.")
                for m in msgs[:500]:
                    if isinstance(m, dict):
                        try:
                            r = handle(m)
                            if r:
                                replies.append(r)
                        except Exception as e:
                            print("[오류]", e)
            for r in replies:
                ws.send(r)
    except OSError:
        pass
    finally:
        with lock:
            if state["ws"] is ws:
                state["ws"] = None
            release_all()
            restore_cursor()
        file_cleanup()
        print("[연결] 호스트 페이지 연결이 끊겼어요. 눌려 있던 키와 버튼을 모두 뗐어요.")


def cursor_pusher():
    # 호스트 커서 모양이 바뀌면 바로 알려 줌 (클라이언트가 자기 커서 모양을 맞춤)
    last = None
    while True:
        time.sleep(0.03)
        ws = state["ws"]
        if not ws or not state["connected"]:
            last = None
            continue
        c = cursor_name()
        if c != last:
            last = c
            try:
                ws.send({"t": "cs", "v": c})
            except OSError:
                pass


# ---------------- 내장 중계 서버 (TURN over TCP/TLS, RFC 8656 최소 구현) ----------------
# UDP가 막힌 클라이언트 네트워크용. 클라이언트 → (TCP 443) → 이 PC → (UDP, 같은 PC 안) → 호스트 브라우저
# 해외 중계 서버를 거치지 않고 두 PC 사이를 바로 잇는 경로라 중계 중 가장 빠름.
# (TLS는 Chrome이 자체 서명 인증서를 거부해서 쓰지 않음)
MAGIC = 0x2112A442
TURN_PORTS = (443, 8443)
TURN = {"port": 0, "uport": 0, "user": "rmoh", "pass": secrets.token_hex(12), "realm": "rmoh"}
TURN_NONCE = secrets.token_hex(8).encode()
A_USERNAME, A_MI, A_ERROR, A_CHANNEL, A_LIFETIME, A_PEER, A_DATA, A_REALM, A_NONCE, A_RELAYED, A_TRANSPORT, A_MAPPED, A_FP = \
    0x0006, 0x0008, 0x0009, 0x000C, 0x000D, 0x0012, 0x0013, 0x0014, 0x0015, 0x0016, 0x0019, 0x0020, 0x8028


def _attr(t, v):
    return struct.pack(">HH", t, len(v)) + v + b"\0" * (-len(v) % 4)


def xaddr(ip, port):
    return struct.pack(">BBHI", 0, 1, port ^ (MAGIC >> 16), struct.unpack(">I", socket.inet_aton(ip))[0] ^ MAGIC)


def unxaddr(v):
    if len(v) < 8 or v[1] != 1:
        return None  # IPv6 등은 지원 안 함
    port = struct.unpack(">H", v[2:4])[0] ^ (MAGIC >> 16)
    return socket.inet_ntoa(struct.pack(">I", struct.unpack(">I", v[4:8])[0] ^ MAGIC)), port


def stun_build(typ, tid, attrs, key=None):
    body = b"".join(_attr(t, v) for t, v in attrs)
    if key:
        hdr = struct.pack(">HHI", typ, len(body) + 24, MAGIC) + tid
        body += _attr(A_MI, hmac.new(key, hdr + body, hashlib.sha1).digest())
    hdr = struct.pack(">HHI", typ, len(body) + 8, MAGIC) + tid
    body += _attr(A_FP, struct.pack(">I", (zlib.crc32(hdr + body) ^ 0x5354554E) & 0xFFFFFFFF))
    return struct.pack(">HHI", typ, len(body), MAGIC) + tid + body


def stun_parse(msg):
    """(type, tid, {attr: value}, MESSAGE-INTEGRITY 위치)"""
    typ, ln = struct.unpack(">HH", msg[:4])
    attrs, pos, mi_pos = {}, 20, None
    while pos + 4 <= 20 + ln:
        t, l = struct.unpack(">HH", msg[pos:pos + 4])
        if t == A_MI:
            mi_pos = pos
        attrs.setdefault(t, msg[pos + 4:pos + 4 + l])
        pos += 4 + l + (-l % 4)
    return typ, msg[8:20], attrs, mi_pos


def turn_key():
    return hashlib.md5(f'{TURN["user"]}:{TURN["realm"]}:{TURN["pass"]}'.encode()).digest()


def mi_ok(msg, attrs, mi_pos):
    if mi_pos is None or attrs.get(A_USERNAME, b"").decode(errors="replace") != TURN["user"]:
        return False
    head = msg[:2] + struct.pack(">H", mi_pos - 20 + 24) + msg[4:20]
    return hmac.compare_digest(hmac.new(turn_key(), head + msg[20:mi_pos], hashlib.sha1).digest(), attrs[A_MI])


def error_attr(code, reason):
    return struct.pack(">HBB", 0, code // 100, code % 100) + reason.encode()


class TurnConn:
    def __init__(self, sock, addr):
        self.s, self.addr, self.wlock = sock, addr, threading.Lock()
        self.relay, self.chan_peer, self.peer_chan = None, {}, {}
        self.pad, self.alloc = True, (None, b"")  # alloc: 마지막 Allocate 응답 (UDP 재전송 대비)
        self.ip = sock.getsockname()[0]  # 클라이언트가 접속해 온 이 PC 주소 = 중계 주소로 알려 줌

    def send(self, data):
        with self.wlock:
            self.s.sendall(data)

    def read(self, n):
        b = b""
        while len(b) < n:
            c = self.s.recv(n - len(b))
            if not c:
                raise EOFError
            b += c
        return b

    def run(self):
        try:
            while True:
                h = self.read(4)
                if 0x40 <= h[0] <= 0x7F:  # ChannelData: 채널번호(2) 길이(2) 데이터 (TCP에서는 4바이트 맞춤)
                    num, ln = struct.unpack(">HH", h)
                    data = self.read(ln + (-ln % 4))[:ln]
                    self.on_chan(num, data)
                    continue
                ln = struct.unpack(">H", h[2:4])[0]
                msg = h + self.read(16 + ln)
                self.on_stun(msg)
        except (EOFError, OSError, struct.error):
            pass
        finally:
            self.close()

    def close(self):
        for x in (self.relay, self.s):
            try:
                x.close()
            except Exception:
                pass
        self.relay = None

    def on_chan(self, num, data):
        peer = self.chan_peer.get(num)
        if peer and self.relay:
            self.relay.sendto(data, peer)

    def on_stun(self, msg):
        typ, tid, a, mi_pos = stun_parse(msg)
        method = typ & 0x3EEF
        if typ == 0x0016:  # Send 표시: 피어로 데이터 전달 (인증 없음이 규격)
            peer = unxaddr(a.get(A_PEER, b""))
            if peer and self.relay and A_DATA in a:
                self.relay.sendto(a[A_DATA], peer)
            return
        if typ & 0x0110:  # 요청이 아니면 무시
            return
        if method == 0x0001:  # Binding
            return self.send(stun_build(0x0101, tid, [(A_MAPPED, xaddr(*self.addr))]))
        if not mi_ok(msg, a, mi_pos):
            return self.send(stun_build(method | 0x0110, tid, [(A_ERROR, error_attr(401, "Unauthorized")),
                                                               (A_REALM, TURN["realm"].encode()), (A_NONCE, TURN_NONCE)]))
        key, ok = turn_key(), method | 0x0100
        if method == 0x0003:  # Allocate
            if self.relay and tid == self.alloc[0]:  # 같은 요청 재전송 → 같은 응답
                return self.send(self.alloc[1])
            if self.relay:
                return self.send(stun_build(method | 0x0110, tid, [(A_ERROR, error_attr(437, "Allocation Mismatch"))], key))
            if a.get(A_TRANSPORT, b"\x11")[0] != 17:
                return self.send(stun_build(method | 0x0110, tid, [(A_ERROR, error_attr(442, "UDP only"))], key))
            self.relay = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.relay.bind(("0.0.0.0", 0))
            threading.Thread(target=self.relay_loop, args=(self.relay,), daemon=True).start()
            self.alloc = (tid, stun_build(ok, tid, [(A_RELAYED, xaddr(self.ip, self.relay.getsockname()[1])),
                                                    (A_MAPPED, xaddr(*self.addr)), (A_LIFETIME, struct.pack(">I", 600))], key))
            self.send(self.alloc[1])
        elif method == 0x0004:  # Refresh
            life = struct.unpack(">I", a.get(A_LIFETIME, b"\0\0\x02\x58"))[0]
            self.send(stun_build(ok, tid, [(A_LIFETIME, struct.pack(">I", min(life, 600)))], key))
            if life == 0:
                self.close()
        elif method == 0x0008:  # CreatePermission (보안은 따지지 않기로 해서 모든 피어 허용)
            self.send(stun_build(ok, tid, [], key))
        elif method == 0x0009:  # ChannelBind
            num = struct.unpack(">H", a.get(A_CHANNEL, b"\0\0")[:2])[0]
            peer = unxaddr(a.get(A_PEER, b""))
            if not (0x4000 <= num <= 0x7FFF) or not peer:
                return self.send(stun_build(method | 0x0110, tid, [(A_ERROR, error_attr(400, "Bad Request"))], key))
            self.chan_peer[num], self.peer_chan[peer] = peer, num
            self.send(stun_build(ok, tid, [], key))
        else:
            self.send(stun_build(method | 0x0110, tid, [(A_ERROR, error_attr(400, "Bad Request"))], key))

    def relay_loop(self, relay):
        while True:
            try:
                data, peer = relay.recvfrom(65535)
            except ConnectionResetError:  # Windows: 예전에 보낸 곳이 닫혀 있다는 알림일 뿐, 계속 받음
                continue
            except OSError:
                return
            num = self.peer_chan.get(peer)
            try:
                if num:
                    self.send(struct.pack(">HH", num, len(data)) + data + b"\0" * (-len(data) % 4 if self.pad else 0))
                else:
                    self.send(stun_build(0x0017, os.urandom(12), [(A_PEER, xaddr(*peer)), (A_DATA, data)]))
            except OSError:
                return


class UdpTurn(TurnConn):  # 같은 중계 로직, 보내기·끝내기만 UDP 방식 (TCP보다 지연 흔들림이 적음)
    def __init__(self, srv, addr, table):
        super().__init__(srv, addr)
        self.pad, self.table, self.seen = False, table, time.time()
        p = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        p.connect(addr)  # 이 클라이언트에게 나가는 쪽 주소 = 중계 주소
        self.ip = p.getsockname()[0]
        p.close()

    def send(self, data):
        self.s.sendto(data, self.addr)

    def close(self):
        if self.relay:
            self.relay.close()
        self.relay = None
        self.table.pop(self.addr, None)

    def feed(self, d):
        self.seen = time.time()
        if 0x40 <= d[0] <= 0x7F:
            num, ln = struct.unpack(">HH", d[:4])
            return self.on_chan(num, d[4:4 + ln])
        self.on_stun(d)


def turn_udp_server():
    srv = None
    for port in TURN_PORTS:
        try:
            srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            srv.bind(("0.0.0.0", port))
            break
        except OSError:
            srv.close()
            srv = None
    if not srv:
        print(f"[중계] UDP 포트 {TURN_PORTS} 를 열 수 없어 UDP 중계는 끕니다.")
        return
    TURN["uport"] = srv.getsockname()[1]
    print(f"[중계] 내장 중계 서버 대기 중: UDP {TURN['uport']}")
    table = {}
    while True:
        try:
            d, addr = srv.recvfrom(65535)
        except OSError:  # Windows: 닫힌 곳으로 보냈다는 알림(ConnectionResetError) 등 → 계속 받음
            continue
        try:
            t = table.get(addr)
            if not t:
                now = time.time()
                for c in [c for c in table.values() if now - c.seen > 600]:  # 10분 조용한 할당 정리
                    c.close()
                t = table[addr] = UdpTurn(srv, addr, table)
            t.feed(d)
        except Exception:  # 깨진 패킷 하나로 서버가 죽지 않게
            pass


def turn_server():
    srv = None
    for port in TURN_PORTS:
        try:
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            srv.bind(("0.0.0.0", port))
            srv.listen(16)
            break
        except OSError:
            srv.close()
            srv = None
    if not srv:
        print(f"[중계] 포트 {TURN_PORTS} 를 열 수 없어 내장 중계 서버를 끕니다.")
        return
    TURN["port"] = srv.getsockname()[1]
    print(f"[중계] 내장 중계 서버 대기 중: TCP {TURN['port']}")

    def serve(sock, addr):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        TurnConn(sock, addr).run()

    while True:
        try:
            sock, addr = srv.accept()
        except OSError:
            continue
        threading.Thread(target=serve, args=(sock, addr), daemon=True).start()


# ---------------- 호스트 브라우저 실행 (지연을 줄이는 옵션 포함) ----------------
BROWSERS = (r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
            r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
            r"%LocalAppData%\Google\Chrome\Application\chrome.exe",
            r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
            r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe")


def allow_firewall(name, program):
    # 방화벽이 켜져 있어도 외부 연결(중계·직접 연결)이 들어오게 허용 규칙 추가. 관리자 권한이 없으면 조용히 실패
    for args in (["delete", "rule", f"name={name}"],
                 ["add", "rule", f"name={name}", "dir=in", "action=allow", f"program={program}", "enable=yes", "profile=any"]):
        subprocess.run(["netsh", "advfirewall", "firewall", *args], capture_output=True)


def close_old_host_window(profile):
    # 지난번 호스트 창이 살아 있으면 새로 띄워도 그 창으로 합쳐져서 아래 실행 옵션이 적용되지 않음 → 먼저 닫음
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='chrome.exe' OR Name='msedge.exe'\" | "
          f"Where-Object {{ $_.CommandLine -like '*{profile}*' }} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force }}")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True)


def open_host_page():
    # 공유 선택창은 일부러 띄움: 자동 선택 옵션을 쓰면 Chrome이 시스템 소리를 빼고 화면만 잡음
    for p in BROWSERS:
        exe = os.path.expandvars(p)
        if os.path.isfile(exe):
            allow_firewall("RMOH v7.1 browser", exe)
            profile = os.environ.get("RMOH_PROFILE") or os.path.join(os.environ.get("LOCALAPPDATA", HERE), "RMOH", "browser")
            close_old_host_window(profile)
            # 받는 쪽이 영상을 모아 두지 말고 오는 즉시 화면에 내도록 알림 (실측: 영상 버퍼 68ms → 7ms)
            # --smooth: 네트워크가 많이 흔들려 화면이 뚝뚝 끊기면 예전처럼 버퍼를 둠
            trials = [] if "--smooth" in sys.argv else ["--force-fieldtrials=WebRTC-ForceSendPlayoutDelay/min_ms:0,max_ms:0/"]
            subprocess.Popen([exe, f"--app={ORIGIN}/", f"--user-data-dir={profile}", *trials,
                              "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
                              "--disable-backgrounding-occluded-windows", "--no-first-run",
                              # 실제 IP를 숨기지 않음 → 클라이언트가 이 PC 공인 IP로 TCP 직접 연결도 시도할 수 있음
                              "--disable-features=WebRtcHideLocalIpsWithMdns",
                              "--no-default-browser-check"])
            return
    webbrowser.open(ORIGIN + "/")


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
    # Windows는 주소 재사용을 켜면 같은 포트에 에이전트 두 개가 조용히 같이 떠서 신호가 엉뚱한 쪽으로 감 → 끔
    ThreadingHTTPServer.allow_reuse_address = False
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        print(f"[오류] {PORT}번 포트가 이미 사용 중이에요. 에이전트가 이미 켜져 있는지 확인하세요.")
        input("엔터를 누르면 종료돼요.")
        return
    try:  # 모니터 좌표를 실제 픽셀로 받음 (화면 배율 125% 등에서 모니터 위치가 어긋나지 않게)
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        user32.SetProcessDPIAware()
    restore_cursor()  # 지난번에 비정상 종료돼서 커서가 숨겨져 있었다면 복구
    # 검은 창을 X로 닫아도 커서가 돌아오게
    global _CTRL_HANDLER
    _CTRL_HANDLER = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)(lambda ev: (show_cursor(), False)[1])
    ctypes.windll.kernel32.SetConsoleCtrlHandler(_CTRL_HANDLER, True)
    srv.daemon_threads = True
    threading.Thread(target=watchdog, daemon=True).start()
    threading.Thread(target=cursor_pusher, daemon=True).start()
    threading.Thread(target=clip_watcher, daemon=True).start()
    if "--no-turn" not in sys.argv:
        allow_firewall("RMOH v7.1 relay", sys.executable)
        threading.Thread(target=turn_server, daemon=True).start()
        threading.Thread(target=turn_udp_server, daemon=True).start()
    print("=== RMOH v7.1 호스트 에이전트 ===")
    print("이 검은 창은 켜 둔 채로 두세요. 끄면 조작이 멈춰요.")
    print(f"브라우저에서 {ORIGIN} 페이지가 열려요.\n")
    if "--no-browser" not in sys.argv:
        open_host_page()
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
