# -*- coding: utf-8 -*-
"""외부(클라이언트)에서 이 호스트로 TCP 연결이 들어오는지 확인. 파일은 하나도 보여 주지 않음.
실행: py 연결_테스트.py  → 클라이언트 브라우저 주소창에 http://<호스트IP>:443 , :8443 , :3478 입력"""
import socket, threading
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

PORTS = (443, 8443, 3478)


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        body = f"RMOH 연결 테스트 성공: 포트 {self.server.server_port} 로 호스트에 들어왔어요.".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *a):
        print(f"[접속] {self.client_address[0]} → 포트 {self.server.server_port}")


ips = [i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
for p in PORTS:
    try:
        srv = ThreadingHTTPServer(("0.0.0.0", p), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        print(f"대기 중: 포트 {p}")
    except OSError as e:
        print(f"포트 {p} 사용 불가: {e}")
print("이 PC 주소:", ", ".join(ips))
print("클라이언트 브라우저에서 위 주소로 http://주소:포트 를 열어 보세요. 끝내려면 엔터.")
input()
