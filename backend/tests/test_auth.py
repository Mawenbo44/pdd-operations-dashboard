"""Exercise real Web membership rules with synthetic accounts and temporary databases."""
from contextlib import closing
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.api import create_app
from backend.auth import LOGIN_LIMIT, TTL
from backend.directory import MemberReader
from deploy.login.members import Members, PRIMARY, derive


LOGIN = "/api/v1/auth/login"
ME = "/api/v1/auth/me"
LOGOUT = "/api/v1/auth/logout"
TEAM = "/api/v1/members"
SHOPS = "/api/v1/shops"


class AuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.template = Path(tmp.name) / "fixture.db"
        members = Members(cls.template)
        cls.password = secrets.token_urlsafe()

        def register(issuer, name, role):
            return members.enroll(members.invite(issuer, role), name, cls.password,
                                  "reserved", expected_role=role)

        cls.owner = register(PRIMARY, "store.owner", "owner")
        cls.other = register(PRIMARY, "another.owner", "owner")
        cls.viewer = register(cls.owner, "shop.reader", "viewer")
        cls.operator = register(cls.owner, "shop.operator", "operator")
        cls.staff = register(PRIMARY, "home.reader", "viewer")

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "members.db"
        shutil.copyfile(self.template, self.path)
        self.members = Members(self.path)
        self.registry = self.root / "registry.db"
        with closing(sqlite3.connect(self.registry)) as db, db:
            db.execute("CREATE TABLE accounts(id TEXT,label TEXT,status TEXT,mall TEXT,workspace TEXT)")
            db.executemany("INSERT INTO accounts VALUES (?,?,'ready',?,?)", [
                ("a"*32, "同名店", "10", self.owner["workspace"]),
                ("b"*32, "同名店", "20", self.other["workspace"]),
            ])
        self.legacy = secrets.token_urlsafe()
        self.client = self.new_client()

    def new_client(self, admin_file=""):
        with patch.dict(os.environ, PDD_API_ACCOUNTS=str(self.root), PDD_API_MEMBERS=str(self.path),
                        PDD_API_ADMIN_FILE=str(admin_file), PDD_API_TOKEN=self.legacy,
                        PDD_API_WORKSPACE=self.other["workspace"]):
            client = TestClient(create_app())
        self.addCleanup(client.close)
        return client

    def signin(self, name="shop.reader", client=None):
        response = (client or self.client).post(LOGIN, json={"username":name, "password":self.password})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertNotIn("set-cookie", response.headers)
        grant = response.json()
        self.assertEqual(set(grant), {"access_token", "token_type", "expires_in"})
        self.assertEqual(grant["expires_in"], TTL)
        return {"Authorization": "Bearer " + grant["access_token"]}

    def test_member_required_even_with_old_config(self):
        headers = {"Authorization":"Bearer " + self.legacy, "X-Pdd-Role":"owner"}
        for url in (ME, SHOPS, TEAM, f"{SHOPS}/{'a'*32}/coverage?day=2026-01-02"):
            self.assertEqual(self.client.get(url).status_code, 401)
            self.assertEqual(self.client.get(url, headers=headers).status_code, 401)
        with patch.dict(os.environ, {"PDD_API_ACCOUNTS":str(self.root),
                                    "PDD_API_WORKSPACE":"primary","PDD_API_TOKEN":self.legacy}, clear=True):
            with self.assertRaises(KeyError):
                create_app()

    def test_canonical_identity_and_permissions(self):
        for actor in (self.owner, self.operator, self.viewer):
            with self.subTest(role=actor["role"]):
                headers = self.signin("  " + actor["username"].upper() + "  ")
                result = self.client.get(ME, headers=headers)
                profile = result.json()
                self.assertEqual(set(profile), {*actor, "permissions"})
                self.assertEqual({key:profile[key] for key in actor}, actor)
                self.assertIn("shops:read", profile["permissions"])
                self.assertIn("coverage:read", profile["permissions"])
                self.assertEqual("members:read" in profile["permissions"], actor == self.owner)
                self.assertEqual(self.client.get(SHOPS, headers=headers).json()[0]["id"], "a"*32)
                self.assertEqual(result.headers["cache-control"], "no-store")

    def test_team_scoped_owner_only(self):
        for user in (self.viewer, self.operator):
            headers = {**self.signin(user["username"]), "X-Pdd-Role":"owner"}
            self.assertEqual(self.client.get(TEAM, headers=headers).status_code, 403)
        headers = self.signin(self.owner["username"])
        self.members.disable(self.owner, self.viewer["id"])
        rows = self.client.get(TEAM, headers=headers).json()
        self.assertEqual({row["username"] for row in rows}, {"shop.reader", "shop.operator"})
        for row in rows:
            self.assertEqual(set(row), {"id", "username", "role", "active"})
            self.assertEqual(row["active"], row["role"] == "operator")
        for index in range(2):
            page = self.client.get(f"{TEAM}?limit=1&offset={index}", headers=headers).json()
            self.assertEqual(page, rows[index:index+1])
        self.assertEqual(self.client.get(TEAM+"?limit=101", headers=headers).status_code, 422)
        self.assertEqual(self.client.post(TEAM, headers=headers).status_code, 405)

    def test_same_label_different_workspaces_and_empty_workspace(self):
        for user, expected in [(self.owner, "a"*32), (self.other, "b"*32), (self.staff, None)]:
            headers = {**self.signin(user["username"]), "X-Pdd-Workspace":self.other["workspace"]}
            shops = self.client.get(SHOPS+"?workspace=primary", headers=headers).json()
            self.assertEqual([s["id"] for s in shops], [expected] if expected else [])
            foreign = "a"*32 if expected == "b"*32 else "b"*32
            url = f"{SHOPS}/{foreign}/coverage?day=2026-01-02"
            self.assertEqual(self.client.get(url, headers=headers).status_code, 404)

    def test_invalid_inputs_never_echo_password(self):
        for payload in ({"password":self.password}, {"username":"x","password":self.password,"role":"owner"},
                        {"username":"x","password":{"value":self.password}}):
            result = self.client.post(LOGIN, json=payload)
            self.assertEqual(result.status_code, 422)
            self.assertNotIn(self.password, result.text)
            self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertEqual(self.client.post(LOGIN, content="x"*5000).status_code, 413)

    def test_wrong_password_unknown_or_disabled_same_response(self):
        self.members.disable(self.owner, self.viewer["id"])
        for name, password in [("missing", self.password), ("store.owner", secrets.token_urlsafe()),
                               ("shop.reader", self.password)]:
            result = self.client.post(LOGIN, json={"username":name, "password":password})
            self.assertEqual(result.status_code, 401)
            self.assertEqual(result.json(), {"detail":"invalid_credentials"})

    def test_disabled_member_or_parent_invalidates_sessions(self):
        reader = self.signin()
        operator = self.signin(self.operator["username"])
        owner = self.signin(self.owner["username"])
        self.members.disable(self.owner, self.viewer["id"])
        self.assertEqual(self.client.get(SHOPS, headers=reader).status_code, 401)
        self.assertEqual(self.client.get(ME, headers=operator).status_code, 200)
        self.members.disable(PRIMARY, self.owner["id"])
        self.assertEqual(self.client.get(TEAM, headers=owner).status_code, 401)
        self.assertEqual(self.client.get(SHOPS, headers=operator).status_code, 401)

    def test_reactivation_does_not_revive_owner_or_team_session(self):
        staff = self.signin()
        owner = self.signin(self.owner['username'])
        self.members.disable(PRIMARY, self.owner["id"])
        with self.members.db(True) as db:
            db.execute("UPDATE members SET active=1 WHERE id=?", (self.owner["id"],))
        for headers in (staff, owner):
            self.assertEqual(self.client.get(ME, headers=headers).status_code, 401)
        self.assertEqual(self.client.get(ME, headers=self.signin()).status_code, 200)

    def test_role_and_workspace_change_require_new_login(self):
        headers = self.signin()
        with self.members.db(True) as db:
            db.execute("UPDATE members SET role='operator' WHERE id=?", (self.viewer["id"],))
        self.assertEqual(self.client.get(ME, headers=headers).status_code, 401)
        fresh = self.signin()
        self.assertEqual(self.client.get(ME, headers=fresh).json()["role"], "operator")
        with self.members.db(True) as db:
            db.execute("UPDATE members SET workspace=? WHERE id=?", (self.other["workspace"], self.viewer["id"]))
        self.assertEqual(self.client.get(SHOPS, headers=fresh).status_code, 401)
        self.assertEqual(self.client.get(SHOPS, headers=self.signin()).json()[0]["id"], "b"*32)

    def test_member_credential_rotation(self):
        headers = self.signin()
        replacement = secrets.token_urlsafe()
        salt = secrets.token_bytes(16)
        with self.members.db(True) as db:
            db.execute("UPDATE members SET salt=?,derived=? WHERE id=?",
                       (salt, derive(replacement, salt), self.viewer["id"]))
        self.assertEqual(self.client.get(ME, headers=headers).status_code, 401)
        result = self.client.post(LOGIN, json={"username":self.viewer["username"],"password":replacement})
        self.assertEqual(result.status_code, 200)

    def test_credential_change_during_login_does_not_issue_a_session(self):
        def rotate(password, salt):
            with self.members.db(True) as db:
                db.execute("UPDATE members SET salt=? WHERE id=?", (secrets.token_bytes(16), self.viewer["id"]))
            return derive(password, salt)

        with patch("backend.directory.derive", side_effect=rotate):
            result = self.client.post(LOGIN, json={"username":"shop.reader","password":self.password})
        self.assertEqual(result.status_code, 401)

    def test_unrecognized_role_denied(self):
        headers = self.signin()
        with self.members.db(True) as db:
            db.execute("UPDATE members SET role='unknown' WHERE id=?", (self.viewer["id"],))
        self.assertEqual(self.client.get(SHOPS, headers=headers).status_code, 401)
        result = self.client.post(LOGIN, json={"username":"shop.reader","password":self.password})
        self.assertEqual(result.status_code, 401)

    def test_database_lock_is_temporary(self):
        headers = self.signin()
        with closing(sqlite3.connect(self.path)) as writer:
            writer.execute("BEGIN EXCLUSIVE")
            result = self.client.get(SHOPS, headers=headers)
            self.assertEqual(result.status_code, 503)
            self.assertEqual(result.json(), {"detail":"data_unavailable"})
            writer.rollback()
        self.assertEqual(self.client.get(ME, headers=headers).status_code, 200)

    def test_logout_expiry_and_restart(self):
        first, second = self.signin(), self.signin()
        self.assertNotEqual(first, second)
        self.assertEqual(self.client.post(LOGOUT, headers=first).status_code, 204)
        self.assertEqual(self.client.get(ME, headers=first).status_code, 401)
        self.assertEqual(self.client.get(ME, headers=second).status_code, 200)
        self.assertEqual(self.new_client().get(ME, headers=second).status_code, 401)
        with patch("backend.auth.time", **{"monotonic.return_value":float("inf")}):
            self.assertEqual(self.client.get(ME, headers=second).status_code, 401)

    def test_member_db_unavailable_does_not_fall_back_or_recreate(self):
        headers = self.signin()
        self.path.unlink()
        self.assertEqual(self.client.get(SHOPS, headers=headers).status_code, 503)
        self.assertEqual(self.client.post(LOGOUT, headers=headers).status_code, 204)
        self.assertFalse(self.path.exists())

    def test_login_reads_and_logout_leave_both_databases_unchanged(self):
        before = {p.name:p.read_bytes() for p in self.root.iterdir()}
        headers = self.signin(self.owner["username"])
        for url in (ME, TEAM, SHOPS):
            self.assertEqual(self.client.get(url, headers=headers).status_code, 200)
        self.client.post(LOGOUT, headers=headers)
        with self.assertRaises(PermissionError):
            MemberReader(self.path).disable(self.owner, self.viewer["id"])
        self.assertEqual(before, {p.name:p.read_bytes() for p in self.root.iterdir()})

    def test_login_throttle(self):
        with patch.object(MemberReader, "authenticate", return_value=None):
            for _ in range(LOGIN_LIMIT):
                self.assertEqual(self.client.post(LOGIN, json={"username":"x","password":"y"}).status_code, 401)
            result = self.client.post(LOGIN, json={"username":"x","password":"y"})
            self.assertEqual(result.status_code, 429)
            self.assertGreater(int(result.headers["retry-after"]), 0)

    def test_admin_unavailable_and_disabled(self):
        path = self.root / "users"
        path.write_text("reserved:*", encoding="utf-8")
        client = self.new_client(path)
        payload = {"username":"reserved","password":self.password}
        self.assertEqual(client.post(LOGIN, json=payload).status_code, 401)
        self.signin(client=client)
        path.write_text("reserved:placeholder", encoding="utf-8")
        with patch("backend.directory.verify_admin", side_effect=OSError):
            self.assertEqual(client.post(LOGIN, json=payload).status_code, 503)

    def test_primary_admin_explicitly_configured_and_limited_to_primary(self):
        # The Web primary credential uses Linux crypt. Stub that OS boundary on Windows.
        path = self.root / "users"
        encoded = secrets.token_hex()
        path.write_text("reserved:" + encoded, encoding="utf-8")
        client = self.new_client(path)
        with patch("backend.directory.verify_admin", return_value=True):
            headers = self.signin("reserved", client)
            self.assertEqual(client.post(LOGIN, json={"username":"RESERVED","password":self.password}).status_code, 401)
        self.assertEqual(client.get(ME, headers=headers).json()["workspace"], "primary")
        self.assertEqual([m["id"] for m in client.get(TEAM, headers=headers).json()], [self.staff["id"]])
        self.assertEqual(client.get(SHOPS, headers=headers).json(), [])
        path.write_text("reserved:" + secrets.token_hex(), encoding="utf-8")
        self.assertEqual(client.get(ME, headers=headers).status_code, 401)
