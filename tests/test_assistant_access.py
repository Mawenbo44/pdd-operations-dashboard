"""Synthetic workspace consent, quota race, retry and revocation checks. No network."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import assistant_access as access


class WorkspaceAccess(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base=Path(temp.name)
        self.caps=dict(standard=True,standardProvider='deepseek',deep=True,deepProvider='deepseek',
                       deepEffort='high',deepFallback=None)
        self.grant=dict(action='access',providers=['deepseek'],monthlyLimit=3,revision=0)

    def read(self,role='owner',space='primary'):
        return access.access(self.base,space,role,self.caps)

    def change(self,**kw):
        access.update(self.base,'primary','owner',dict(self.grant,**kw))

    def test_monthly_quota_is_shared_atomic_and_does_not_reset_on_reenable(self):
        with patch.object(access,'_now',return_value='2026-02-28T23:59:55+08:00'):
            self.assertIsNone(self.read()[1])
            self.assertEqual(list(self.base.iterdir()),[])
            self.change()
            reserve=self.read('operator')[1]
            self.assertFalse(reserve('openai','unapproved'))
            self.assertIsNone(self.read('viewer')[1])
            self.assertIsNone(self.read(space='a'*32)[1])
            with ThreadPoolExecutor(max_workers=8) as workers:
                self.assertEqual(sum(workers.map(lambda _:reserve('deepseek','deepseek-flash'),range(12))),3)
            self.change(revision=1,providers=[],monthlyLimit=0)
            self.change(revision=2)
            self.assertIsNone(self.read()[1])
        with patch.object(access,'_now',return_value='2026-03-01T00:00:00+08:00'):
            self.assertFalse(reserve('deepseek','deepseek-flash'))
            controls,fresh=self.read()
            self.assertTrue(controls['standard'])
            self.assertTrue(controls['deep'])
            self.assertIsNone(controls['deepFallback'])
            self.assertTrue(fresh('deepseek','deepseek-flash'))
            self.assertEqual(self.read()[0]['access']['used'],1)
            self.change(revision=3,providers=[],monthlyLimit=0)
            self.assertFalse(fresh('deepseek','deepseek-flash'))
        with closing(sqlite3.connect(self.base/'assistant-access.db')) as db:
            self.assertEqual(db.execute('select count(*) from attempts').fetchone()[0],4)
            self.assertEqual({r[1] for r in db.execute('pragma table_info(attempts)')},
                             {'role','workspace','month','stamp','revision','provider','model'})

    def test_single_switch_preserves_legacy_limits_without_transferring_consent(self):
        self.change()
        reserve=self.read()[1]
        self.assertFalse(reserve('deepseek','unexpected-model'))
        self.assertTrue(reserve('deepseek','deepseek-flash'))
        with closing(sqlite3.connect(self.base/'assistant-access.db')) as db:
            with db:db.execute('update grants set openai=1')
            controls,reserve=self.read()
            self.assertEqual(controls['access']['providers'],['deepseek'])
            self.assertTrue(controls['access']['enabled'])
            self.assertFalse(reserve('openai','retired'))
            with db:db.execute('update grants set deepseek=0')
            controls,disabled=self.read()
            self.assertIsNone(disabled)
            self.assertFalse(controls['standard'] or controls['deep'] or controls['access']['enabled'])
            self.assertFalse(reserve('deepseek','deepseek-flash'))
            self.assertEqual(controls['access']['monthlyLimit'],0)
            self.assertEqual(controls['access']['used'],1)
            for enabled,limit in [(1,1),(True,0),(False,2)]:
                with self.assertRaises(ValueError):
                    access.update(self.base,'primary','owner',dict(action='access',enabled=enabled,monthlyLimit=limit,revision=1))
            access.update(self.base,'primary','owner',dict(action='access',enabled=True,monthlyLimit=2,revision=1))
            self.assertTrue(self.read()[1]('deepseek','deepseek-flash'))
            self.assertIsNone(self.read()[1])
            self.assertEqual(db.execute('select deepseek,openai from grants order by revision').fetchall(),[(0,1),(1,0)])

    def test_bad_or_stale_grants_and_unavailable_storage_block_requests(self):
        for bad in (dict(providers=['unknown']),dict(providers=['openai']),dict(enabled=True),
                    dict(providers=['deepseek','openai']),dict(providers=['openai','openai']),dict(providers=[]),
                    dict(monthlyLimit=0),dict(monthlyLimit=True),dict(monthlyLimit=-3),dict(workspace='primary')):
            with self.assertRaises(ValueError):self.change(**bad)
        with self.assertRaises(PermissionError):access.update(self.base,'primary','operator',self.grant)
        self.change()
        with self.assertRaises(access.Stale):self.change()
        check=self.read()[1]
        path=self.base/'assistant-access.db'
        path.rename(self.base/'original.db')
        path.symlink_to(self.base/'original.db')
        self.assertIsNone(self.read()[1])
        self.assertFalse(check('deepseek','deepseek-flash'))
