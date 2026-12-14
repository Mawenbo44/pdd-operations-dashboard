"""Read only the ministry's public CASDE reports. Never send shop data or cookies."""
import argparse
from datetime import date, datetime, timedelta, timezone
from html import unescape
from html.parser import HTMLParser
from http.client import HTTPSConnection, HTTPException
import json
import os
from pathlib import Path
import re
import tempfile

HOST = 'scs.moa.gov.cn'
ROOT = '/jcyj/'
FILE = Path(__file__).resolve().parent / 'accounts' / 'sugar-casde.json'
BASE = dict(day='2026-12-10', period='2026/27', low=5500, high=6000,
            previous=[5500, 6000], path='202612/t20261210_6490149.htm')
PATH = r'(\d{6}/t(\d{8})_\d+\.htm)'
TITLE = '中国农产品供需形势分析'
MAX_BYTES = 3_000_000
BEIJING = timezone(timedelta(hours=8))


def published(path):
    m = re.fullmatch(PATH, path)
    if not m or path[:6] != m[2][:6]:
        raise ValueError('月报路径与日期不一致')
    return datetime.strptime(m[2], '%Y%m%d').date()


def valid(row, today):
    if not isinstance(row, dict) or set(row) != set(BASE):
        return False
    try:
        day = published(row['path'])
        if str(day) != row['day'] or not date.fromisoformat(BASE['day']) <= day <= today:
            return False
        if not re.fullmatch(r'20\d\d/\d\d', row['period']):
            return False
        start = int(row['period'][:4])
        if start not in (day.year-1, day.year) or int(row['period'][-2:]) != (start+1) % 100:
            return False
        def interval(v):
            return (type(v) is list and len(v) == 2 and all(type(n) is int for n in v)
                    and 0 < v[0] <= v[1] < 100000)
        return interval([row['low'], row['high']]) and (
            row['previous'] is None or interval(row['previous']))
    except (ValueError, TypeError, KeyError):
        return False


def cached(today, path):
    try:
        row = json.loads(path.read_text(encoding='utf8'))
        if valid(row, today):
            return row
    except (OSError, TypeError, ValueError):
        pass
    return None


def latest(today, path=FILE):
    return cached(today, path) or (BASE if valid(BASE, today) else None)


class ReportLinks(HTMLParser):
    """The official index nests the issue name and date in separate spans."""
    def __init__(self, today):
        super().__init__()
        self.today = today
        self.links = {}
        self.href = None

    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            values = dict(attrs)
            self.href = values.get('href')
            self.label = [values.get('title') or '']

    def handle_data(self, data):
        if self.href:
            self.label.append(data)

    def handle_endtag(self, tag):
        if tag != 'a' or not self.href:
            return
        path, self.href = self.href, None
        for prefix in ('https://' + HOST + ROOT, ROOT, './'):
            if path.startswith(prefix):
                path = path[len(prefix):]
                break
        label = re.sub(r'\s+', '', ''.join(self.label))
        if TITLE not in label or 'CASDE' not in label.upper():
            return
        try:
            day = published(path)
        except ValueError:
            return
        if day <= self.today:
            self.links[path] = day


