"""After-sales decisions. Official records remain immutable, adjustments are append-only."""
from collections import Counter, defaultdict
from contextlib import closing
import datetime as dt
import hashlib
import json
from pathlib import Path
import sqlite3

TZ=dt.timezone(dt.timedelta(hours=8))
DB='aftercare.db'
RETURN={'退货退款','退款（消费者同意商家取回商品）'}
FIELDS='核算日 售后编号 订单号 处理方式 售后状态 商家退款扣账¥ 退券扣账¥ 回收价值¥ 额外成本¥ 核算说明 备注 版本'.split()


def kind(case):
    if case['status']=='确认完成补寄' and case['kind']=='补寄':return '补寄'
    if case['status']!='退款成功' or not case['day']:return None
    if case['kind'] in RETURN:return '退货待核'
    if case['kind']=='未发货退款':return '发货前退款'
    if case['kind']=='退款':return '仅退款'
    return '其他退款'


def signature(r):
    facts=[r[k] for k in ('ref','sn','kind','status','day','opened','qty','amount','coupon')]
    return hashlib.sha256(json.dumps(facts).encode()).hexdigest()


def reviews(folder,mid):
    path=Path(folder)/DB
    if not path.exists():return {}
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as c:
        c.row_factory=sqlite3.Row
        if not c.execute("pragma table_info(review)").fetchone():return {}
        return {r['ref']:dict(r) for r in c.execute('select * from review where mid=? order by revision',(mid,))}


def save(folder,mid,body):
    from business_ledger import connect
    ref=body.get('ref')
    if not isinstance(ref,str) or not ref or len(ref)>100:raise ValueError('售后编号无效')
    with closing(connect(folder,True)) as db:
        row=db.execute('select * from cases where mid=? and ref=?',(mid,ref)).fetchone()
        if not row or kind(row) not in ('补寄','退货待核'):raise ValueError('当前售后不能登记调整')
        source=signature(row)
        if body.get('signature')!=source:
            raise ValueError('原始售后已变化，请刷新后重新核对')
    action=body.get('action')
    if action not in ('post','undo'):raise ValueError('操作无效')
    memo=body.get('memo','')
    if not isinstance(memo,str) or len(memo)>100 or any(ord(v)<32 for v in memo):raise ValueError('备注过长或格式有误')
    revision=body.get('revision')
    if type(revision) is not int:raise ValueError('请刷新售后明细后重试')
    recovery=extra=day=None
    if action=='post':
        recovery,extra=body.get('recovery'),body.get('extra')
        if not all(type(x) is int and 0<=x<=100_000_000 for x in (recovery,extra)):
            raise ValueError('金额无效，请明确填写金额，确无发生填 0')
        if kind(row)=='补寄' and recovery:raise ValueError('补寄不能登记回收价值')
        try:day=dt.date.fromisoformat(body['day'])
        except (KeyError,TypeError,ValueError):raise ValueError('请选择核算日') from None
        if str(day)<(row['day'] or row['opened']) or day>dt.datetime.now(TZ).date():
            raise ValueError('日期应在退款完成或补寄申请之后，且不晚于今天')
        day=str(day)
    with closing(sqlite3.connect(Path(folder)/DB,timeout=6)) as c,c:
        c.execute('begin immediate')
        c.execute("""create table if not exists review(
            revision integer primary key,mid integer,ref text,signature text,day text,
            recovery integer,extra integer,memo text,stamp text)""")
        last=c.execute('select revision,day from review where mid=? and ref=? order by revision desc limit 1',
                       (mid,ref)).fetchone()
        if (last[0] if last else 0)!=revision:raise ValueError('记录已更新，请刷新页面后再核对')
        if action=='undo' and not (last and last[1]):raise ValueError('没有可撤销的记录')
        c.execute('insert into review(mid,ref,signature,day,recovery,extra,memo,stamp) values(?,?,?,?,?,?,?,?)',
                  (mid,ref,source,day,recovery,extra,memo.strip(),dt.datetime.now(TZ).isoformat(timespec='seconds')))


def policy(cases,parts,matched,decisions,complete,orders,refunds):
    """Do not infer returned stock or reshipment expenses from a refund amount."""
    by_order=defaultdict(list)
    claims=Counter(r['sn'] for r in cases if r['status']=='退款成功')
    for item in parts:by_order[item['sn']].append(item)
    exempt={}
    adjustments={}
    signatures={}
    rows=[]
    for r in cases:
        mode=kind(r)
        if not mode:continue
        sn,ref=r['sn'],r['ref']
        day=r['day'] or r['opened']
        debit,coupon,*evidence=matched.get(ref,(None,None))
        pending=False
        recovery=extra=None
        decision=decisions.get(ref,{})
        memo=''
        message='保留发货成本'
        if mode=='发货前退款':
            line=by_order[sn][0] if len(by_order[sn])==1 else None
            if (line and sn and line['status']=='未发货，退款成功' and claims[sn]==1
                    and ('mid' not in r.keys() or ('mid' in line.keys() and line['mid']==r['mid']))
                    and line['day'] in orders and r['opened'] in refunds and day in complete
                    and line['day']<=r['opened']<=day
                    and type(debit) is int and debit>0 and type(coupon) is int and coupon>=0
                    and r['coupon'] in (None,0,coupon) and line['received']==debit+coupon
                    and (r['amount']==debit or (r['coupon']==coupon and r['amount']==debit+coupon))
                    and type(line['qty']) is int and line['qty']>0 and line['qty']==r['qty']):
                exempt[sn]=[line['day'],line['received'],line['qty']]
                message='未发货且已全额扣回，不计商品成本'
            else:
                pending=True
                message='发货状态或全额扣回待核'
        elif mode in ('补寄','退货待核'):
            signatures[ref]=signature(r)
            if decision.get('day') and decision.get('signature')==signatures[ref]:
                recovery,extra,day,memo=(decision[k] for k in ('recovery','extra','day','memo'))
                message='已确认补寄成本' if mode=='补寄' else '已确认回收与额外成本'
            else:
                pending=True
                message='补寄日期与额外成本待核' if mode=='补寄' else '回收价值与额外成本待核'
                if decision.get('day'):message='售后已变化，请重新核对'
        if pending or extra is not None:
            effect=adjustments.setdefault(day,dict(extra=0,recovery=0,gaps=[]))
            if pending:
                if message not in effect['gaps']:effect['gaps'].append(message)
            else:
                effect['extra']+=extra
                effect['recovery']+=recovery
        if debit is not None and coupon is None and evidence and '同单退券待分配' in evidence[0]:
            message+='，同单退券待分配'
        rows.append([day,ref,sn,mode,r['status'],debit,coupon,recovery,extra,message,memo,decision.get('revision',0)])
    return dict(exempt=exempt,adjustments=adjustments,rows=rows,signatures=signatures)


def no_fulfilment(exempt,sn,day,amount,qty):
    return bool(sn and exempt.get(sn)==[day,amount,qty])
