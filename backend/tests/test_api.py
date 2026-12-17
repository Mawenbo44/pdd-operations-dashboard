import os
from pathlib import Path
import secrets
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from contextlib import closing

from fastapi.testclient import TestClient
from backend.api import create_app
from backend.directory import read
from deploy.login.members import Members, PRIMARY


class ReadApi(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.shop = "a" * 32
        self.url = "/api/v1/shops"
        self.path = f"{self.url}/{self.shop}/coverage?day=2026-01-02"
        self.registry = self.root / "registry.db"
        with closing(sqlite3.connect(self.registry)) as db:
            db.executescript("""
                CREATE TABLE accounts(id TEXT,label TEXT,status TEXT,mall TEXT,workspace TEXT);
                INSERT INTO accounts VALUES
                    ('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa','A','ready','42','primary'),
                    ('bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb','B','ready','43','other'),
                    ('cccccccccccccccccccccccccccccccc','C','binding',NULL,'primary');
            """)
        (self.root / self.shop).mkdir()
        self.data = self.root / self.shop / "pdd.db"
        with closing(sqlite3.connect(self.data)) as db:
            db.executescript("""
                CREATE TABLE detail_coverage(mall_id INTEGER,kind TEXT,day TEXT,status TEXT,
                                             row_count INTEGER,updated_at TEXT,message TEXT);
                INSERT INTO detail_coverage VALUES
                    (42,'daily','2026-01-02','partial',NULL,'12:00','private'),
                    (43,'daily','2026-01-02','complete',1,'13:00','private'),
                    (42,'daily','2026-01-03','complete',1,'14:00','private');
            """)
        member_path = self.root / "members.db"
        team = Members(member_path)
        password = secrets.token_urlsafe()
        team.enroll(team.invite(PRIMARY, "viewer"), "test-reader", password, "reserved",
                    expected_role="viewer")
        with patch.dict(os.environ, PDD_API_ACCOUNTS=str(self.root),
                        PDD_API_MEMBERS=str(member_path), PDD_API_ADMIN_FILE=""):
            self.client = TestClient(create_app())
        self.addCleanup(self.client.close)
        login = self.client.post("/api/v1/auth/login", json={"username":"test-reader", "password":password})
        self.assertEqual(login.status_code, 200)
        self.client.headers["Authorization"] = "Bearer " + login.json()["access_token"]

    def test_auth(self):
        del self.client.headers["Authorization"]
        self.assertEqual(self.client.get(self.url).status_code, 401)
        self.assertEqual(self.client.get(self.path, headers={"Authorization":"Bearer wrong"}).status_code, 401)

    def test_workspace(self):
        result = self.client.get(self.url, headers={"X-Pdd-Workspace":"other"}).json()
        self.assertEqual([s["label"] for s in result], ["A","C"])
        self.assertEqual(self.client.get(self.path.replace(self.shop,"b"*32)).status_code, 404)
        self.assertEqual(self.client.get(self.path.replace(self.shop,"c"*32)).status_code, 409)

    def test_coverage_rechecks_registration_before_return(self):
        # Leave pdd.db intact, as remove_account does for historical data.
        for change, status in [
            ("UPDATE accounts SET workspace='other' WHERE id=?", 404),
            ("UPDATE accounts SET status='binding' WHERE id=?", 409),
            ("UPDATE accounts SET mall='43' WHERE id=?", 409),
            ("DELETE FROM accounts WHERE id=?", 404),
        ]:
            with self.subTest(change=change):
                with closing(sqlite3.connect(self.registry)) as db, db:
                    db.execute("UPDATE accounts SET workspace='primary',status='ready',mall='42' WHERE id=?",
                               (self.shop,))

                def change_during_read(path, query, params):
                    rows = read(path, query, params)
                    if path == self.data:
                        with closing(sqlite3.connect(self.registry)) as db, db:
                            db.execute(change, (self.shop,))
                    return rows

                with patch("backend.api.read", side_effect=change_during_read):
                    response = self.client.get(self.path)
                self.assertEqual(response.status_code, status)
                self.assertNotIn("sources", response.json())

    def test_single_canonical_business_day(self):
        path = self.path.split("?")[0]
        for days in [[], [""], ["0"], ["1767312000"], ["20260102"], ["2026-1-2"],
                     ["2026-02-29"], ["2026-W01-5"], ["2026-01-02T00:00:00+14:00"],
                     ["2026-01-02", "2026-01-02"], ["2026-01-02", "2026-01-03"]]:
            with self.subTest(days=days):
                response = self.client.get(path, params=[("day", d) for d in days])
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json(), {"detail": "invalid_request"})
        self.assertEqual(self.client.get(path, params={"day": "2024-02-29"}).json()["day"], "2024-02-29")

    def test_read_only(self):
        before = {p:p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        result = self.client.get(self.path).json()
        self.assertEqual(result["sources"], [
            dict(kind="daily",status="partial",row_count=None,updated_at="12:00")])
        self.assertEqual(self.client.get(self.path[:-1]+"4").json()["sources"], [])
        self.assertEqual(self.client.post(self.path).status_code, 405)
        self.assertEqual(before, {p:p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_missing_database(self):
        self.data.unlink()
        self.assertEqual(self.client.get(self.path).status_code, 503)
        self.assertFalse(self.data.exists())

    def test_legacy_registry(self):
        with closing(sqlite3.connect(self.registry)) as db:
            db.execute("ALTER TABLE accounts DROP COLUMN workspace")
        self.assertEqual(self.client.get(self.url).status_code, 503)

    def test_busy_writer(self):
        with closing(sqlite3.connect(self.data)) as db:
            db.execute("BEGIN EXCLUSIVE")
            self.assertEqual(self.client.get(self.path).status_code, 503)
            db.rollback()
        self.assertEqual(self.client.get(self.path).status_code, 200)

    def test_collector_schema(self):
        from work import detail_store
        from work.account_manager import SCHEMA

        self.registry.unlink()
        self.data.unlink()
        with closing(sqlite3.connect(self.registry)) as db, db:
            db.execute(SCHEMA)
            db.execute("INSERT INTO accounts(id,label,status,mall,workspace) VALUES(?,?,?,?,?)",
                       (self.shop, "A", "ready", "42", "primary"))
        with closing(detail_store.connect(self.data)) as db:
            detail_store.save_daily(db, 42, [dict(stateDate="2026-01-02", payOrdrCnt=0,
                                                  payOrdrAmt=0, sucRfOrdrAmt1d=0)])
            row = self.client.get(self.path).json()["sources"][0]
            self.assertEqual((row["kind"], row["status"], row["row_count"]), ("daily", "partial", 1))
            # Only the provider can distinguish zero refunds from an absent count.
            detail_store.save_daily(db, 42, [dict(stateDate="2026-01-02", payOrdrCnt=0,
                                                  payOrdrAmt=0, sucRfOrdrAmt1d=0, sucRfOrdrCnt1d=0)])
            row = self.client.get(self.path).json()["sources"][0]
            self.assertEqual((row["kind"], row["status"], row["row_count"]), ("daily", "complete", 1))
