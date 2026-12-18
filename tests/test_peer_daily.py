import datetime as dt
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'work'))
import business_ledger as ledger
import collect_details
import peer_daily as peer
import traffic


def sample(day, **values):
    row = dict(statDate=str(day), uv=20, uv1dPln=18, uv1dOst=40, pv=35, pv1dPln=25, pv1dOst=70,
               cfmUvRto=0.15, cfmUvRto1dPln=0.0975, cfmUvRto1dOst=0.2075, payUvRto=0.80)
    return dict(row, **values)


class Frozen(dt.datetime):
    hour_now = 5

    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 15, cls.hour_now, tzinfo=ledger.TZ).astimezone(tz)


class PeerDaily(unittest.TestCase):
    day = dt.date(2026, 12, 14)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        Frozen.hour_now = 5
        self.start_patch('traffic.dt.datetime', Frozen)

    def start_patch(self, *args, **kwargs):
        p = patch(*args, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def store(self, row, mid=5):
        with closing(ledger.connect(self.folder)) as db:
            peer.init(db)
            day = dt.date.fromisoformat(row['statDate'])
            peer.save(db, mid, [row], day, day)

    def rows(self, day=None, mid=5):
        key = str(day or self.day)
        return {r['metric']: r for r in peer.read(self.folder, mid, key, key)['rows']}

    def test_read_never_creates_db_or_table_and_scopes_store(self):
        self.assertEqual(self.rows(), {})
        self.assertFalse((self.folder / 'collection.db').exists())
        with closing(ledger.connect(self.folder)) as db:
            self.assertEqual(self.rows(), {})
            self.assertFalse(db.execute("select name from sqlite_master where name like 'peer_%'").fetchall())
        self.store(sample(self.day))
        self.assertEqual(self.rows(mid=8), {})
        self.store(sample(self.day, uv=3), mid=8)
        self.assertEqual(self.rows(mid=8)['uv']['own'], 3)
        rows = self.rows()
        self.assertEqual(set(rows), {'uv', 'pv', 'cfmUvRto'})
        self.assertEqual(rows['uv']['own'], 20)
        self.assertIs(type(rows['pv']['mean']), int)
        self.assertEqual(rows['cfmUvRto']['own'], 0.15)
        self.assertEqual(rows['cfmUvRto']['mean'], 0.0975)
        self.assertEqual(rows['cfmUvRto']['excellent'], 0.2075)
        self.assertEqual(rows['pv']['checked'], '2026-12-15T05:00:00+08:00')

    def test_zero_unknown_and_invalid_ratios(self):
        self.store(sample(self.day, uv=0, pv=0, uv1dPln=None, uv1dOst=0,
                          pv1dPln=True, pv1dOst=-1, cfmUvRto=0))
        rows = self.rows()
        self.assertEqual(rows['uv']['own'], 0)
        self.assertEqual(rows['uv']['excellent'], 0)
        self.assertIsNone(rows['uv']['mean'])
        self.assertIsNone(rows['pv']['mean'])
        self.assertIsNone(rows['pv']['excellent'])
        self.assertIsNone(rows['cfmUvRto']['own'])
        self.assertEqual(rows['cfmUvRto']['reason'], 'zero_uv')
        other = self.day - dt.timedelta(days=1)
        self.store(sample(other, cfmUvRto=1.05, cfmUvRto1dPln=float('nan'), cfmUvRto1dOst=12.5))
        ratio = self.rows(other)['cfmUvRto']
        self.assertEqual(ratio['reason'], 'invalid_ratio')
        for field in ('own', 'mean', 'excellent'):
            self.assertIsNone(ratio[field])
        self.store(sample(other, cfmUvRto=0, cfmUvRto1dPln=0, cfmUvRto1dOst=1))
        ratio = self.rows(other)['cfmUvRto']
        self.assertIs(type(ratio['own']), float)
        self.assertEqual(ratio['own'], 0.0)
        self.assertEqual(ratio['excellent'], 1.0)

    def test_partial_does_not_retimestamp_or_mix_old_and_new(self):
        self.store(sample(self.day))
        before = self.rows()
        Frozen.hour_now = 6
        self.store(sample(self.day, uv=15, uv1dPln=None, pv=36, cfmUvRto1dOst=None))
        after = self.rows()
        self.assertEqual(before['uv'], after['uv'])
        self.assertEqual(before['cfmUvRto'], after['cfmUvRto'])
        self.assertEqual(after['pv']['own'], 36)
        self.assertNotEqual(before['pv']['checked'], after['pv']['checked'])
        with closing(ledger.connect(self.folder)) as db:
            for invalid in ([], [sample(self.day)] * 2, [sample(self.day, uv=99)]):
                with self.assertRaises(ValueError):
                    peer.save(db, 5, invalid, self.day, self.day)
        self.assertEqual(self.rows(), after)

    def test_later_invalid_conversion_blocks_comparison_but_preserves_evidence(self):
        self.store(sample(self.day))
        Frozen.hour_now = 6
        self.store(sample(self.day, cfmUvRto=1.5))
        ratio = self.rows()['cfmUvRto']
        self.assertIsNone(ratio['own'])
        self.assertEqual(ratio['reason'], 'invalid_ratio')
        with closing(ledger.connect(self.folder, readonly=True)) as db:
            row = db.execute("select own,checked from peer_daily where metric='cfmUvRto'").fetchone()
            self.assertEqual(tuple(row), (0.15, '2026-12-15T05:00:00+08:00'))
        self.store(sample(self.day, uv=0))
        self.assertEqual(self.rows()['cfmUvRto']['reason'], 'zero_uv')
        self.store(sample(self.day, cfmUvRto=0.2))
        self.assertEqual(self.rows()['cfmUvRto']['own'], 0.2)

    def fake_platform(self):
        self.start_patch('traffic.time.sleep')
        self.identity = self.start_patch('collect_details.resolve_mall_id', return_value=5)
        self.start_patch('collect_details.R.run', side_effect=lambda path, fn, **kw: (True, fn(), None))
        self.requests = []

        def fetch(cdp, path, params):
            self.assertEqual(path, traffic.MALL)
            first = dt.date.fromisoformat(params['beginDate'])
            last = dt.date.fromisoformat(params['endDate'])
            self.requests.append((first, last))
            return [sample(day) for day in reversed(ledger.dates(first, last))]

        return self.start_patch('collect_details._mms_call', side_effect=fetch)

    def ready(self):
        with closing(ledger.connect(self.folder)) as db, db:
            traffic.init(db)
            days=ledger.dates(self.day - dt.timedelta(days=88), self.day)
            ledger.record(db, 5, 'traffic', dict.fromkeys(days, 1))
            db.executemany("insert into traffic values(5,?,'',2,3,null,?)",[(day,ledger.stamp()) for day in days])

    def test_unknown_payment_count_does_not_confirm_zero_visitors(self):
        self.ready()
        d=str(self.day)
        with closing(ledger.connect(self.folder)) as db, db:
            db.execute("update traffic set uv=0,pv=0 where day=?",(d,))
            db.execute("create table if not exists payment_days(mid,day,paid_n,deal_n,checked)")
            db.execute("create table if not exists payment_orders(mid,paid_at)")
            db.execute("create table if not exists parts(mid,day)")
            db.execute("insert into parts(mid,day) values(5,?)",(d,))
            db.execute("insert into payment_days values(5,?,null,1,?)",(d,ledger.stamp()))
            for value in (None,'unknown',-1,1,0):
                with self.subTest(value=value):
                    db.execute("update payment_days set paid_n=?",(value,))
                    self.assertEqual(d in traffic.verified_shop_flow(db,5,d,d),value==0)

    def test_orphan_traffic_marker_reopens_only_the_missing_window(self):
        self.fake_platform()
        self.ready()
        peer.collect(self.folder, None, 5)
        self.requests.clear()
        lost=str(self.day-dt.timedelta(days=49))
        with closing(ledger.connect(self.folder)) as db, db:
            db.execute("delete from traffic where day=?",(lost,))
        traffic.collect(self.folder,None,5,retry=True,only_shop=True)
        self.assertEqual([end for _,end in self.requests],[self.day,self.day-dt.timedelta(days=30)])
        with closing(ledger.connect(self.folder)) as db:
            self.assertEqual(db.execute("select count(*) from traffic where day=? and uv is not null",(lost,)).fetchone()[0],1)

    def test_ready_and_fresh_traffic_share_three_windows(self):
        self.fake_platform()
        self.ready()
        for mid in (5, 6):
            self.requests.clear()
            traffic.collect(self.folder, None, mid, retry=True, only_shop=True)
            self.assertEqual(len(self.requests), 3)
            rows = peer.read(self.folder, mid, '2026-01-01', self.day)['rows']
            self.assertEqual(len(rows), 270)
            self.assertEqual(rows[-1]['day'], str(self.day - dt.timedelta(days=89)))
            self.assertEqual(len(peer.read(self.folder, mid, '2026-01-01', '2026-12-15')['rows']), 267)
            traffic.collect(self.folder, None, mid, retry=True, only_shop=True)
            self.assertEqual(len(self.requests), 4)  # Only the normal latest-day traffic review.
            with closing(ledger.connect(self.folder)) as db:
                count = db.execute("select count(*) from source_days where mid=? and source='traffic'", (mid,))
                self.assertEqual(count.fetchone()[0], 89)

    def test_before_publication_and_standalone_scope(self):
        self.fake_platform()
        Frozen.hour_now = 2
        self.assertEqual(peer.collect(self.folder, None, 5), {'windows': 3, 'days': 90})
        self.assertEqual(self.requests[0][1], self.day - dt.timedelta(days=1))
        self.assertEqual(self.rows(), {})
        self.assertEqual(peer.collect(self.folder, None, 5)['windows'], 0)
        Frozen.hour_now = 3
        self.assertEqual(peer.collect(self.folder, None, 5)['windows'], 1)
        self.assertTrue(self.rows())
        self.assertEqual(self.identity.call_count, 8)
        with closing(ledger.connect(self.folder)) as db:
            self.assertEqual(db.execute("select count(*) from source_days").fetchone()[0], 0)
            self.assertFalse(db.execute("select name from sqlite_master where name='traffic'").fetchall())

    def test_verification_failed_no_write(self):
        self.fake_platform()
        self.identity.side_effect = [5, ValueError('mall_id_mismatch')]
        with self.assertRaisesRegex(ValueError, 'mall_id_mismatch'):
            peer.collect(self.folder, None, 5)
        self.assertEqual(self.rows(), {})

    def test_peer_storage_failure_does_not_block_primary(self):
        self.fake_platform()
        with patch.object(peer, 'save', side_effect=sqlite3.OperationalError('unavailable')):
            traffic.collect(self.folder, None, 5, retry=True, only_shop=True)
        self.assertEqual(self.rows(), {})
        with closing(ledger.connect(self.folder)) as db:
            self.assertEqual(db.execute("select count(*) from source_days where status='complete'").fetchone()[0], 89)
        self.assertEqual(peer.collect(self.folder, None, 5)['days'], 90)

    def test_historical_peer_request_failure_keeps_verified_traffic(self):
        fetch = self.fake_platform()
        self.ready()
        normal = fetch.side_effect

        def fail_older(cdp, path, params):
            if params['endDate'] != str(self.day):
                raise RuntimeError('unavailable')
            return normal(cdp, path, params)

        fetch.side_effect = fail_older
        traffic.collect(self.folder, None, 5, retry=True, only_shop=True)
        self.assertEqual(fetch.call_count, 2)
        self.assertTrue(self.rows())
        with closing(ledger.connect(self.folder)) as db:
            self.assertEqual(db.execute("select count(*) from source_days where status='complete'").fetchone()[0], 89)
