"""Synthetic QR expiry fixtures only. No request is sent to the platform."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, 'path', [str(ROOT / 'work'), str(ROOT / 'work/skills/pdd-sync-shop/scripts'), *sys.path]):
    import chrome_manager as cm
    import web_binding


class QRRefresh(unittest.TestCase):
    def setUp(self):
        self.tab = dict(type='page', url=cm.MMS_LOGIN+'?from=demo', webSocketDebuggerUrl='test')

    def test_only_read_only_binding_enables_refresh(self):
        import tempfile
        displays=set()
        for workspace, flag in [('primary', '0'), ('a'*32, '1')]:
            with tempfile.TemporaryDirectory() as tmp, \
                 patch.object(web_binding, 'SOCKET_DIR', Path(tmp)), \
                 patch.object(web_binding.subprocess, 'run'), \
                 patch.object(web_binding.subprocess, 'Popen') as spawn, \
                 patch.object(web_binding.accounts, 'cli') as cli:
                def child(argv, **kwargs):
                    if argv[0] == 'Xtigervnc':
                        self.assertEqual(argv[1],kwargs['env']['DISPLAY'])
                        displays.add(argv[1])
                        Path(argv[argv.index('-rfbunixpath')+1]).touch()
                        self.assertEqual('-AcceptPointerEvents=0' in argv, flag == '1')
                    return Mock(**{'poll.return_value': None})
                spawn.side_effect = child
                web_binding.login(dict(id='b'*32, label='演示店', chrome=12345+int(flag), workspace=workspace), {})
                self.assertEqual(cli.call_args.args[0]['PDD_WEB_SCAN_ONLY'], flag)
        self.assertEqual(len(displays),2)

    def test_only_single_official_login(self):
        with patch.object(cm, '_ws_connect') as connect:
            for url in ['http://mms.pinduoduo.com/login', cm.MMS_HOME, cm.MMS_LOGIN+'-extra',
                        'https://example.org/?url='+cm.MMS_LOGIN]:
                self.assertFalse(cm._refresh_expired_qr([dict(self.tab, url=url)]))
            self.assertFalse(cm._refresh_expired_qr([self.tab, self.tab]))
            connect.assert_not_called()
            ws = connect.return_value
            ws.recv.side_effect = [json.dumps({'id':1, 'result':{'result':{'value':True}}}), TimeoutError()]
            self.assertTrue(cm._refresh_expired_qr([self.tab]))
            self.assertEqual(json.loads(ws.send.call_args.args[0])['params']['expression'], cm._REFRESH_EXPIRED_QR)
            self.assertFalse(cm._refresh_expired_qr([self.tab]))
            self.assertEqual(ws.close.call_count, 2)

    def test_scan_only_cooldown_and_limit(self):
        for mode, count in [('0', 0), ('1', 5)]:
            now = 0
            def advance(seconds):
                nonlocal now
                now += seconds
            clock = Mock()
            clock.time.side_effect = clock.monotonic.side_effect = lambda: now
            clock.sleep.side_effect = advance
            with patch.dict(os.environ, PDD_WEB_SCAN_ONLY=mode), patch.object(cm,'time',clock), \
                 patch.object(cm,'probe',return_value=[self.tab]), \
                 patch.object(cm,'_refresh_expired_qr',return_value=True) as refresh:
                self.assertIsNone(cm.detect_mall_id(1, timeout_s=42))
                self.assertEqual(refresh.call_count, int(mode))
                refresh.reset_mock()
                self.assertIsNone(cm.detect_mall_id(1, timeout_s=600))
                self.assertEqual(refresh.call_count, count)

    @unittest.skipUnless(shutil.which('chromium') and importlib.util.find_spec('playwright'), '需要 Chromium')
    def test_expired_only_in_visible_card(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=shutil.which('chromium'))
            page = browser.new_page()
            page.route('**/*', lambda r: r.fulfill(content_type='text/html', body='<body></body>'))
            button = '<button onclick="window.clicked=true"><span>点击刷新</span></button>'
            card = '<div><div>二维码已失效</div>'+button+'</div>'
            for url, html, expected in [
                (cm.MMS_LOGIN, card, True), (cm.MMS_LOGIN+'/?demo=1', card, True),
                (cm.MMS_HOME, card, False), ('https://example.org/login', card, False),
                (cm.MMS_LOGIN, card.replace('二维码已失效','扫码成功，请在手机确认'), False),
                (cm.MMS_LOGIN, card.replace('<button','<button disabled'), False),
                (cm.MMS_LOGIN, '<div hidden>'+card+'</div>', False),
                (cm.MMS_LOGIN, card+card, False),
                (cm.MMS_LOGIN, card+'<div style="position:fixed;inset:0"></div>', False),
            ]:
                with self.subTest(url=url, expected=expected):
                    page.goto(url)
                    page.set_content(html)
                    self.assertIs(page.evaluate(cm._REFRESH_EXPIRED_QR), expected)
                    self.assertIs(page.evaluate('Boolean(window.clicked)'), expected)
            browser.close()
