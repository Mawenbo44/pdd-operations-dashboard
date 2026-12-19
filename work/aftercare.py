"""After-sales decisions. Official records remain immutable, adjustments are append-only."""
from collections import Counter, defaultdict
from contextlib import closing, nullcontext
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


def disputed_refs(db,mid,cases,*,cache=None,sales_db=None):
    """A case signature alone cannot detect a competing ledger or cache entry."""
    blocked=set()
    if db.execute("select 1 from sqlite_master where type='table' and name='import_conflicts'").fetchone():
        blocked.update(r[0] for r in db.execute("""select distinct item from import_conflicts
            where mid=? and source='refunds' and resolved is null""",(mid,)))
    adjustable={r['ref']:r for r in cases if kind(r) in ('退货待核','补寄')}
    if not adjustable:return blocked
    quick=(cache or {}).get('refunds',{})
    for ref,row in adjustable.items():
        if ref not in quick:continue
        opened,day,sn,cents,status=quick[ref]
        # A still-pending snapshot may predate completion. A completed one
        # has to agree with the official identity and closing facts.
        if ((opened,sn)!=(row['opened'],row['sn']) or
                (status in ('退款成功','确认完成补寄') and
                 (status,day,cents)!=(row['status'],row['day'],row['amount']))):
            blocked.add(ref)
    if sales_db is not None and sales_db.execute("pragma table_info(p_ref)").fetchone():
        refs=list(adjustable)
        for start in range(0,len(refs),400):
            batch=refs[start:start+400]
            marks=','.join('?'*len(batch))
            posted={ref:(sn,status,day,cents) for ref,sn,status,day,cents in sales_db.execute(
                f'select ref,sn,status,day,cents from p_ref where mid=? and ref in ({marks})',(mid,*batch))}
            for ref in batch:
                row=adjustable[ref]
                if posted.get(ref)!=(row['sn'],row['status'],row['day'],row['amount']):
                    blocked.add(ref)
    return blocked


def save(folder,mid,body):
    from business_ledger import connect
    from incremental_profit import read_cache
    ref=body.get('ref')
    if not isinstance(ref,str) or not ref or len(ref)>100:raise ValueError('售后编号无效')
    with closing(connect(folder,True)) as db:
        db.execute('begin')
        row=db.execute('select * from cases where mid=? and ref=?',(mid,ref)).fetchone()
        if not row or kind(row) not in ('补寄','退货待核'):raise ValueError('当前售后不能登记调整')
        path=Path(folder)/'pdd.db'
        source=closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) if path.exists() else nullcontext()
        with source as sales_db:
            if ref in disputed_refs(db,mid,[row],cache=read_cache(Path(folder),mid),sales_db=sales_db):
                raise ValueError('售后记录冲突，请先核对原始售后')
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


def prior_unshipped(db, sales, mid, start, cases, parts):
    """A partial first day may prove one older order, never that whole day."""
    if sales is None:return set()
    prior={r['sn']:r for r in cases if r['kind']=='未发货退款' and r['day'] and r['day']>=start}
    candidates={r['sn']:r for r in parts if r['sn'] in prior and r['mid']==mid
                and r['day'] and r['day']<start and r['status']=='未发货，退款成功'}
    if not candidates:return set()
    for conn,table,required in (
            (db,'payment_orders','paid_at deal_at shipped received status buyer platform income checked'),
            (sales,'p_sale','mid sn day goods_id sku qty status income')):
        if not set(required.split())<={x[1] for x in conn.execute(f'pragma table_info({table})')}:
            return set()
    # Do not rescue a rejected or damaged *whole* day using boundary rows.
    recorded={d for d, in db.execute("select day from source_days where mid=? and source='orders'",(mid,))}
    from business_ledger import observed_stamp,stamp
    now=stamp()
    eligible=set()
    for sn,line in candidates.items():
        if not sn or line['day'] in recorded or 'checked' not in line.keys():continue
        checked=observed_stamp(line['checked'])
        if not checked or checked>now or checked[:10]<=prior[sn]['day']:continue
        paid=db.execute("""select paid_at,deal_at,status,buyer,platform,income,checked from payment_orders
             where mid=? and sn=? and shipped is null and received is null""",(mid,sn)).fetchall()
        if len(paid)!=1:continue
        when,deal,status,buyer,coupon,income,seen=paid[0]
        if (not when or not deal or when>deal or deal[:10]!=line['day'] or seen!=line['checked']
                or (status,buyer,coupon,income)!=(line['status'],line['paid'],line['platform'],line['received'])
                or any(type(v) is not int or v<0 for v in (buyer,coupon,income))
                or buyer+coupon!=income or not line['gid'] or not line['sku']):
            continue
        booked=sales.execute("""select day,goods_id,sku,qty,status,income from p_sale
                               where mid=? and sn=?""",(mid,sn)).fetchall()
        if len(booked)==1 and tuple(booked[0])==(line['day'],line['gid'],line['sku'],line['qty'],status,income):
            eligible.add(sn)
    return eligible


