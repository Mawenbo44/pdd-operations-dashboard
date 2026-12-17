"""Images and store IDs are synthetic. Neither credentials nor real HTTP are used."""
from contextlib import closing, contextmanager
import hashlib
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'work'))
import account_manager as accounts
import launch_media as media
import launch_ops
import ops_center as center
import ops_publish as publish
from test_ops_publish import jpeg


URL = 'https://img.pddpic.com/fixture/large.jpg'
OTHER = 'https://img.pddpic.com/fixture/small.jpg'
STAMP = '2026-05-01T09:00:00+08:00'
NEXT = '2026-05-02T09:00:00+08:00'


def item(gid, url=URL, sold=1):
    return dict(gid=str(gid), title='合成商品 ' + str(gid), active=True, sold=sold, url=url)


class Library(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.folder = Path(root.name)
        self.file = self.folder / 'collection.db'
        http = patch.object(media.http.client, 'HTTPSConnection')
        self.http = http.start()
        self.addCleanup(http.stop)
        self.conn = self.http.return_value
        self.response = self.conn.getresponse.return_value
        self.response.status = 200
        self.response.read.return_value = jpeg()
        self.response.getheader.return_value = 'image/jpeg; charset=binary'
        stamp = patch.object(media.ledger, 'stamp', return_value=STAMP)
        self.stamp = stamp.start()
        self.addCleanup(stamp.stop)

    def test_empty_or_preexisting_store_is_read_only(self):
        self.assertEqual(media.library(self.folder, 1), [])
        self.assertIsNone(media.library(self.folder, 1, '0' * 64))
        self.assertEqual(list(self.folder.iterdir()), [])
        with closing(sqlite3.connect(self.file)) as db:
            db.execute('create table old_image_cache(blob)')
        before = self.file.read_bytes()
        self.assertEqual(media.library(self.folder, 1), [])
        self.assertIsNone(media.library(self.folder, 1, '0' * 64))
        self.assertEqual(before, self.file.read_bytes())
        self.http.assert_not_called()

    def test_catalog_only_accepts_exact_public_photo_host_and_path(self):
        invalid = (URL + '?token=fake', URL + '#fragment', URL.replace('https:', 'http:'),
                   URL.replace('img.', 'login@img.'), URL.replace('.com/', '.com:443/'),
                   URL.replace('.com/', '.com.example/'), URL.replace('fixture', '../private'),
                   URL.replace('fixture', '%2e%2e'), URL.replace('.jpg', '.svg'), 'file:///test.jpg',
                   URL.replace('large', 'a' * 500), None, False)
        for url in invalid:
            self.assertIsNone(media.photo({'hd_thumb_url': url}))
            self.assertIsNone(media._download(url))
        self.assertEqual(media.photo(dict(hd_thumb_url=OTHER, thumb_url=URL)), OTHER)
        self.assertEqual(media.photo(dict(hd_thumb_url='x', thumb_url=URL)), URL)
        self.assertEqual(media.refresh(self.folder, 1, [item('0'), item('bad'), item(9, invalid[0])]), 0)
        self.http.assert_not_called()

    def test_download_never_follows_redirect_and_checks_type_size_and_bytes(self):
        for status, mime, data in [(301, 'image/jpeg', jpeg()), (403, 'image/jpeg', jpeg()),
                                    (200, 'image/png', jpeg()), (200, 'image/jpeg', b'<html>' * 10),
                                    (200, 'image/jpeg', jpeg()[:-2]),
                                    (200, 'image/jpeg', jpeg() + bytes(media.MAX_BYTES) + b'\xff\xd9')]:
            self.response.status = status
            self.response.getheader.return_value = mime
            self.response.read.return_value = data
            self.assertIsNone(media._download(URL))
        self.assertEqual(self.http.call_count, 6)
        self.assertTrue(all(c.args[0] == 'img.pddpic.com' for c in self.http.call_args_list))
        self.assertEqual(self.conn.close.call_count, 6)
        self.assertEqual(self.response.read.call_count, 4)
        self.response.read.assert_called_with(media.MAX_BYTES + 1)
        self.conn.request.assert_called_with('GET', '/fixture/large.jpg',
                                             headers={'Accept': 'image/jpeg,image/png,image/webp'})

    def test_valid_images_no_repeat_http_or_cross_store_digest_access(self):
        data = jpeg()
        key = hashlib.sha256(data).hexdigest()
        self.assertEqual(media.refresh(self.folder, 1, [item(1), item(2, sold=9)]), 1)
        self.assertEqual(media.refresh(self.folder, 1, [item(3, OTHER)]), 0)
        saved = media.library(self.folder, 1)
        self.assertEqual(saved, [dict(goodsId='2', title='合成商品 2', checked=STAMP, key=key, url=URL)])
        self.assertEqual(media.library(self.folder, 1, key), data)
        self.assertIsNone(media.library(self.folder, 2, key))
        self.assertEqual(media.library(self.folder, 2), [])
        self.stamp.return_value = NEXT
        self.assertEqual(media.refresh(self.folder, 1, [item(2)]), 1)
        self.assertEqual(media.library(self.folder, 1)[0]['checked'], NEXT)
        self.assertEqual(self.http.call_count, 1)
        # Same image in another shop does not reuse the prior shop's cache.
        self.assertEqual(media.refresh(self.folder, 2, [item(4)]), 1)
        self.assertEqual(self.http.call_count, 2)
        with closing(sqlite3.connect(self.file)) as db, db:
            db.execute("update launch_media set photo=? where mid=1", (data.replace(b'JFIF', b'FAKE'),))
        self.assertIsNone(media.library(self.folder, 1, key))
        self.assertEqual(media.library(self.folder, 2, key), data)
        self.assertEqual(self.http.call_count, 2)

    def test_refresh_failure_preserves_previous_dated_store_sample(self):
        self.assertEqual(media.refresh(self.folder, 1, [item(1)]), 1)
        previous = media.library(self.folder, 1)
        self.stamp.return_value = NEXT
        self.conn.request.side_effect = TimeoutError()
        self.assertEqual(media.refresh(self.folder, 1, [item(1, OTHER)]), 0)
        self.assertEqual(media.refresh(self.folder, 1, []), 0)
        self.assertEqual(media.library(self.folder, 1), previous)
        self.assertEqual(media.library(self.folder, 1, previous[0]['key']), jpeg())
        self.assertEqual(self.http.call_count, 2)

    def test_corrupt_cache_is_never_rehashed_as_a_fresh_download(self):
        self.assertEqual(media.refresh(self.folder,1,[item(1)]),1)
        key=media.library(self.folder,1)[0]['key']
        damaged=jpeg().replace(b'JFIF',b'FAKE')
        with closing(sqlite3.connect(self.file)) as db, db:
            db.execute('update launch_media set photo=? where mid=1',(damaged,))
        self.stamp.return_value=NEXT
        self.response.status=503
        self.assertEqual(media.refresh(self.folder,1,[item(1)]),0)
        self.assertIsNone(media.library(self.folder,1,key))
        self.assertEqual(media.library(self.folder,1)[0]['checked'],STAMP)
        self.response.status=200
        self.assertEqual(media.refresh(self.folder,1,[item(1)]),1)
        self.assertEqual(media.library(self.folder,1,key),jpeg())
        self.assertEqual(self.http.call_count,3)

    def test_catalog_caps_network_and_visible_entries(self):
        records = [item(i, URL.replace('large', str(i)), i) for i in range(1, 14)]
        self.assertEqual(media.refresh(self.folder, 1, records), 8)
        self.assertEqual([v['goodsId'] for v in media.library(self.folder, 1)],
                         [str(i) for i in range(13, 5, -1)])
        self.assertEqual(self.http.call_count, 8)


class Upload(unittest.TestCase):
    shop, peer, other = 'a' * 32, 'b' * 32, 'c' * 32
    run_id = 'd' * 32

    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.base = Path(root.name)
        self.registry = self.base / 'registry.db'
        with closing(sqlite3.connect(self.registry)) as db, db:
            db.execute('create table accounts(id,workspace,mall,label,status)')
            for k, ws, mall in [(self.shop, 'primary', '11'), (self.peer, 'primary', '22'), (self.other, 'other', '33')]:
                db.execute("insert into accounts values(?,?,?,'同名店','ready')", (k, ws, mall))
                (self.base / k).mkdir()
                self.prepare(k, int(mall))
        self.original_upload = publish.upload_image
        for key, value in [('status', dict(uploadEnabled=True)), ('upload_image', URL)]:
            call = patch.object(publish, key, return_value=value)
            setattr(self, key, call.start())
            self.addCleanup(call.stop)
        http = patch.object(media.http.client, 'HTTPSConnection', side_effect=AssertionError('unexpected HTTP'))
        http.start()
        self.addCleanup(http.stop)

    def prepare(self, key, mid, *, demo=False, state='selected', ref=None):
        with closing(sqlite3.connect(self.base / key / center.FILE)) as db, db:
            launch_ops._save(db, mid, dict(id=ref or self.run_id, state=state, demo=demo))

    def send(self, *, k=None, mall='11', ref=None, data=None):
        return media.upload(self.base, 'primary', k or self.shop, mall, ref or self.run_id,
                            jpeg() if data is None else data)

    def test_wrong_workspace_shop_mall_run_or_content_never_uploads(self):
        for fields in (dict(k=self.other, mall='33'), dict(k=self.peer), dict(mall='22'),
                       dict(k='../folder'), dict(ref='1' * 32), dict(ref='bad'), dict(data=b'not jpeg')):
            with self.assertRaises((LookupError, ValueError)):
                self.send(**fields)
        self.prepare(self.shop, 22, ref='2' * 32)
        with self.assertRaises(ValueError):
            self.send(ref='2' * 32)
        self.upload_image.assert_not_called()

    def test_rebinding_while_acquiring_lock_is_denied(self):
        @contextmanager
        def change_store(_):
            with closing(sqlite3.connect(self.registry)) as db, db:
                db.execute("update accounts set mall='44' where id=?", (self.shop,))
            yield
        with patch.object(accounts, 'account_operation', change_store):
            with self.assertRaises(ValueError):
                self.send()
        self.upload_image.assert_not_called()

    def test_demo_unselected_and_drafted_excluded_even_after_prior_success(self):
        self.assertEqual(self.send(), URL)
        for demo, state in [(True, 'selected'), (False, 'planned'), (False, 'drafted')]:
            self.prepare(self.shop, 11, demo=demo, state=state)
            with self.assertRaises(ValueError):
                self.send()
        self.upload_image.assert_called_once_with(11, jpeg())

    def test_cache_and_authorization_are_scoped_to_store_and_rechecked(self):
        self.assertEqual(self.send(), URL)
        self.assertEqual(self.send(), URL)
        self.upload_image.assert_called_once_with(11, jpeg())
        self.status.return_value = dict(uploadEnabled=False)
        with self.assertRaises(ValueError):
            self.send()
        with self.assertRaises(ValueError):
            self.send(k=self.peer, mall='22')
        self.status.return_value = dict(uploadEnabled=True)
        self.upload_image.return_value = OTHER
        self.assertEqual(self.send(k=self.peer, mall='22'), OTHER)
        self.assertEqual(self.upload_image.call_count, 2)
        self.upload_image.assert_called_with(22, jpeg())

    def test_ambiguous_upload_is_reserved_once_even_on_later_run(self):
        self.upload_image.side_effect = ValueError('上传回执待核')
        with self.assertRaisesRegex(ValueError, '上传回执待核'):
            self.send()
        self.upload_image.side_effect = None
        with self.assertRaises(ValueError):
            self.send()
        self.prepare(self.shop, 11, ref='3' * 32)
        with self.assertRaises(ValueError):
            self.send(ref='3' * 32)
        self.upload_image.assert_called_once_with(11, jpeg())
        with closing(sqlite3.connect(self.base / self.shop / center.FILE)) as db:
            self.assertEqual(db.execute('select mid,ref,url from launch_upload').fetchall(), [(11, self.run_id, '')])

    def test_identity_failure_releases_only_the_not_sent_image(self):
        self.upload_image.side_effect = self.original_upload
        with patch.object(publish, '_read', return_value=({'allowImageUpload': True}, '')), \
                patch.object(publish, '_identity', side_effect=TimeoutError()) as identity, \
                patch.object(publish, '_call', return_value={'file_id': 1, 'url': URL}) as upload:
            with self.assertRaisesRegex(publish.ImageNotSent, '未上传图片'):
                self.send()
            upload.assert_not_called()
            identity.side_effect = None
            self.assertEqual(self.send(), URL)
            self.assertEqual(self.send(), URL)
            self.assertEqual(identity.call_count, 2)
            self.assertEqual(upload.call_count, 1)

    def test_actual_upload_timeout_never_releases_slot(self):
        self.upload_image.side_effect = self.original_upload
        with patch.object(publish, '_read', return_value=({'allowImageUpload': True}, '')), \
                patch.object(publish, '_identity'),patch.object(publish, '_call', side_effect=TimeoutError()) as upload:
            with self.assertRaisesRegex(ValueError,'上传回执待核'):
                self.send()
            with self.assertRaises(ValueError):
                self.send()
            self.assertEqual(upload.call_count,1)

    def test_untrusted_upload_url_cannot_be_returned_or_retried(self):
        self.upload_image.return_value = URL + '?token=fake'
        with self.assertRaises(ValueError):
            self.send()
        with self.assertRaises(ValueError):
            self.send()
        self.upload_image.assert_called_once_with(11, jpeg())


if __name__ == '__main__':
    unittest.main()
