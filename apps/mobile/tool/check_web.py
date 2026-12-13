"""Exercise the Dart client against the Web handlers with temporary, synthetic data."""
import datetime as dt
import json
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / p) for p in ("work", "deploy/login", "tests")]

import account_manager
import auth
import decisions
import members
import native_web
import shop_assistant
import test_decisions


class FixtureSite(auth.Handler, native_web.Gateway):
    def do_GET(self):
        if urlsplit(self.path).path not in (
            "/me", "/accounts/data", "/desk/v1/decisions", "/desk/v1/assistant"
        ):
            return self.reply(404)
        return self.dashboard()

    def do_POST(self):
        if self.path in ("/login", "/logout"):
            return super().do_POST()
        if self.path == "/desk/v1/assistant":
            return self.dashboard()
        return self.reply(404)

    def dashboard(self):
        actor = self.actor()
        if not actor:
            return self.reply(401, {})
        # Stand in for the authenticated reverse proxy on this isolated server.
        for name, value in (("Gateway", "1"), ("Workspace", actor["workspace"]),
                            ("Role", actor["role"])):
            key = "X-Pdd-" + name
            del self.headers[key]
            self.headers[key] = value
        return native_web.Gateway.dispatch(self)


def sample_report(folder, mall, label, section, window):
    fixture = test_decisions.sample()
    offset = dt.datetime.now(decisions.TZ).date() - dt.date.fromisoformat(fixture[0]["today"])

    def shift(match):
        return str(dt.date.fromisoformat(match.group()) + offset)

    adjusted = re.sub(r"\d{4}-\d{2}-\d{2}", shift, json.dumps(fixture))
    return decisions.analyze(*json.loads(adjusted), window=window)


def populate(base, team):
    owner = team.enroll(team.invite(members.PRIMARY, "owner"), "fixture-owner",
                        secrets.token_urlsafe(), "reserved", expected_role="owner")
    password = secrets.token_urlsafe()
    team.enroll(team.invite(owner, "viewer"), "fixture-reader", password, "reserved",
                expected_role="viewer")
    with closing(sqlite3.connect(base / "registry.db")) as db, db:
        db.execute(account_manager.SCHEMA)
        for i, letter in enumerate("abcd"):
            workspace = owner["workspace"] if i < 3 else "primary"
            db.execute("insert into accounts (id,label,mall,status,workspace) values (?,?,?,'ready',?)",
                       (letter * 32, f"fixture-{letter}", str(i + 1), workspace))
    return password


def main():
    dart = shutil.which("dart")
    if not dart:
        raise SystemExit("请先把 Dart 加入 PATH")
    with tempfile.TemporaryDirectory() as folder, \
            ThreadingHTTPServer(("127.0.0.1", 0), FixtureSite) as server:
        base = Path(folder)
        origin = f"http://127.0.0.1:{server.server_port}"
        server.members = members.Members(base / "members.db")
        password = populate(base, server.members)
        with patch.object(account_manager, "BASE", base), \
                patch.object(auth, "ORIGIN", origin), \
                patch.object(auth, "admin_record", return_value=("reserved", None)), \
                patch.object(native_web, "ORIGIN", origin), \
                patch.object(native_web.merchant_console, "fetch", sample_report), \
                patch.object(shop_assistant, "capabilities",
                             return_value=dict(version=1, standard=False, deep=False)), \
                patch.object(shop_assistant, "call_provider", side_effect=AssertionError) as model:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                script = Path(__file__).with_name("check_web.dart")
                subprocess.run([dart, str(script), str(server.server_port)],
                               input=password + "\n", text=True, timeout=75, check=True)
                model.assert_not_called()
                if auth.sessions:
                    raise RuntimeError("退出后测试会话仍存在")
            finally:
                server.shutdown()
                worker.join()


if __name__ == "__main__":
    main()