def parse(body, path, today):
    day = published(path)
    text = ' '.join(unescape(re.sub(r'<[^>]+>', ' ', body)).split())
    if TITLE not in text or text.count('中国食糖供需平衡表') != 1:
        raise ValueError('没有唯一的食糖平衡表')
    dates = re.findall(r'(\d{4})\s*年\s*(\d{1,2})\s*月\s*' + TITLE, text)
    if dates and (day.year, day.month) != tuple(map(int, dates[0])):
        raise ValueError('月报期次不一致')
    table = text.split('中国食糖供需平衡表', 1)[1]
    header = table.split('万吨', 1)[0]
    years = re.findall(r'20\d\d/\d\d', header)
    if len(years) != 4 or '预测' not in header.rsplit(years[-1], 1)[1]:
        raise ValueError('预测年度待核')
    forecast = re.findall(r'(\d{1,2})\s*月\s*预测', header)
    if forecast and int(forecast[-1]) != day.month:
        raise ValueError('预测月份待核')
    # The second historic column may still be a range before that season closes.
    price = r'\d+(?:\s*[-—–至]\s*\d+)?'
    span = r'(\d+)\s*[-—–至]\s*(\d+)'
    pattern = (r'(?<![\w])元\s*/\s*吨(?:\s*[（(][^）)]{0,40}[）)])?\s*国内食糖价格\s+'
               + price + r'\s+' + price + r'\s+' + span + r'\s+' + span + r'(?![\d.])')
    hits = re.findall(pattern, table)
    if len(hits) != 1 or table.count('国内食糖价格') != 1:
        raise ValueError('国内食糖价格单位或区间待核')
    a, b, low, high = map(int, hits[0])
    previous = [a, b] if years[-2] == years[-1] else None
    result = dict(day=str(day), period=years[-1], low=low, high=high, previous=previous, path=path)
    if not valid(result, today):
        raise ValueError('日期、年度或数值待核')
    return result


def download(path):
    if path:
        published(path)
    conn = HTTPSConnection(HOST, timeout=6)
    try:
        conn.request('GET', ROOT + path)
        response = conn.getresponse()
        if response.status in (401, 403, 429):
            raise PermissionError(f'农业农村部公开页面 HTTP {response.status}')
        if response.status != 200:
            raise OSError('公开来源暂不可用')
        raw = response.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError('月报长度异常')
        return raw.decode('utf-8-sig')
    finally:
        conn.close()


def verify(today, *, newer_than=None):
    """Read the newest dated report. Ignore duplicate links, but never retry a denial."""
    index = ReportLinks(today)
    index.feed(download(''))
    index.close()
    if not index.links:
        raise ValueError('目录中没有可验证的月报')
    day = max(index.links.values())
    if newer_than and day <= newer_than:
        return None
    candidates = [path for path, d in index.links.items() if d == day]
    # Some monthly issues have several separate same-day pages. A format mismatch
    # can be local to a page. A refusal or transport error aborts the whole refresh.
    for target in candidates[:3]:
        html = download(target)
        try:
            return parse(html, target, today)
        except ValueError:
            continue
    raise ValueError('最新月报的食糖表待核')


def save(result, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False, encoding='utf8') as file:
            tmp = Path(file.name)
            json.dump(result, file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def refresh(today, path=FILE, *, force=False):
    """Run after collection. The baseline is a fallback, not proof of a successful sync."""
    old = cached(today, path)
    if not force and old and today - date.fromisoformat(old['day']) < timedelta(days=25):
        return '沿用本期'
    try:
        threshold = date.fromisoformat(old['day']) if old and not force else None
        result = verify(today, newer_than=threshold)
        if result is None:
            return '未发布下一期'
        # Re-read after the network call in case another publisher committed first.
        current = latest(today, path)
        if current and result['day'] < current['day']:
            return '目录较旧，保留原记录'
        if current and result['day'] == current['day'] and any(
                current[k] != result[k] for k in ('period', 'previous', 'low', 'high')):
            return '同期数据不一致，保留原记录'
        save(result, path)
        return '已更新'
    except PermissionError as exc:
        if str(exc).startswith('农业农村部公开页面 HTTP '):
            return f'{exc}，保留原记录'
        return '月报缓存权限异常，保留原记录'
    except (OSError, HTTPException, ValueError, OverflowError):
        return '来源受限或格式待核，保留原记录'


def main():
    parser = argparse.ArgumentParser(description='核对农业农村部公开食糖月报')
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--verify', action='store_true', help='只核对最新一期，无写入')
    group.add_argument('--sync', action='store_true', help='核对最新一期并更新缓存')
    args = parser.parse_args()
    today = datetime.now(BEIJING).date()
    if args.sync:
        status = refresh(today, force=True)
        print(status)
        if status != '已更新':
            return 1
        record = latest(today)
    else:
        try:
            record = verify(today)
        except PermissionError as exc:
            print(str(exc))
            return 1
        except (OSError, HTTPException, ValueError):
            print('来源不可用或月报待核')
            return 1
    print(json.dumps(record, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
