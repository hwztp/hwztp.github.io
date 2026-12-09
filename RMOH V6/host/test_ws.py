# -*- coding: utf-8 -*-
"""host_agent의 WebSocket 처리와 이동 신호 처리 자체 점검. 실행: py test_ws.py"""
import io, json, os, struct, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import host_agent as A


def masked(op, payload, mask=b"\x01\x02\x03\x04"):
    n = len(payload)
    hdr = bytes([0x80 | op]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n))
    return hdr + mask + bytes(b ^ mask[i & 3] for i, b in enumerate(payload))


# RFC 6455 예시 키
assert A.ws_accept("dGhlIHNhbXBsZSBub25jZQ==") == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="

big = json.dumps([{"t": "kd", "c": "KeyA"}] * 20).encode()  # 126자 이상 → 16비트 길이 형식
stream = masked(1, b'{"t":"ping","ts":5}') + masked(9, b"hi") + masked(1, big) + masked(8, b"")
out = io.BytesIO()
ws = A.WS(io.BytesIO(stream), out)
assert ws.recv() == '{"t":"ping","ts":5}'
assert json.loads(ws.recv())[0]["c"] == "KeyA"   # 중간의 ping 프레임에는 pong으로 답함
assert out.getvalue() == b"\x8a\x02hi"
assert ws.recv() is None                          # close 프레임
out.truncate(0); out.seek(0)
ws.send({"t": "cs", "v": "text"})
body = b'{"t": "cs", "v": "text"}'
assert out.getvalue() == bytes([0x81, len(body)]) + body

# 이동 신호: 실제 입력은 막고 보낸 값만 기록
sent = []
A._send = lambda *items: sent.extend(items)
A.handle({"t": "reset"})
A.handle({"t": "mr", "s": 1, "x": 10, "y": 5})
A.handle({"t": "mr", "s": 3, "x": 30, "y": 5})   # 2번이 빠져도 누적값이라 30만큼 이동
A.handle({"t": "mr", "s": 2, "x": 20, "y": 5})   # 늦게 온 옛 신호는 무시
assert [(i.u.mi.dx, i.u.mi.dy) for i in sent] == [(10, 5), (20, 0)], [(i.u.mi.dx, i.u.mi.dy) for i in sent]
sent.clear()
A.handle({"t": "ma", "s": 5, "x": 0.5, "y": 0.5})
A.handle({"t": "ma", "s": 4, "x": 0.1, "y": 0.1})  # 옛 위치 무시
assert len(sent) == 1 and sent[0].u.mi.dx == 32768
assert A.handle({"t": "ping", "ts": 7}) == {"t": "pong", "ts": 7}

# ---- 내장 중계 서버(TURN): 실제 소켓으로 인증·할당·Send/Data·ChannelBind 왕복 ----
import socket, threading, time
A.TURN_PORTS = (0,)
threading.Thread(target=A.turn_server, daemon=True).start()
for _ in range(50):
    if A.TURN["port"]:
        break
    time.sleep(0.05)


def turn_session():
    c = socket.create_connection(("127.0.0.1", A.TURN["port"]))

    def read(n):
        b = b""
        while len(b) < n:
            b += c.recv(n - len(b))
        return b

    def req(typ, attrs, key=None):
        c.sendall(A.stun_build(typ, os.urandom(12), attrs, key))
        h = read(20)
        msg = h + read(struct.unpack(">H", h[2:4])[0])
        return A.stun_parse(msg)

    typ, _, a, _ = req(0x0003, [(A.A_TRANSPORT, b"\x11\0\0\0")])
    assert typ == 0x0113 and a[A.A_ERROR][2:4] == b"\x04\x01", "인증 없으면 401"
    key = A.turn_key()
    auth = [(A.A_USERNAME, b"rmoh"), (A.A_REALM, b"rmoh"), (A.A_NONCE, a[A.A_NONCE])]
    typ, _, bad, _ = req(0x0003, [(A.A_TRANSPORT, b"\x11\0\0\0")] + auth, b"x" * 16)
    assert typ == 0x0113, "틀린 비밀번호 거절"
    typ, _, a, mi = req(0x0003, [(A.A_TRANSPORT, b"\x11\0\0\0")] + auth, key)
    assert typ == 0x0103, hex(typ)
    relay = A.unxaddr(a[A.A_RELAYED])
    peer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); peer.bind(("127.0.0.1", 0)); peer.settimeout(2)
    paddr = peer.getsockname()
    assert req(0x0008, [(A.A_PEER, A.xaddr(*paddr))] + auth, key)[0] == 0x0108
    c.sendall(A.stun_build(0x0016, os.urandom(12), [(A.A_PEER, A.xaddr(*paddr)), (A.A_DATA, b"hello")]))
    data, src = peer.recvfrom(100)
    assert data == b"hello" and src[1] == relay[1]
    peer.sendto(b"back", ("127.0.0.1", relay[1]))
    h = read(20); typ, _, a, _ = A.stun_parse(h + read(struct.unpack(">H", h[2:4])[0]))
    assert typ == 0x0017 and a[A.A_DATA] == b"back"
    assert req(0x0009, [(A.A_CHANNEL, b"\x40\x01\0\0"), (A.A_PEER, A.xaddr(*paddr))] + auth, key)[0] == 0x0109
    c.sendall(b"\x40\x01\x00\x03abc\x00")
    assert peer.recvfrom(100)[0] == b"abc"
    peer.sendto(b"xyz12", ("127.0.0.1", relay[1]))
    assert read(4) == b"\x40\x01\x00\x05" and read(8)[:5] == b"xyz12"
    c.close(); peer.close()


turn_session()
print("OK")
