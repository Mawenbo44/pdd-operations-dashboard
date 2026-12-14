"""Shop-owned decision history. Never create a store on a read or edit financial data."""
import datetime as dt
import json
import re
import sqlite3
from contextlib import closing

from business_ledger import TZ
from decisions import DAY, cash, delta

DB = 'decisions.db'
STATES = ('待确认', '正常经营', '计划暂停', '准备复售', '已确认可购买')
GOALS = ('保利润', '稳销量', '控退款', '促回款')
MEASURES = {'orders': '支付单数', 'uv': '访客人次', 'spend': '推广消耗', 'profit': '经营利润',
            'income': '成交实收', 'debited': '退款扣账'}
DEFAULT = dict(state='待确认', goal='保利润', resume='', budget=None, loss=None)


def require(condition, msg='请检查输入内容'):
    if not condition:
        raise ValueError(msg)


def phrase(value, length=60):
    require(isinstance(value,str) and 0<len(value.strip())<=length and value.isprintable(), '请检查文字和长度')
    return value.strip()


def number(value, limit=1000000000):
    require(type(value) is int and 0<=value<=limit, '数值超出允许范围')
    return value


def date_of(value):
    require(type(value) is str and re.fullmatch(r'\d{4}-\d\d-\d\d', value))
    return dt.date.fromisoformat(value)


def read(folder, mid):
    book=dict(revision=0, profile=DEFAULT.copy(), actions=[], observations=[])
    path=folder/DB
    if not path.is_file():
        return book
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        actions={}
        samples={}
        for rev,kind,data in db.execute('select rev,kind,data from journal where mid=? order by rev',(mid,)):
            entry=json.loads(data)
            book['revision']=rev
            if kind=='profile':
                book['profile']=entry
            elif kind=='plan':
                actions[rev]=dict(entry,id=rev,status='进行中')
            elif kind=='review':
                actions[entry['id']].update(entry)
            elif kind=='observe':
                samples[(entry['kind'],entry['source'],entry['sku'],entry['day'])]=dict(entry,id=rev)
            elif kind=='withdraw':
                samples={k:v for k,v in samples.items() if v['id']!=entry['id']}
        book['actions']=list(reversed(actions.values()))
        book['observations']=sorted(samples.values(),key=lambda r:(r['day'],r['id']),reverse=True)
    return book


def measure(info, key, start):
    days={r['day']:r for r in info['days']}
    values=[]
    for i in range(7):
        d=str(start+i*DAY)
        r=days.get(d)
        if not r or d>=info['today'] or type(r.get(key)) is not int:
            return None
        ok=r.get('available',{})
        if not {'orders':ok.get('trade') and r['orders']==r['reportedOrders'],
                'uv':ok.get('traffic'),'spend':ok.get('ads'),
                'profit':not r.get('estimated') and not r.get('gaps') and not r.get('incomeEstimated'),
                'income':(ok.get('dealEvidence') or ok.get('orders')) and not r.get('incomeEstimated'),
                'debited':all(ok.get(k) for k in ('debits','bills','refunds'))}[key]:
            return None
        values.append(r[key])
    return sum(values)


def assessment(plan, info):
    key=plan['metric']
    money=key not in ('orders','uv')
    fmt=cash if money else str
    start=date_of(plan['start'])
    base=plan['base']
    target=plan['target']
    up=plan['direction']=='至少'
    prefix=f'全店{MEASURES[key]} · 前7天 {fmt(base)}，目标{plan["direction"]} {fmt(target)}。'
    actual=measure(info,key,start+DAY)
    profit=measure(info,'profit',start+DAY)
    loss=plan['loss']
    stop=None if loss is None or profit is None or plan['profit'] is None else plan['profit']-profit>loss
    if actual is None:
        reason='观察至 '+plan['due'] if info['today']<=plan['due'] else '观察期有缺数，请核对报表'
        return dict(text=prefix+reason+'。',actual=None,met=None,stop=stop)
    met=actual>=target if up else actual<=target
    guard='利润降幅超过上限，停止扩大。' if stop else '利润保护条件待核。' if stop is None else '未超利润降幅上限。'
    change=delta(actual-base) if money else f'{actual-base:+d}'
    return dict(actual=actual,met=met,stop=stop,text=prefix+f'后7天 {fmt(actual)}（{change}），'
                +('达标。' if met else '未达标。')+guard+'前后差异不能单独证明行动效果。')


