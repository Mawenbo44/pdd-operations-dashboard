"""Workspace membership for the dashboard. No shop data is stored here."""
from contextlib import closing, contextmanager
import hashlib
import hmac
import re
import secrets
import sqlite3
import time
import unicodedata
import uuid

PRIMARY = {'id': 'admin', 'workspace': 'primary', 'role': 'owner', 'username': '主管理员'}
ROLES = ('owner', 'operator', 'viewer')
LIFETIME = 24 * 3600

def canonical(name):
    return unicodedata.normalize('NFKC',name).strip().casefold()

def digest(token):
    return hashlib.sha256(token.encode()).digest()

def derive(password, salt):
    return hashlib.scrypt(password.encode(),salt=salt,n=2**15,r=8,p=2,maxmem=64*1024**2)

class Members:
    def __init__(self, path):
        self.path=path
        with self.db() as c:
            c.executescript("""
                CREATE TABLE IF NOT EXISTS members(
                    id TEXT PRIMARY KEY,workspace TEXT NOT NULL,role TEXT NOT NULL,
                    username TEXT NOT NULL,normalized TEXT NOT NULL UNIQUE,
                    salt BLOB NOT NULL,derived BLOB NOT NULL,
                    created INTEGER NOT NULL,active INTEGER NOT NULL DEFAULT 1);
                CREATE UNIQUE INDEX IF NOT EXISTS workspace_owner ON members(workspace) WHERE role='owner';
                CREATE TABLE IF NOT EXISTS invitations(
                    id TEXT PRIMARY KEY,issuer TEXT NOT NULL,workspace TEXT NOT NULL,
                    role TEXT NOT NULL,fingerprint BLOB UNIQUE,expires INTEGER NOT NULL,
                    state TEXT NOT NULL DEFAULT 'open');
            """)

        # The Web service owns schema upgrades. Existing inserts use explicit
        # columns, so an older login service can still operate after rollback.
        with self.db(True) as c:
            if 'session_epoch' not in {r['name'] for r in c.execute('PRAGMA table_info(members)')}:
                c.execute('ALTER TABLE members ADD COLUMN session_epoch INTEGER NOT NULL DEFAULT 0')
            # A disable/enable sequence must revoke old sessions even if no
            # request reached the gateway in between. Include the owner's team.
            c.execute("""CREATE TRIGGER IF NOT EXISTS revoke_member_sessions
                AFTER UPDATE OF active, workspace, role, username, normalized, salt, derived ON members
                BEGIN
                    UPDATE members SET session_epoch=session_epoch+1
                    WHERE id=NEW.id OR (OLD.role='owner' AND workspace=OLD.workspace);
                END""")

    @contextmanager
    def db(self, write=False):
        with closing(sqlite3.connect(self.path,timeout=8)) as c, c:
            c.row_factory=sqlite3.Row
            if write:c.execute('BEGIN IMMEDIATE')
            yield c

    @staticmethod
    def require_owner(actor):
        if not actor or actor['role']!='owner':
            raise PermissionError('仅管理员可以管理成员')

    @staticmethod
    def _identity(c, uid):
        # Only the system credential can issue a primary administrator session.
        if not isinstance(uid,str) or not re.fullmatch('[a-f0-9]{32}',uid):return None
        row=c.execute("""SELECT m.* FROM members m WHERE id=? AND active=1
            AND (workspace='primary' OR EXISTS(SELECT 1 FROM members a WHERE
            a.workspace=m.workspace AND a.role='owner' AND a.active=1))""",(uid,)).fetchone()
        if not row or row['role'] not in ROLES:return None
        if row['workspace']=='primary':
            if row['role']=='owner':return None
        elif not re.fullmatch('[a-f0-9]{32}',row['workspace']):return None
        actor={key:row[key] for key in ('id','workspace','role','username')}
        # A read-only API may still see a pre-upgrade member database.
        epoch=row['session_epoch'] if 'session_epoch' in row.keys() else 0
        version=hashlib.sha256(row['salt']+row['derived']+str(epoch).encode()).digest()
        return actor,version

    def identity(self,uid):
        with self.db() as c:
            return self._identity(c,uid)

    def actor(self, uid):
        if uid=='admin':return PRIMARY.copy()
        identity=self.identity(uid)
        return identity[0] if identity else None

    def verify(self,name,password,*,derive_password=None):
        # Read the authenticated revision from a single snapshot and release
        # the read transaction before performing the expensive derivation.
        with self.db() as c:
            c.execute('BEGIN')
            row=c.execute('SELECT id,salt,derived FROM members WHERE normalized=?',(canonical(name),)).fetchone()
            before=self._identity(c,row['id']) if row else None
        trial=(derive_password or derive)(password,row['salt'] if row else bytes(16))
        if before and hmac.compare_digest(trial,row['derived']) and before==self.identity(row['id']):
            return before
        return None

    def authenticate(self,name,password):
        identity=self.verify(name,password)
        return identity[0] if identity else None

    def invite(self,actor,role):
        self.require_owner(actor)
        if role not in ROLES or (role=='owner' and actor['id']!='admin'):
            raise PermissionError('无权创建该邀请')
        workspace=uuid.uuid4().hex if role=='owner' else actor['workspace']
        token=secrets.token_urlsafe(32)
        now=int(time.time())
        with self.db(True) as c:
            n=c.execute("SELECT count(*) FROM invitations WHERE issuer=? AND state='open' AND expires>?",
                        (actor['id'],now)).fetchone()[0]
            if n>=20:raise ValueError('待使用的邀请较多，请先撤销不用的链接')
            c.execute("""INSERT INTO invitations(id,issuer,workspace,role,fingerprint,expires)
                VALUES(?,?,?,?,?,?)""",(uuid.uuid4().hex,actor['id'],workspace,role,digest(token),now+LIFETIME))
        return token

    @staticmethod
    def _invitation(c,token):
        row=c.execute("""SELECT id,workspace,role,issuer FROM invitations i
            WHERE fingerprint=? AND state='open' AND expires>? AND (
              (issuer='admin' AND ((role='owner' AND workspace!='primary')
                OR (role IN ('viewer','operator') AND workspace='primary')))
              OR (role IN ('viewer','operator') AND EXISTS (
                SELECT 1 FROM members m WHERE m.id=i.issuer AND m.active=1
                AND m.role='owner' AND m.workspace=i.workspace)))""",
            (digest(token),int(time.time()))).fetchone()
        if not row:raise ValueError('邀请无效、已使用或已过期，请联系管理员重新邀请')
        return row

    def preview(self,token):
        with self.db() as c:
            return self._invitation(c,token)['role']

    def enroll(self,token,username,password,reserved,*,expected_role,with_identity=False):
        username=unicodedata.normalize('NFKC',username).strip()
        name=canonical(username)
        if not re.fullmatch(r'[\w.@+-]{3,48}',username):
            raise ValueError('账号请用 3 至 48 位中文、字母、数字或 . @ + - _')
        if not 12<=len(password)<=128 or not password.strip():
            raise ValueError('请设置 12 至 128 位密码')
        salt=secrets.token_bytes(16)
        derived=derive(password,salt)
        uid=uuid.uuid4().hex
        with self.db(True) as c:
            row=self._invitation(c,token)
            if expected_role!=row['role']:
                raise ValueError('邀请类型未确认或已变更，请重新打开原链接核对')
            if name==canonical(reserved) or c.execute('SELECT 1 FROM members WHERE normalized=?',(name,)).fetchone():
                raise ValueError('该账号不可用，请换一个账号')
            c.execute("""INSERT INTO members(id,workspace,role,username,normalized,salt,derived,created)
                    VALUES(?,?,?,?,?,?,?,?)""",(uid,row['workspace'],row['role'],username,name,salt,derived,int(time.time())))
            c.execute("UPDATE invitations SET state='used',fingerprint=NULL WHERE id=?",(row['id'],))
            identity=self._identity(c,uid)
        return identity if with_identity else identity[0]

    def roster(self,actor):
        self.require_owner(actor)
        with self.db() as c:
            rows=c.execute("""SELECT id,username,role,created,active FROM members
                WHERE (workspace=? AND id!=?) OR (?='admin' AND role='owner') ORDER BY created DESC""",
                (actor['workspace'],actor['id'],actor['id']))
            pending=c.execute("""SELECT id,role,expires FROM invitations WHERE issuer=? AND state='open'
                    AND expires>? ORDER BY expires DESC""",(actor['id'],int(time.time())))
            return dict(admin=actor['id']=='admin',members=[dict(r) for r in rows],pending=[dict(r) for r in pending])

    def revoke(self,actor,ident):
        self.require_owner(actor)
        with self.db(True) as c:
            changed=c.execute("""UPDATE invitations SET state='revoked',fingerprint=NULL
                    WHERE id=? AND issuer=? AND state='open'""",(ident,actor['id'])).rowcount
            if not changed:raise ValueError('该邀请已失效')

    def disable(self,actor,ident):
        self.require_owner(actor)
        with self.db(True) as c:
            changed=c.execute("""UPDATE members SET active=0 WHERE id=? AND id!=? AND active=1 AND
                    ((workspace=? AND role!='owner') OR (?='admin' AND role='owner'))""",
                    (ident,actor['id'],actor['workspace'],actor['id'])).rowcount
            if not changed:raise ValueError('无法停用该成员')
            c.execute("UPDATE invitations SET state='revoked',fingerprint=NULL WHERE issuer=? AND state='open'",(ident,))
