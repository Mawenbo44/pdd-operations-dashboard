"""Exercise the deployed templates in Chromium against a synthetic same-origin service."""
from importlib.util import find_spec
from pathlib import Path
import secrets
import shutil
import unittest
from urllib.parse import parse_qs, urlsplit

CHROME = shutil.which('chromium') or shutil.which('google-chrome') or shutil.which('chromium-browser')
PAGES = Path(__file__).resolve().parents[1] / 'deploy' / 'pages'
ORIGIN = 'https://offline.invalid'
LOGIN_ERROR = '账号或密码有误，或账号已停用。'


@unittest.skipUnless(CHROME and find_spec('playwright'), '需要本机 Chromium 和 Python Playwright')
class AuthPagesBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.login = (PAGES / 'login.html').read_text(encoding='utf-8-sig')
        cls.team = (PAGES / 'team.html').read_text(encoding='utf-8-sig')
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(executable_path=CHROME)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.errors, self.posts = [], []
        self.admin = True
        self.team_status = 200
        self.role = 'viewer'
        self.page = self.browser.new_page(viewport=dict(width=1440, height=900), offline=True,
                                          service_workers='block')
        self.addCleanup(self.assertEqual, self.errors, [])
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(5000)
        self.page.on('pageerror', lambda error: self.errors.append(str(error)))
        self.page.context.route('**/*', self.respond)

    def respond(self, route):
        request = route.request
        url = urlsplit(request.url)
        if (url.scheme + '://' + url.netloc != ORIGIN or url.query
                or request.method == 'POST' and request.headers.get('origin') != ORIGIN):
            self.errors.append('请求越过同源边界或包含查询参数')
            return route.abort()
        if request.method == 'GET':
            if url.path in ('/login', '/join'):
                return route.fulfill(content_type='text/html', body=self.login)
            if url.path == '/team':
                return route.fulfill(content_type='text/html', body=self.team)
            if url.path == '/team/api':
                if self.team_status != 200:
                    return route.fulfill(status=self.team_status, json={'error': '无权访问'})
                member = dict(id='m', username='合成成员'*10, role='operator', created=1788888800, active=True)
                return route.fulfill(json=dict(admin=self.admin, members=[member], pending=[]))
            if url.path == '/':
                return route.fulfill(content_type='text/html', body='<title>工作台</title>')
        if request.method == 'POST':
            form = parse_qs(request.post_data or '', keep_blank_values=True)
            self.posts.append((url.path, form))
            if url.path == '/login':
                return route.fulfill(status=401, content_type='text/html',
                                     body=self.login.replace('<!--ERROR-->', LOGIN_ERROR))
            if url.path == '/join':
                if form.get('op') == ['preview']:
                    return route.fulfill(json=dict(role=self.role, switchAccount=True))
                return route.fulfill(status=201, json=dict(ok=True))
            if url.path == '/team/api':
                role = 'owner' if form.get('op') == ['invite_merchant'] else form.get('role', [''])[0]
                return route.fulfill(status=201, json=dict(role=role, link=ORIGIN+'/join#synthetic'))
        self.errors.append('页面发起了非预期请求')
        return route.abort()

    def check_layout(self):
        self.assertTrue(self.page.evaluate('document.documentElement.scrollWidth <= innerWidth'))

    def fill_account(self):
        self.page.fill('[name=username]', '合成账号')
        self.page.fill('[name=password]', secrets.token_hex(12))

    def test_login_health_marker_form_submission_and_server_error(self):
        p = self.page
        # The release health check reads these markers without executing JavaScript.
        self.assertIn('<form', self.login)
        self.assertIn('type="password"', self.login)
        self.assertEqual(self.login.count('<!--ERROR-->'), 1)
        p.goto(ORIGIN+'/login')
        self.assertEqual(p.locator('form').get_attribute('action'), '/login')
        self.assertEqual(p.locator('form').get_attribute('method'), 'post')
        self.assertEqual(p.locator('#username').get_attribute('autocomplete'), 'username')
        self.assertEqual(p.locator('#password').get_attribute('autocomplete'), 'current-password')
        self.assertEqual(p.locator('#password').get_attribute('type'), 'password')
        self.fill_account()
        p.click('#show')
        self.assertEqual(p.locator('#password').get_attribute('type'), 'text')
        self.assertEqual(self.posts, [])
        p.click('button[type=submit]')
        p.locator('#error:not(:empty)').wait_for()
        self.assertEqual(p.locator('#error').inner_text(), LOGIN_ERROR)
        self.assertEqual(p.locator('#password').get_attribute('type'), 'password')
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(set(self.posts[0][1]), {'username', 'password'})
        self.check_layout()

    def test_join_previews_then_submits_only_the_confirmed_role(self):
        p = self.page
        for role, label in (('owner', '独立商家'), ('operator', '运营成员'), ('viewer', '只读成员')):
            with self.subTest(role=role):
                self.role = role
                self.posts.clear()
                p.goto(ORIGIN+'/join#synthetic')
                p.locator('form:not([hidden])').wait_for()
                self.assertEqual(p.url, ORIGIN+'/join')
                self.assertEqual(self.posts, [('/join', {'op': ['preview'], 'invitation': ['synthetic']})])
                self.assertIn(label, p.locator('#title').inner_text())
                self.assertIn('0 家店铺' if role == 'owner' else '导出', p.locator('#desc').inner_text())
                self.assertIn('切换', p.locator('#note').inner_text())
                self.assertEqual(p.locator('#password').get_attribute('autocomplete'), 'new-password')
                self.assertEqual(p.locator('#password').get_attribute('minlength'), '12')
                self.check_layout()
                self.fill_account()
                p.click('button[type=submit]')
                p.wait_for_url(ORIGIN+'/')
                self.assertEqual(len(self.posts), 2)
                path, fields = self.posts[-1]
                self.assertEqual(path, '/join')
                self.assertEqual(set(fields), {'username', 'password', 'invitation', 'role'})
                self.assertEqual(fields['invitation'], ['synthetic'])
                self.assertEqual(fields['role'], [role])

    def test_missing_or_unknown_invitation_keeps_registration_closed(self):
        p = self.page
        self.role = 'unknown'
        for suffix, count in (('', 0), ('#synthetic', 1)):
            p.goto(ORIGIN+'/join'+suffix)
            p.locator('#note a[href="/login"]').wait_for()
            self.assertTrue(p.locator('form').is_hidden())
            self.assertEqual(len(self.posts), count)
            p.click('#note a')
            p.wait_for_url(ORIGIN+'/login')

    def test_staff_confirmation_is_reset_on_role_change_and_merchant_invites_are_separate(self):
        p = self.page
        p.goto(ORIGIN+'/team')
        p.click('#openStaff')
        p.select_option('#role', 'operator')
        p.check('#grant')
        self.assertTrue(p.locator('#staffLink').is_enabled())
        p.select_option('#role', 'viewer')
        self.assertFalse(p.locator('#grant').is_checked())
        self.assertTrue(p.locator('#staffLink').is_disabled())
        self.assertEqual(self.posts, [])
        p.check('#grant')
        p.click('#staffLink')
        p.locator('#staff #share').wait_for()
        self.assertEqual(self.posts, [('/team/api', dict(op=['invite_staff'], role=['viewer'], share=['all_shops']))])
        self.assertEqual(p.input_value('#link'), ORIGIN+'/join#synthetic')
        p.click('#newMerchant')
        p.locator('#merchant #share').wait_for()
        self.assertEqual(self.posts[-1], ('/team/api', dict(op=['invite_merchant'])))
        self.assertIn('独立', p.locator('#scopeText').inner_text())
        self.check_layout()

    def test_expired_or_forbidden_team_session_does_not_enable_management(self):
        p = self.page
        self.team_status = 401
        p.goto(ORIGIN+'/team')
        p.wait_for_url(ORIGIN+'/login')
        self.assertEqual(p.locator('#newMerchant').count(), 0)
        self.team_status = 403
        p.goto(ORIGIN+'/team')
        p.locator('#retry').wait_for()
        for selector in ('#newMerchant', '#openStaff', '#roster', '#share'):
            self.assertTrue(p.locator(selector).is_hidden())
        self.team_status, self.admin = 200, False
        p.click('#retry')
        p.locator('#staff').wait_for()
        self.assertTrue(p.locator('#merchant').is_hidden())
        self.assertTrue(p.locator('#owners').is_hidden())
        self.assertEqual(self.posts, [])

    def test_phone_layout_and_motion_preferences(self):
        p = self.page
        for width in (375, 320):
            with self.subTest(width=width):
                p.set_viewport_size(dict(width=width, height=812))
                p.emulate_media(reduced_motion='reduce' if width == 320 else 'no-preference')
                p.goto(ORIGIN+'/login')
                if width == 375:
                    p.evaluate("localStorage.setItem('desk.motion','off')")
                else:
                    p.evaluate("localStorage.removeItem('desk.motion')")
                for path, ready in (('/login', '#show'), ('/join#synthetic', 'form:not([hidden])'),
                                    ('/team', '#openStaff')):
                    p.goto(ORIGIN+path)
                    p.locator(ready).wait_for()
                    if path == '/team':
                        p.click('#openStaff')
                        p.select_option('#role', 'operator')
                        self.check_layout()
                        p.check('#grant')
                        p.click('#staffLink')
                        p.locator('#staff #share').wait_for()
                        self.assertEqual(p.input_value('#link'), ORIGIN+'/join#synthetic')
                    self.check_layout()
                    self.assertEqual(p.evaluate('document.getAnimations().length'), 0)
