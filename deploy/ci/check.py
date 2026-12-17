"""Offline release checks, run from the repository root with Python 3.12."""
import argparse
from html.parser import HTMLParser
from pathlib import Path
import subprocess
import sys
import unittest


class InlineScripts(HTMLParser):
    """Check executable script elements while ignoring external links and JSON data."""
    mode = None
    count = 0

    def handle_starttag(self, tag, attrs):
        if tag != 'script':
            return
        attrs = dict(attrs)
        kind = (attrs.get('type') or '').strip().lower()
        if 'src' not in attrs and kind in ('', 'module', 'text/javascript', 'application/javascript'):
            self.mode = 'module' if kind == 'module' else 'commonjs'

    def handle_endtag(self, tag):
        if tag == 'script':
            self.mode = None

    def handle_data(self, data):
        if self.mode and data.strip():
            subprocess.run(['node', '--check', '--input-type=' + self.mode],
                           input=data, text=True, check=True)
            self.count += 1


def syntax():
    tracked = subprocess.check_output(['git', 'ls-files', '-z'], text=True)
    counts = dict(python=0, javascript=0, inline=0, shell=0)
    for name in tracked.split('\0'):
        path = Path(name)
        if path.is_symlink() or not path.is_file():
            continue
        try:
            if path.suffix == '.py':
                compile(path.read_bytes(), name, 'exec')
                counts['python'] += 1
            elif path.suffix in ('.js', '.mjs', '.cjs'):
                subprocess.run(['node', '--check', '--', name], check=True)
                counts['javascript'] += 1
            elif path.suffix == '.html':
                parser = InlineScripts()
                parser.feed(path.read_text(encoding='utf-8-sig'))
                parser.close()
                counts['inline'] += parser.count
            elif path.suffix in ('', '.sh'):
                with path.open('rb') as source:
                    first = source.readline(256).strip()
                if path.suffix == '.sh' or first.startswith(b'#!') and first.endswith((b'/bash', b' bash', b'/sh', b' sh')):
                    shell = 'sh' if first.endswith((b'/sh', b' sh')) else 'bash'
                    subprocess.run([shell, '-n', '--', name], check=True)
                    counts['shell'] += 1
        except subprocess.CalledProcessError:
            raise SystemExit(f'Syntax check failed in {name}') from None
    print('Files and inline scripts checked:', counts)
    if not all(counts.values()):
        raise SystemExit('Expected tracked Python, JavaScript, inline scripts and shell scripts')


class StrictResult(unittest.TextTestResult):
    browser_tests = 0

    def startTest(self, test):
        super().startTest(test)
        if test.id().startswith('test_desk_regression.DeskBrowser.'):
            self.browser_tests += 1


def tests(directory):
    # Match the import path of python -m unittest discover from the repository root.
    sys.path.insert(0, str(Path.cwd()))
    suite = unittest.defaultTestLoader.discover(directory)
    result = unittest.TextTestRunner(resultclass=StrictResult, verbosity=2).run(suite)
    if not result.wasSuccessful() or not result.testsRun or result.skipped:
        raise SystemExit('All tests must run and pass without skips')
    if directory == 'tests' and not result.browser_tests:
        raise SystemExit('Chromium workbench tests did not run')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('check', choices=('syntax', 'tests', 'backend/tests'))
    check = parser.parse_args().check
    if check == 'syntax':
        syntax()
    else:
        tests(check)
