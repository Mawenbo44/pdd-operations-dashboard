"""Manual fees must be reversible without losing either side of an edit."""
from contextlib import closing
from pathlib import Path
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import os
import threading
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import profit_store as fees
import detail_store
import account_manager as accounts
import native_web
import serve_dashboard


class FeeHistory(unittest.TestCase):
    day='2026-01-04'

    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)/('a'*32)
        self.root.mkdir()
        self.enterContext(patch.object(fees,'DB',self.root/'pdd.db'))
        self.db=db=detail_store.connect(fees.DB)
        self.addCleanup(db.close)
        fees.connect().close()
        with db:
            db.execute('DROP TABLE IF EXISTS p_fee_log')
            db.execute('CREATE TABLE IF NOT EXISTS sync_snapshot(mall_id INTEGER,collected_at TEXT)')
            db.execute('INSERT INTO sync_snapshot VALUES(1,?)',(self.day,))

    def change(self,amount='1.23',revision=0,kind='fee',mid=1,memo='复核账单'):
        fees.save(dict(day=self.day,amount=amount,revision=revision,kind=kind,memo=memo,actor='untrusted'),
                  expected_mid=mid,actor='owner/primary')

    def balance(self):
        return self.db.execute('SELECT cents FROM p_fee WHERE mid=1 AND day=?',(self.day,)).fetchone()

    def test_existing_database_preserves_first_override_and_undo_history(self):
        with self.db:
            self.db.execute('INSERT INTO p_fee VALUES(1,?,50)',(self.day,))
        fees.data(self.root,1)
        self.assertFalse(fees.has_table(self.db,'p_fee_log'))
        self.change()
        self.change(revision=1) # unchanged
        self.change('-0.25',1)
        self.assertEqual(self.balance()[0],-25)
        self.assertEqual(fees.data()['feeRevisions'][self.day],dict(revision=2,canUndo=True))
        self.change(kind='feeUndo',revision=2)
        self.assertEqual(self.balance()[0],123)
        self.assertEqual(fees.data()['feeRevisions'][self.day],dict(revision=3,canUndo=False))
        with self.assertRaises(ValueError):
            self.change(kind='feeUndo',revision=3)
        rows=list(map(tuple,self.db.execute('SELECT old_cents,new_cents,undo_of,actor,memo FROM p_fee_log ORDER BY revision')))
        self.assertEqual(rows,[(a,b,c,'owner/primary','复核账单') for a,b,c in [(50,123,None),(123,-25,None),(-25,123,2)]])
        with closing(sqlite3.connect(':memory:')) as copy:
            self.db.backup(copy)
            self.assertEqual(copy.execute('SELECT cents FROM p_fee').fetchall(),[(123,)])
            self.assertEqual(copy.execute('SELECT count(*) FROM p_fee_log').fetchone()[0],3)

    def test_no_override_restored_and_stale_aba_rejected(self):
        self.change('0')
        self.assertEqual(self.balance()[0],0)
        self.change(kind='feeUndo',revision=1)
        self.assertIsNone(self.balance())
        for case in [dict(),dict(revision=True),dict(revision=2,mid=2),dict(revision=2,memo='  '),
                     dict(revision=2,amount='0.005'),dict(revision=2,memo='x'*201)]:
            with self.subTest(case=case),self.assertRaises(ValueError):
                self.change(**case)
        self.assertIsNone(self.balance())
        self.change('2',revision=2)
        with self.db:
            self.db.execute("UPDATE p_fee SET cents=900") # old writer
        with self.assertRaises(ValueError):
            self.change(kind='feeUndo',revision=3)
        self.assertEqual(self.balance()[0],900)

    def test_audit_failure_rolls_back_amount(self):
        self.change()
        with self.db:
            self.db.execute("""CREATE TRIGGER simulate_failure BEFORE INSERT ON p_fee_log
                               BEGIN SELECT RAISE(ABORT,'failed'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.change('2',1)
        self.assertEqual(self.balance()[0],123)
        self.assertEqual(self.db.execute('SELECT count(*) FROM p_fee_log').fetchone()[0],1)

    def test_fee_through_workspace_gateway(self):
        def serve(base):
            class Handler(base):
                def log_message(self,*args):pass
            http=ThreadingHTTPServer(('127.0.0.1',0),Handler)
            self.addCleanup(http.server_close)
            self.addCleanup(http.shutdown)
            threading.Thread(target=http.serve_forever,args=(0.05,),daemon=True).start()
            return http.server_port
        key='a'*32
        self.enterContext(patch.dict(os.environ,PDD_ACCOUNT_ID=key,PDD_ACCOUNT_DIR=str(self.root)))
        self.enterContext(patch.object(accounts,'BASE',self.root.parent))
        self.enterContext(patch.object(serve_dashboard,'PRIMARY',False))
        worker=serve(serve_dashboard.Handler)
        self.enterContext(patch.object(serve_dashboard,'HOST',f'127.0.0.1:{worker}'))
        self.enterContext(patch('gateway_identity.credential',return_value='a'*64))
        gateway=serve(native_web.Gateway)
        accounts.init()
        with closing(accounts.db()) as db, db:
            db.execute("INSERT INTO accounts VALUES(?,'合成店铺',?,19001,'ready','','1','primary')",(key,worker))
        def request(body=None,role='owner',workspace='primary'):
            headers={'Origin':native_web.ORIGIN,'X-Dashboard':'sync','X-Pdd-Gateway':'public','X-Pdd-Proxy-Token':'a'*64,
                     'X-Pdd-Workspace':workspace,'X-Pdd-Role':role,'X-Pdd-Fee-Owner':'forged'}
            endpoint='data' if body is None else 'save'
            with closing(HTTPConnection('127.0.0.1',gateway,timeout=4)) as conn:
                conn.request('GET' if body is None else 'POST',f'/shop/{key}/profit/{endpoint}',
                             None if body is None else json.dumps(body),headers)
                res=conn.getresponse()
                return res.status,res.read()
        body=dict(kind='fee',day=self.day,memo='人工核对',amount='1.22',actor='forged')
        self.assertEqual(request(body)[0],400)
        body.update(revision=0)
        self.assertEqual(request(body,role='operator')[0],403)
        self.assertEqual(request(body,workspace='b'*32)[0],404)
        self.assertEqual(request(body)[0],200)
        self.assertEqual(self.db.execute('SELECT actor FROM p_fee_log').fetchone()[0],'owner/primary')
        self.assertEqual(request(body)[0],400)
        status,raw=request()
        self.assertEqual(status,200)
        self.assertEqual(json.loads(raw)['feeRevisions'][self.day],dict(revision=1,canUndo=True))
        self.assertNotIn('人工核对',raw.decode())
        self.assertEqual(request(dict(body,kind='feeUndo',revision=1))[0],200)
        self.assertIsNone(self.balance())
        accounts.update(key,'ready','','2')
        self.assertEqual(request()[0],409)
        self.assertEqual(request(dict(body,revision=2))[0],400)
        self.assertIsNone(self.balance())
