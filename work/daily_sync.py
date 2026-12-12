"""Serial daily refresh. Use the existing gateway and per-shop operation locks."""
import datetime as dt
import json
import os
import re
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import account_manager

ORIGIN = os.environ.get('PDD_WEB_ORIGIN','https://pdd.aitianhui.cn')


def request(key, path):
    if not re.fullmatch('[a-f0-9]{32}',key):
        raise ValueError('无效的店铺编号')
    req = Request('http://127.0.0.1:18767/shop/'+key+path,
                  headers={'Origin':ORIGIN,'X-Dashboard':'sync'},
                  method='GET' if path=='/status' else 'POST')
    with urlopen(req, timeout=40) as response:
        return json.load(response)


def refresh(key, repair=False):
    initial=request(key,'/status')
    if initial['busy']:
        return 'busy'
    try:
        request(key,'/sync/repair' if repair else '/sync/full')
    except HTTPError as e:
        if e.code==409:
            return 'busy'
        raise
    deadline=time.monotonic()+4800
    while time.monotonic()<deadline:
        status=request(key,'/status')
        if not status['busy']:
            if status['revision']<=initial['revision']:
                return 'interrupted'
            return 'ok' if status['ok'] else 'partial'
        time.sleep(10)
    return 'timeout'


def main():
    repair=dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).hour==11
    failed=False
    for index,row in enumerate(account_manager.listing(),1):
        if row['status']!='ready':
            continue
        try:
            status=refresh(row['id'],repair)
        except (ValueError,KeyError,OSError):
            status='error'
        print('店铺序号',index,status,flush=True)
        if status not in ('ok','partial','busy'):
            failed=True
        if status=='timeout':
            break
    return int(failed)


if __name__=='__main__':
    raise SystemExit(main())
