import crypt
import hmac
import os
import secrets
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

PAGE = Path(__file__).with_name("login.html").read_text(encoding="utf-8-sig")
CREDENTIAL = Path(os.environ["CREDENTIALS_DIRECTORY"]) / "users"
ORIGIN = "https://pdd.aitianhui.cn"
sessions = {}
lock = threading.Lock()
ttl = 12 * 3600

class Handler(BaseHTTPRequestHandler):
    def reply(self, status, body="", **headers):
        data = body.encode()
        self.send_response(status)
        for key,value in headers.items():
            self.send_header(key,value)
        self.send_header("Content-Type","text/html; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def token(self):
        jar = SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie",""))
            return jar["__Host-pdd_session"].value
        except (ValueError,KeyError):
            return ""

    def do_GET(self):
        with lock:
            valid = sessions.get(self.token(),0) > time.monotonic()
        if self.path == "/check":
            return self.reply(204 if valid else 401)
        if self.path.split("?")[0] != "/login":
            return self.reply(404)
        if valid:
            return self.reply(303, Location="/")
        self.reply(200,PAGE)

    def do_POST(self):
        if self.headers.get("Origin") != ORIGIN:
            return self.reply(403)
        if self.path != "/login":
            return self.reply(404)
        try:
            n = int(self.headers.get("Content-Length","0"))
            if not 0 < n <= 4096:
                return self.reply(413)
            form = parse_qs(self.rfile.read(n).decode(),max_num_fields=2)
            user = form["username"][0]
            password = form["password"][0]
            account, hashed = CREDENTIAL.read_text().strip().split(":",1)
            good = hmac.compare_digest(crypt.crypt(password,hashed) or "",hashed) and hmac.compare_digest(user.encode(),account.encode())
        except (KeyError,ValueError,UnicodeError):
            good = False
        if not good:
            return self.reply(401,PAGE.replace("<!--ERROR-->","用户名或密码有误，请重新输入。"))
        token=secrets.token_urlsafe(32)
        now=time.monotonic()
        with lock:
            for old in [k for k,v in sessions.items() if v<=now]: del sessions[old]
            sessions.pop(self.token(),None)
            sessions[token]=now+ttl
        self.reply(303,Location="/",**{"Set-Cookie":f"__Host-pdd_session={token}; Path=/; Max-Age={ttl}; HttpOnly; Secure; SameSite=Lax"})

ThreadingHTTPServer(("127.0.0.1",18768),Handler).serve_forever()