def prior_applications(db, sales, mid, start, cases, cache):
    """A single proven application predating the window cannot certify or repair an entire day."""
    from business_ledger import observed_stamp, stamp
    from order_evidence import original_case
    from profit_store import has_table
    older=[r for r in cases if r['kind']=='未发货退款' and r['opened'] and r['opened']<start<=r['day']]
    if not older or sales is None or not all(has_table(sales,t) for t in ('p_ref','profit_source')):
        return set()
    recorded={x[0] for x in db.execute("select day from source_days where mid=? and source='refunds'",(mid,))}
    eligible=set()
    now=stamp()
    for r in older:
        ref=r['ref']
        checked=observed_stamp(r['checked'])
        if r['opened'] in recorded or not checked or checked[:10]<r['day'] or checked>now:
            continue
        current=cache.get('refunds',{}).get(ref)
        if current and (current[0],current[2])!=(r['opened'],r['sn']):
            continue
        raw=sales.execute("""select p.data from profit_source p join p_ref b on p.shop=b.mid and p.id=b.ref
             where p.shop=? and p.kind='refunds' and p.id=? and b.sn=? and b.status='退款成功'
             and b.day=? and b.cents=?""",(mid,ref,r['sn'],r['day'],r['amount'])).fetchone()
        if raw and original_case(mid,r,raw[0]):
            eligible.add(ref)
    return eligible


