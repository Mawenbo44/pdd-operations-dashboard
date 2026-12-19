"""Read-only operations handoff for the overview. No raw orders, amounts or shop names."""
from collections import Counter
from contextlib import closing
from hashlib import sha256
import argparse
import json
import re
import sqlite3

import merchant_console as desk


def reference(workspace,key):
    return sha256((workspace+'/'+key).encode('ascii')).hexdigest()[:16]


def registrations(base,workspace=None):
    registry=base/'registry.db'
    if not registry.is_file() or registry.is_symlink():
        raise ValueError('店铺登记不可用')
    query="select id,workspace,mall,label from accounts where status='ready'"
    args=()
    if workspace is not None:
        if not re.fullmatch('primary|[a-f0-9]{32}',workspace):raise ValueError('工作空间无效')
        query+=' and workspace=?'
        args=(workspace,)
    with closing(sqlite3.connect(registry.resolve().as_uri()+'?mode=ro',uri=True,timeout=2)) as db:
        return db.execute(query+' order by rowid',args).fetchall()


def binding(base,row):
    key,workspace,mall,label=row
    if (not re.fullmatch('[a-f0-9]{32}',key or '') or not re.fullmatch('primary|[a-f0-9]{32}',workspace or '')
            or not re.fullmatch('[1-9][0-9]{0,18}',str(mall)) or not isinstance(label,str)):
        return None
    folder=base/key
    if folder.is_symlink() or not folder.is_dir():return None
    if any((folder/name).is_symlink() for name in ('pdd.db','pdd.db-wal','collection.db','collection.db-wal',
            'aftercare.db','aftercare.db-wal','sync-status.json','incremental-v1.json','incremental-status.json',
            'health.json')):return None
    if all((folder/name).is_file() for name in ('pdd.db','collection.db')):
        return folder,int(mall),label,workspace


def summarize(info):
    home=info['home']
    blocked=home['blocked']
    reasons=Counter(code for codes in blocked.values() for code in set(codes))
    return dict(status='blocked' if blocked or not home['ready'] else 'ready',ready=len(home['ready']),blocked=len(blocked),
                reasons=dict(sorted(reasons.items())),login=bool(info.get('needsLogin')))


def screen(base,workspace,shop=None):
    """Inspect one authorized workspace, revalidating the binding and book after each read."""
    if not workspace:raise ValueError('必须指定工作空间')
    if shop is not None and not re.fullmatch('[a-f0-9]{32}',shop):raise ValueError('店铺登记无效')
    def selected():
        return [r for r in registrations(base,workspace) if shop is None or r[0]==shop]
    rows=selected()
    if not rows:raise ValueError('当前范围无可用店铺')
    results=[]
    versions=[]
    for row in rows:
        key=row[0]
        if not re.fullmatch('[a-f0-9]{32}',key or ''):raise ValueError('店铺登记无效')
        result=dict(ref=reference(workspace,key),status='unavailable')
        results.append(result)
        try:
            bound=binding(base,row)
            if not bound:continue
            folder,mid,label,_=bound
            state=folder/'sync-status.json'
            if state.is_file() and json.loads(state.read_text(encoding='utf8')).get('busy'):
                result.update(status='updating')
                continue
            sig=desk.fingerprint(folder)
            info=desk.fetch(folder,mid,label,'summary')
            if info.get('sync',{}).get('busy'):
                result.update(status='updating')
                continue
            result.update(summarize(info),first=info['first'],through=info['inspection']['through'],
                          dates=info['home']['blocked'])
            versions.append((row,bound,sig,result))
        except (AttributeError,KeyError,OSError,ValueError,TypeError,sqlite3.Error):
            continue
    for row,bound,sig,result in versions:
        if binding(base,row)!=bound or sig!=desk.fingerprint(bound[0]):
            result.clear()
            result.update(ref=reference(workspace,row[0]),status='updating')
    if rows!=selected():raise ValueError('店铺登记已变更，结果已丢弃')
    return results


def main():
    from account_manager import BASE
    parser=argparse.ArgumentParser(description='只读检查所选工作空间的首页报表')
    parser.add_argument('--workspace',required=True)
    parser.add_argument('--shop',help='只检查指定登记 ID')
    args=parser.parse_args()
    try:results=screen(BASE,args.workspace,args.shop)
    except (OSError,ValueError,sqlite3.Error):
        print('无法检查所选范围，请确认登记和工作空间。')
        return 2
    print(json.dumps(results,ensure_ascii=False,indent=2))
    return int(any(r['status']!='ready' for r in results))


if __name__=='__main__':
    raise SystemExit(main())
