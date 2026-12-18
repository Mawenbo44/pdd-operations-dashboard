import json
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'work'))
from native_web import Gateway


class MobileDeskTests(unittest.TestCase):
    def get(self, url, viewer=True):
        gateway = Mock(command='GET', path=url, headers={'X-Pdd-Gateway': 'public', 'X-Pdd-Proxy-Token': 'a'*64})
        if viewer:
            gateway.headers.update({'X-Pdd-Workspace': 'a' * 32, 'X-Pdd-Role': 'viewer'})
        with patch('gateway_identity.credential',return_value='a'*64):Gateway.dispatch(gateway)
        return gateway

    def test_home_screen(self):
        status, html, _ = self.get('/desk?page=decisions').send.call_args.args
        self.assertEqual(status, 200)
        self.assertIn(b'rel="apple-touch-icon"', html)
        self.assertIn(b'/desk/desk.webmanifest', html)
        status, data, mime = self.get('/desk/desk.webmanifest').send.call_args.args
        self.assertEqual(status, 200)
        self.assertEqual(mime.split(';')[0], 'application/manifest+json')
        manifest = json.loads(data)
        self.assertEqual(manifest['display'], 'standalone')
        self.assertEqual(manifest['start_url'], '/desk?page=decisions')
        icons = [(icon['src'], int(icon['sizes'].split('x')[0])) for icon in manifest['icons']]
        for src, size in icons + [('/desk/desk-180.png', 180)]:
            status, data, mime = self.get(src).send.call_args.args
            self.assertEqual(status, 200)
            self.assertEqual(mime, 'image/png')
            self.assertEqual(struct.unpack('>II', data[16:24]), (size, size))

    def test_assets_still_require_workspace(self):
        for url in ('/desk', '/desk/desk.webmanifest', '/desk/desk-180.png'):
            gateway = self.get(url, viewer=False)
            gateway.send_error.assert_called_once_with(403)
            gateway.send.assert_not_called()
