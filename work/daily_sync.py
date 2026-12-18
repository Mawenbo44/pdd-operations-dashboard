"""Serial daily refresh. Use the existing gateway and per-shop operation locks."""
import datetime as dt
import json
import os
import re
import time
from urllib.error import HTTPError
from http.client import HTTPConnection, HTTPException
from contextlib import closing
from gateway_identity import credential
import account_manager

ORIGIN = os.environ.get('PDD_WEB_ORIGIN','https://pdd.aitianhui.cn')


def request(key, path):
    if not re.fullmatch('[a-f0-9]{32}',key):
        raise ValueError('无效的店铺编号')
    if path not in ('/status','/sync/full','/sync/repair','/sync/review','/operations/review'):
        raise ValueError('无效的调度请求')
    headers={'Origin':ORIGIN,'X-Dashboard':'sync','X-Pdd-Schedule':'1',
             'X-Pdd-Job-Token':credential('schedule')}
    # Never send a service credential through proxy variables or follow redirects.
    try:
        with closing(HTTPConnection('127.0.0.1',18767,timeout=40)) as client:
            client.request('GET' if path=='/status' else 'POST','/shop/'+key+path,headers=headers)
            with client.getresponse() as response:
                if response.status not in (200,202):
                    raise HTTPError(path,response.status,'调度请求未完成',{},None)
                return json.load(response)
    except HTTPException as exc:
        raise OSError('本机调度服务响应异常') from exc


def read_status(key):
    # A read is safe to retry. Never replay an ambiguous sync POST.
    for attempt in range(3):
        try:return request(key,'/status')
        except HTTPError as error:
            if error.code not in (502,503,504) or attempt==2:raise
        except (TimeoutError,ConnectionError,OSError):
            if attempt==2:raise
        time.sleep(2**attempt)


def refresh(key, repair=False):
    initial=read_status(key)
    if initial['busy']:
        return 'busy'
    try:
        request(key,'/sync/review' if repair=='review' else '/sync/repair' if repair else '/sync/full')
    except HTTPError as e:
        if e.code==409:
            return 'busy'
        raise
    deadline=time.monotonic()+4800
    while time.monotonic()<deadline:
        status=read_status(key)
        if not status['busy']:
            if status['revision']<=initial['revision']:
                return 'interrupted'
            return 'ok' if status['ok'] else 'partial'
        time.sleep(10)
    return 'timeout'


def post_review(key,status):
    if status in ('ok','partial') and (account_manager.BASE/key/'operations.db').is_file():
        try:
            request(key,'/operations/review')
        except (OSError,ValueError):
            print('商品运营复查暂不可用，保留已同步的报表',flush=True)


def main(argv=None):
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    modes=parser.add_mutually_exclusive_group()
    modes.add_argument('--review',action='store_true')
    modes.add_argument('--repair',action='store_true')
    modes.add_argument('--full',action='store_true')
    args=parser.parse_args(argv)
    now=dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    # A persistent daily timer can fire hours late after a restart.
    repair='review' if args.review else args.repair
    failed=False
    skipped=[]
    for index,row in enumerate(account_manager.listing(),1):
        if row['status']!='ready':
            continue
        try:
            if repair=='review':
                from morning_review import due
                if not any(due(account_manager.BASE/row['id'],int(row['mall']),now.date()-dt.timedelta(days=1))):
                    continue
            status=refresh(row['id'],repair)
        except (ValueError,KeyError,TypeError,OSError):
            status='error'
        print('店铺序号',index,status,flush=True)
        post_review(row['id'],status)
        if status=='busy':skipped.append((index,row['id']))
        if status not in ('ok','partial','busy'):
            failed=True
    # A timeout leaves that shop's task ambiguous. Only retry known busy shops.
    if skipped:
        time.sleep(45)
        for index,key in skipped:
            try:
                status=refresh(key,repair)
            except (ValueError,KeyError,TypeError,OSError):
                status='error'
            print('忙碌店铺复查',index,status,flush=True)
            post_review(key,status)
            if status not in ('ok','partial'):failed=True
    if args.repair:
        import market_reference
        print('公开食糖月报',market_reference.refresh(now.date()),flush=True)
    return int(failed)


if __name__=='__main__':
    raise SystemExit(main())