def policy(cases,parts,matched,decisions,complete,orders,refunds,*,stages=None,disputed=(),prior=(),prior_apps=(),
           zero_returns=False,zero_reships=False):
    """Do not infer returned stock or reshipment expenses from a refund amount."""
    by_order=defaultdict(list)
    claims=Counter(r['sn'] for r in cases if r['status']=='退款成功')
    for item in parts:by_order[item['sn']].append(item)
    exempt={}
    pending_cost=set()
    adjustments={}
    signatures={}
    defaulted=[]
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
            stage=(stages or {}).get(ref,{})
            verified=stage.get('stage')=='未发货' and stage.get('extent')=='全额'
            # The archive proves a refund on an older sale. It must never
            # create revenue, grant order-day coverage or waive a live cost.
            archived=(not by_order[sn] and stage.get('priorUnshipped') is True and stage.get('priorDay') and r['opened']
                      and stage['priorDay'] not in orders and stage['priorDay']<=r['opened']
                      and stage.get('priorQty')==r['qty'] and stage.get('buyerPaid')==debit
                      and stage.get('platformDiscount')==coupon
                      and ('order_amount' not in r.keys() or r['order_amount'] in (None,debit)))
            retained=(line and line['status']=='未发货，退款成功'
                    and ('mid' not in r.keys() or ('mid' in line.keys() and line['mid']==r['mid']))
                    and (line['day'] in orders or sn in prior) and r['opened'] and line['day']<=r['opened']
                    and type(line['qty']) is int and line['qty']==r['qty'])
            if (sn and verified and ref not in disputed and claims[sn]==1
                    and (r['opened'] in refunds or ref in prior_apps) and day in complete and r['opened']<=day
                    and type(r['qty']) is int and r['qty']>0
                    and type(debit) is int and debit>0 and type(coupon) is int and coupon>=0
                    and r['coupon'] in (None,0,coupon)
                    and (r['amount']==debit or (r['coupon']==coupon and r['amount']==debit+coupon))
                    and (archived or (retained and line['received']==debit+coupon))):
                if retained and line['day'] in orders:
                    exempt[sn]=[line['day'],line['received'],line['qty']]
                    message='未发货且已全额扣回，不计商品成本'
                else:
                    message='期前未发货订单已全额扣回，本期仅计退款'
            else:
                pending=True
                message='发货状态或全额扣回待核'
                # A missing, ambiguous or contradictory dispatch record cannot
                # prove either a normal fulfilment or a waived cost. Carry the
                # hold back to the order, including sales outside this window.
                if sn:pending_cost.add(sn)
        elif mode in ('补寄','退货待核'):
            if ref not in disputed:signatures[ref]=signature(r)
            if ref in disputed:
                pending=True
                message='售后记录冲突，调整待核'
                if decision.get('day') and decision['day']!=day:
                    original=adjustments.setdefault(day,dict(extra=0,recovery=0,gaps=[]))
                    if message not in original['gaps']:original['gaps'].append(message)
                day=decision.get('day') or day
            elif decision.get('day') and decision.get('signature')==signatures[ref]:
                recovery,extra,day,memo=(decision[k] for k in ('recovery','extra','day','memo'))
                message='已确认补寄成本' if mode=='补寄' else '已确认回收与额外成本'
            elif (zero_returns is True and mode=='退货待核' and ref and sn and not decision.get('day')
                  and type(r['amount']) is int and r['amount']>=0):
                # The owner has specified two off-ledger values. This is not
                # evidence of a refund debit, a coupon or waived fulfilment.
                recovery=extra=0
                defaulted.append(ref)
                message='按店主规则，回收价值和账单外支出均为 0 元'
            elif (zero_reships is True and mode=='补寄' and ref and sn and day and not decision.get('day')):
                # A zero expense has no cash date. Keep the case date for display only.
                # The original sale amount in the case is not another refund or a cost.
                recovery=extra=0
                defaulted.append(ref)
                message='按店主规则，补寄新增成本为 0 元'
                if not r['day']:message+='，按申请日展示'
            else:
                pending=True
                message='补寄日期与额外成本待核' if mode=='补寄' else '回收价值与额外成本待核'
                if decision.get('day'):
                    message='售后已变化，请重新核对'
                    # Both the new case day and any previous accounting day
                    # need review before either can publish a final result.
                    if decision['day']!=day:
                        previous=adjustments.setdefault(decision['day'],dict(extra=0,recovery=0,gaps=[]))
                        if message not in previous['gaps']:previous['gaps'].append(message)
        if pending or extra is not None:
            effect=adjustments.setdefault(day,dict(extra=0,recovery=0,gaps=[]))
            if pending:
                if message not in effect['gaps']:effect['gaps'].append(message)
            else:
                effect['extra']+=extra
                effect['recovery']+=recovery
        if debit is not None and coupon is None and evidence and '同单退券待分配' in evidence[0]:
            message+='，同单退券待分配'
        label='退货或取回' if mode=='退货待核' and not pending else mode
        rows.append([day,ref,sn,label,r['status'],debit,coupon,recovery,extra,message,memo,decision.get('revision',0)])
    return dict(exempt=exempt,pendingCostOrders=sorted(pending_cost),
                adjustments=adjustments,rows=rows,signatures=signatures,
                zeroReturns=zero_returns is True,zeroReships=zero_reships is True,defaulted=defaulted)


def no_fulfilment(exempt,sn,day,amount,qty):
    return bool(sn and exempt.get(sn)==[day,amount,qty])
