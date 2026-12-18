"""Offline sign-in, session and credential migration tests. No identity files from the host."""
from contextlib import closing
from io import BytesIO
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from deploy.login import auth, members


class WebAuthTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.users = self.root / 'users'
        self.users.write_text('reserved:*', encoding='utf-8')
        self.secret = secrets.token_urlsafe(24)
        self.startPatch(patch.dict(os.environ, CREDENTIALS_DIRECTORY=str(self.root)))
        self.startPatch(patch.object(auth, 'sessions', {}))
        self.startPatch(patch.object(auth, 'attempts', {}))
        self.members = members.Members(self.root / 'members.db')
        self.server = SimpleNamespace(members=self.members)

    def startPatch(self, p):
        self.addCleanup(p.stop)
        return p.start()

    def request(self, path, form=None, cookie='', headers=None):
        h = auth.Handler.__new__(auth.Handler)
        h.path, h.server = path, self.server
        body = urlencode(form or {}).encode()
        h.headers = {'Origin':auth.ORIGIN, 'Cookie':cookie, 'Content-Length':str(len(body)), **(headers or {})}
        h.rfile = BytesIO(body)
        h.reply = lambda status, body='', **response: (status, response)
        return h.do_GET() if form is None else h.do_POST()

    def register(self, name='reader', role='viewer', issuer=members.PRIMARY):
        return self.members.enroll(self.members.invite(issuer, role), name, self.secret, 'reserved',
                                   expected_role=role)

    def signin(self, name='reader'):
        status, response = self.request('/login', dict(username=name, password=self.secret))
        self.assertEqual(status, 303)
        self.assertIn('HttpOnly; Secure; SameSite=Lax', response['Set-Cookie'])
        return response['Set-Cookie'].split(';')[0]

    def test_password_role_and_disable_reenable_revoke_session(self):
        actor = self.register()
        for field, value in [('active', 0), ('role', 'operator'), ('salt', secrets.token_bytes(16))]:
            cookie = self.signin()
            self.assertEqual(self.request('/check', cookie=cookie)[0], 204)
            with self.members.db(True) as db:
                old = db.execute('SELECT '+field+' FROM members').fetchone()[0]
                db.execute('UPDATE members SET '+field+'=? WHERE id=?', (value, actor['id']))
                db.execute('UPDATE members SET '+field+'=? WHERE id=?', (old, actor['id']))
            self.assertEqual(self.request('/check', cookie=cookie)[0], 401)
            self.assertFalse(auth.sessions)

    def test_owner_reenable_does_not_restore_staff_session(self):
        owner = self.register('shop.owner', 'owner')
        self.register(issuer=owner)
        cookie = self.signin()
        self.members.disable(members.PRIMARY, owner['id'])
        with self.members.db(True) as db:
            db.execute("UPDATE members SET active=1 WHERE id=?", (owner['id'],))
        self.assertEqual(self.request('/check', cookie=cookie)[0], 401)
        self.assertEqual(self.request('/check', cookie=self.signin())[0], 204)

    def test_credential_changed_during_signin(self):
        self.register()
        derive = members.derive
        def changed(password, salt):
            with self.members.db(True) as db:
                db.execute('UPDATE members SET salt=?', (secrets.token_bytes(16),))
            return derive(password, salt)
        with patch.object(members, 'derive', changed):
            result = self.request('/login', dict(username='reader', password=self.secret))
        self.assertEqual(result[0], 401)
        self.assertFalse(auth.sessions)

    def test_account_capacity_only_expires_oldest_matching_session(self):
        self.register()
        self.register('second')
        with patch.object(auth,'MAX_PER_ACCOUNT',2):
            other=self.signin('second')
            first,second,last=[self.signin() for _ in range(3)]
            self.assertEqual(self.request('/check',cookie=first)[0],401)
            for cookie in (other,second,last):
                self.assertEqual(self.request('/check',cookie=cookie)[0],204)
            self.assertEqual(len(auth.sessions),3)

    def test_full_store_preserves_invite_and_expired_sessions_are_collected(self):
        self.register()
        invitation = self.members.invite(members.PRIMARY, 'operator')
        join = dict(invitation=invitation, role='operator', username='new.staff', password=self.secret)
        with patch.object(auth, 'MAX_SESSIONS', 1):
            cookie = self.signin()
            self.assertNotIn(cookie.split('=',1)[1], auth.sessions)
            self.assertEqual(self.request('/join', join)[0], 503)
            self.assertEqual(self.members.preview(invitation), 'operator')
            self.assertEqual(self.request('/check', cookie=cookie)[0], 204)
            future = auth.time.monotonic() + auth.TTL + 1
            with patch.object(auth.time, 'monotonic', return_value=future):
                status, response = self.request('/join', join)
            self.assertEqual(status, 201)
            self.assertEqual(len(auth.sessions), 1)
            self.assertEqual(auth.pending_sessions, 0)
            cookie = response['Set-Cookie'].split(';')[0]
            self.assertEqual(self.request('/check', cookie=cookie)[1]['X-Pdd-Role'], 'operator')
            self.assertEqual(self.request('/logout', {}, cookie)[0], 303)
            self.assertEqual(self.request('/check', cookie=cookie)[0], 401)

    def test_throttle_normalizes_names_and_recycles_account_budget(self):
        with (patch.object(auth, 'MAX_ACCOUNTS', 2), patch.object(auth, 'ACCOUNT_ATTEMPTS', 1),
              patch.object(auth.time, 'monotonic', return_value=100) as clock,
              patch.object(auth, 'authenticate', return_value=None) as verify):
            login = lambda name:self.request('/login', dict(username=name, password=self.secret))
            self.assertEqual(login('reader')[0], 401)
            self.assertEqual(login(' ＲＥＡＤＥＲ ')[0], 429)
            self.assertEqual(login('other')[0], 401)
            self.assertEqual(login('additional')[0], 429)
            self.assertEqual(len(auth.attempts), 2)
            self.assertEqual(verify.call_count, 2)
            clock.return_value += auth.ACCOUNT_WINDOW
            self.assertEqual(login('additional')[0], 401)
            self.assertEqual(len(auth.attempts), 1)

    def test_failed_form_read_and_busy_workers_do_not_run_password_check(self):
        form = dict(username='reader', password=self.secret)
        with patch.object(auth, 'authenticate') as verify:
            for headers, code in [({'Content-Length':'256'},400), ({'Content-Length':'5000'},413),
                                  ({'Transfer-Encoding':'chunked'},400)]:
                self.assertEqual(self.request('/login', form, headers=headers)[0], code)
            with auth.work_slots, auth.work_slots:
                self.assertEqual(self.request('/login', form)[0], 429)
                self.assertEqual(self.request('/check')[0], 401)
            verify.assert_not_called()

    def test_disabled_unavailable_or_rotated_admin(self):
        form = dict(username='reserved', password=self.secret)
        self.assertEqual(self.request('/login', form)[0], 401)
        self.users.write_text('reserved:placeholder', encoding='utf-8')
        with patch.object(auth, 'verify_admin', side_effect=OSError):
            self.assertEqual(self.request('/login', form)[0], 503)
        with patch.object(auth, 'verify_admin', return_value=True):
            cookie = self.signin('reserved')
            self.assertEqual(self.request('/check', cookie=cookie)[0], 204)
            self.users.write_text('reserved:!', encoding='utf-8')
            self.assertEqual(self.request('/check', cookie=cookie)[0], 401)
        self.assertEqual(auth.pending_sessions, 0)

    @unittest.skipUnless(sys.platform.startswith('linux') and shutil.which('openssl'), 'Linux with OpenSSL')
    def test_system_credential_uses_existing_linux_hash_without_python_crypt(self):
        encoded = subprocess.check_output(['openssl','passwd','-6','-stdin'],
                                          input=(self.secret+'\n').encode()).decode().strip()
        self.users.write_text('reserved:'+encoded+'\n', encoding='utf-8')
        before = self.users.read_bytes()
        with patch.dict(sys.modules, {'crypt':None}):
            self.signin('reserved')
            for user, password in [('RESERVED', self.secret), ('reserved', self.secret+'z'),
                                   ('reserved', self.secret+'\0')]:
                self.assertIsNone(auth.authenticate(self.members, user, password))
        self.assertEqual(self.users.read_bytes(), before)

    def test_old_member_database_upgrade_repeated_setup_and_legacy_insert(self):
        path = self.root / 'prior.db'
        old_insert = """INSERT INTO members(id, workspace, role, username, normalized, salt, derived, created)
                        VALUES(?, 'primary', 'viewer', ?, ?, ?, ?, 1)"""
        salt = secrets.token_bytes(16)
        derived = members.derive(self.secret, salt)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TABLE members(id TEXT PRIMARY KEY, workspace TEXT NOT NULL, role TEXT NOT NULL,
                       username TEXT NOT NULL, normalized TEXT NOT NULL UNIQUE, salt BLOB NOT NULL,
                       derived BLOB NOT NULL, created INTEGER NOT NULL, active INTEGER NOT NULL DEFAULT 1)""")
            db.execute(old_insert, ('a'*32,'reader','reader',salt,derived))
        members.Members(path)
        migrated = members.Members(path)
        self.assertEqual(migrated.authenticate('reader', self.secret)['id'], 'a'*32)
        with migrated.db(True) as db:
            db.execute(old_insert, ('b'*32, 'reader2', 'reader2', salt, derived))
            self.assertEqual(db.execute('SELECT SUM(session_epoch) FROM members').fetchone()[0], 0)
        self.assertEqual(migrated.authenticate('reader2', self.secret)['id'], 'b'*32)