def display(book, info):
    for plan in book['actions']:
        if plan['status']=='进行中':
            plan['result']=assessment(plan,info)
    book['actions']=[p for p in book['actions'] if p['status']=='进行中']+[
        p for p in book['actions'] if p['status']!='进行中'][:12]
    book['observations']=book['observations'][:100]
    return book


def change(folder,mid,body,fetch_info,role='owner',today=None):
    today=today or dt.datetime.now(TZ).date()
    require(isinstance(body,dict))
    book=read(folder,mid)
    require(number(body.get('revision'))==book['revision'],'店铺记录已更新，请刷新后再操作')
    kind=body.get('op')
    require(role=='owner' or (role=='operator' and kind in ('plan','review')), '当前角色无权操作')
    entry=dict(updated=str(today))
    if kind=='profile':
        require(body.get('state') in STATES and body.get('goal') in GOALS)
        resume=body.get('resume') or ''
        if resume:
            require(body['state']=='计划暂停' and date_of(resume)>=today,'请检查恢复日期')
        entry.update(state=body['state'],goal=body['goal'],resume=resume)
        for k in ('budget','loss'):
            entry[k]=None if body.get(k) is None else number(body[k])
    elif kind=='observe':
        source=phrase(body.get('source'))
        match=phrase(body.get('match'),100)
        group=body.get('kind')
        require(group in ('竞品到手价','原料到仓价','同行支付转化率'))
        require(today-89*DAY<=date_of(body.get('day'))<=today,'请输入近90天的观察日期')
        peer=group=='同行支付转化率'
        sku='' if peer else phrase(body.get('sku'),40)
        value=number(body.get('value'),10000 if peer else 100000000)
        require(peer or value>0,'请填写有效价格')
        entry.update(source=source,match=match,sku=sku,kind=group,value=value,day=body['day'])
    elif kind=='withdraw':
        key=number(body.get('id'))
        require(any(r['id']==key for r in book['observations']))
        entry.update(id=key)
    elif kind=='plan':
        key=body.get('metric')
        direction=body.get('direction')
        require(key in MEASURES and direction in ('至少','至多'))
        require(sum(p['status']=='进行中' for p in book['actions'])<20,'请先复盘已有行动')
        info=fetch_info()
        # A baseline cannot include an unpublished yesterday or silently skip gaps.
        base=measure(info,key,today-7*DAY)
        require(base is not None,'前7天该指标还未核齐，请等日报更新或换一个可核验的指标')
        require(2<=number(body.get('scene'),29))
        entry.update(scene=body['scene'],title=phrase(body.get('title'),160),owner=phrase(body.get('owner'),24),
                     stopRule=phrase(body.get('stopRule'),120),metric=key,direction=direction,
                     target=number(body.get('target')),start=str(today),due=str(today+7*DAY),base=base,
                     loss=book['profile']['loss'],profit=measure(info,'profit',today-7*DAY))
    elif kind=='review':
        key=number(body.get('id'))
        plan=next((p for p in book['actions'] if p['id']==key and p['status']=='进行中'),None)
        require(plan and body.get('status') in ('已停止','已复盘'))
        result=assessment(plan,fetch_info())
        require(body['status']=='已停止' or result['actual'] is not None,'尚无完整观察期，可先选择停止')
        entry.update(id=key,status=body['status'],note=phrase(body.get('note'),180),result=result)
    else:
        raise ValueError('未知操作')
    with closing(sqlite3.connect(folder/DB)) as db, db:
        db.execute('begin immediate')
        db.execute('create table if not exists journal(mid integer, rev integer, kind text, data text, primary key(mid,rev))')
        latest=db.execute('select coalesce(max(rev),0) from journal where mid=?',(mid,)).fetchone()[0]
        require(latest==book['revision'],'请刷新后重试')
        db.execute('insert into journal values(?,?,?,?)',(mid,latest+1,kind,json.dumps(entry,ensure_ascii=False)))
    return dict(revision=latest+1)
