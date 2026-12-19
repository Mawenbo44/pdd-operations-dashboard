"""Certify one order, keep every SKU. Never distribute a payment over guessed lines."""
from collections import Counter, defaultdict
import hashlib
import json


def _json(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)


def _digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _whole(values):
    return len(set(values))==1


def _numbers(*values):
    return all(type(v) is int and v>=0 for v in values)


def _candidate(mid,sn,rows,lines):
    """Enumerate only models supported by actual fields, not by a residual."""
    from payment_evidence import _order, _amount
    entries=[]
    for row,line in zip(rows,lines,strict=True):
        payment=_order(row)
        _,_,_,day,gid,sku,spec,qty,total,paid,platform,income,status,_=line
        if (not gid or not sku or not day or not payment[1] or not payment[2]
                or not _numbers(paid,platform,total,income)
                or paid+platform!=income):
            return []
        terms=(_amount(row,'邮费'),_amount(row,'店铺优惠折扣'))
        if ('邮费(元)' in row or '店铺优惠折扣(元)' in row) and not _numbers(*terms):return []
        # A zero-price gift consumes inventory. Do not infer missing terms or
        # accept a cart consisting entirely of zero-priced rows.
        if not income and (not _numbers(*terms) or total+terms[0]!=terms[1]):return []
        item=dict(goods_id=gid,sku=sku,spec=spec,qty=qty,goods=str(row.get('商品') or ''),
                  total=total,paid=paid,platform=platform,received=income,
                  freight=terms[0],discount=terms[1],instant=payment[6])
        entries.append((payment,item))
    entries.sort(key=lambda x:x[1]['sku'])
    items=[r[1] for r in entries]
    if not any(i['received'] for i in items):return []
    if len({r['sku'] for r in items})!=len(items):return []
    if not _whole([p[:4]+p[8:] for p,_ in entries]):return []
    p=entries[0][0]
    if not _whole([tuple(i[k] is None for k in ('freight','discount','instant')) for i in items]):
        return []
    result=[]
    columns=('paid','platform','received','instant','freight','discount')
    for basis in ('whole','lines'):
        if basis=='whole' and not _whole([tuple(i[k] for k in columns) for i in items]):continue
        values={k:items[0][k] if basis=='whole' or items[0][k] is None else sum(i[k] for i in items)
                for k in columns}
        # When the file supplies terms, require both sides of the price bridge.
        gross=sum(i['total'] for i in items)
        if basis=='whole' and _whole([i['total'] for i in items]):
            gross=items[0]['total']
        if values['freight'] is not None:
            if basis=='lines' and any(i['total']+i['freight']-i['discount']!=i['received'] for i in items):
                continue
            wanted=values['received']-values['freight']+values['discount']
            if gross!=wanted:
                if basis!='whole' or sum(i['total'] for i in items)!=wanted:continue
                gross=wanted
        elif basis=='lines':
            if any(i['total']!=i['received'] for i in items):continue
        elif gross!=values['received']:
            if sum(i['total'] for i in items)!=values['received']:continue
            gross=sum(i['total'] for i in items)
        head=dict(mid=mid,sn=sn,day=p[2][:10],paid_at=p[1],deal_at=p[2],status=p[3],
                  shipped=p[8],confirmed=p[9],basis=basis,total=gross,qty=sum(i['qty'] for i in items),
                  items=items,**values)
        result.append(head)
    return result


def boundary_replays(db,mid,groups,rows,multi,scope,observed):
    """An edge can advance delivery but cannot change the certified SKU/price basis."""
    from payment_evidence import fulfilment_progress
    edges={sn for sn in multi if groups[sn][0][3] not in scope}
    if not edges:return {}
    old=load(db,mid)
    source=defaultdict(list)
    for row in rows:
        sn=row['订单号'].strip()
        if sn in edges:source[sn].append(row)
    matches={}
    for sn in edges & old.keys():
        prior=old[sn]
        for candidate in _candidate(mid,sn,source[sn],groups[sn]):
            if candidate!=dict(prior,status=candidate['status'],shipped=candidate['shipped'],
                               confirmed=candidate['confirmed']):continue
            if candidate==prior or fulfilment_progress(projections(prior)[1],projections(candidate)[1],observed):
                matches[sn]=candidate
                break
    return matches


def certify(db,mid,groups,rows,multi,singles,scope):
    """Resolve echoed order fields versus line amounts against the original payment day.

    The order's own complete price terms may select a unique composition.
    Ambiguous rows still require an extreme daily match. The independent
    payment validator must explain any statistical gap before profit is final.
    """
    from payment_evidence import _daily
    if not multi or not scope:return {}
    tables={r[0] for r in db.execute("select name from main.sqlite_master where type='table'")}
    if not {'detail_daily','detail_coverage'}<=tables:return {}
    source=defaultdict(list)
    for row in rows:
        sn=row['订单号'].strip()
        if sn in multi:source[sn].append(row)
    options=defaultdict(dict)
    invalid=set()
    counts=Counter()
    paid=Counter()
    for p in singles.values():
        if p[1]:
            d=p[1][:10]
            counts[d]+=1
            if _numbers(p[4],p[5]):paid[d]+=p[4]+p[5]
            else:invalid.add(d)
        elif p[2]:invalid.add(p[2][:10])
    for sn in sorted(multi):
        proposals=_candidate(mid,sn,source[sn],groups[sn])
        if not proposals:
            from profit_import import beijing_time
            invalid.update((beijing_time(r.get('支付时间')) or '')[:10] for r in source[sn])
            continue
        d=proposals[0]['paid_at'][:10]
        if d not in scope or proposals[0]['day'] not in scope:
            invalid.add(d)
            continue
        counts[d]+=1
        options[d][sn]=proposals
    if not options:return {}
    raw=_daily(db,mid,min(options),max(options))
    accepted={}
    for d,orders in options.items():
        if d in invalid or d not in raw or raw[d][0]!=counts[d]:continue
        for sn,values in orders.items():
            if len(values)==1 and _numbers(values[0]['freight'],values[0]['discount']):
                accepted[sn]=values[0]
        for index in (0,-1):
            candidates={sn:values[index] for sn,values in orders.items()}
            amount=paid[d]+sum(v['received'] for v in candidates.values())
            if raw.get(d)==(counts[d],amount):
                accepted.update(candidates)
                break
    return accepted


def projections(bundle):
    """No artificial product or SKU identifiers and no line-level income."""
    b=bundle
    sale=(b['mid'],b['sn'],b['sn'],'','多规格订单',f"{len(b['items'])} 个 SKU",
          b['day'],b['qty'],b['received'],b['deal_at'],'',b['status'])
    payment=tuple(b[k] for k in ('sn','paid_at','deal_at','status','paid','platform',
                                 'instant','received','shipped','confirmed'))
    return sale,payment,(b['freight'],b['discount'])


def persist(db,mid,bundles):
    if not bundles:return
    db.execute("""create table if not exists main.p_sale_bundle(
        mid integer not null,sn text not null,body text not null,digest text not null,
        primary key(mid,sn))""")
    db.executemany("insert or replace into main.p_sale_bundle values(?,?,?,?)",
                   [(mid,sn,_json(b),_digest(b)) for sn,b in bundles.items()])


def load(db,mid,schema='main'):
    """Read-only. Never treat a stale composition as an active sale."""
    if schema not in ('main','mainshop'):raise ValueError('未知销售账本')
    if schema!='main' and not any(r[1]==schema for r in db.execute('pragma database_list')):
        return {}
    if not db.execute(f"select 1 from {schema}.sqlite_master where type='table' and name='p_sale_bundle'").fetchone():
        return {}
    result={}
    for sn,body,digest,line,day,qty,sku,gid,amount,when,status in db.execute(f"""
            select b.sn,b.body,b.digest,s.line,s.day,s.qty,s.sku,s.goods_id,s.income,s.trade_time,s.status
            from {schema}.p_sale_bundle b join {schema}.p_sale s using(mid,sn) where b.mid=?""",(mid,)):
        try:
            b=json.loads(body)
            if (_digest(b)!=digest or b['mid']!=mid or b['sn']!=sn or line!=sn or (sku,gid)!=('','')
                    or (day,qty,amount,when,status)!=(b['day'],b['qty'],b['received'],b['deal_at'],b['status'])
                    or len(b['items'])<2 or sum(i['qty'] for i in b['items'])!=qty):continue
            result[sn]=b
        except (ValueError,KeyError,TypeError,OverflowError):
            continue
    return result


def identity(b):
    return _digest([b['mid'],b['sn'],b['day'],b['received'],
                    [[i['goods_id'],i['sku'],i['spec'],i['qty']] for i in b['items']]])


def payment_mismatches(db,mid,bundles,schema='main'):
    """The retained composition is usable only with its original order-level proof."""
    if schema not in ('main','facts'):raise ValueError('未知支付账本')
    if not bundles:return set()
    tables={r[0] for r in db.execute(f"select name from {schema}.sqlite_master where type='table'")}
    if not {'parts','payment_orders','payment_days','payment_terms','source_days'}<=tables:return set(bundles)
    from payment_evidence import mixed_export_rows
    dates=[b['day'] for b in bundles.values()]
    split={sn for _,sn in mixed_export_rows(db,mid,min(dates),max(dates),tables,schema)}
    closed={d for d, in db.execute(f"""select p.day from {schema}.payment_days p
        join {schema}.source_days s on s.mid=p.mid and s.day=p.day and s.source='payments'
        where p.mid=? and s.status='complete' and s.n=p.paid_n and s.stamp=p.checked
        and substr(p.checked,1,10)>p.day""",(mid,))}
    invalid=set(bundles)
    for row in db.execute(f"""select o.sn,o.paid_at,o.deal_at,o.status,o.buyer,o.platform,
            o.instant,o.income,o.shipped,o.received,t.freight,t.discount
            from {schema}.payment_orders o left join {schema}.payment_terms t using(mid,sn)
            where o.mid=?""",(mid,)):
        b=bundles.get(row[0])
        if not b or row[0] in split or b['day'] not in closed or b['paid_at'][:10] not in closed:continue
        _,payment,terms=projections(b)
        if tuple(row)==payment+terms:invalid.discard(row[0])
    return invalid


def quick_items(record,mid):
    """Keep only product identifiers, variant and quantity, never raw shopper data."""
    from profit_import import verify_mall
    parts=[record]
    for key in ('extraGoodsList','supplementItems'):
        if not record.get(key):continue
        if type(record[key]) is not list:return []
        parts.extend(record[key])
    if len(parts)<2:return []
    items=[]
    for part in parts:
        if not isinstance(part,dict):return []
        verify_mall(part,mid)
        gid=part.get('goods_id',part.get('goodsId'))
        qty=part.get('goods_number',part.get('goodsNumber'))
        sku=part.get('sku_id',part.get('skuId'))
        spec=str(part.get('spec') or '').strip()
        if (type(gid) not in (str,int) or not gid or type(qty) is not int or qty<=0
                or not (sku or spec)):return []
        items.append([str(gid),str(sku or ''),spec,qty])
    return items


def same_quick(b,sale,parts):
    """Every live line must map unambiguously to a distinct official SKU."""
    if not b or not isinstance(parts,list) or len(parts)!=len(b['items']):return False
    day,amount,gid,spec,qty=sale
    if day!=b['day'] or amount is not None or type(qty) is not int:return False
    left={i['sku']:i for i in b['items']}
    for index,values in enumerate(parts):
        if not isinstance(values,list) or len(values)!=4:return False
        product,sku,variant,n=values
        if (type(n) is not int or not (sku or variant)
                or (index==0 and (product,variant,n)!=(str(gid),str(spec or '').strip(),qty))):
            return False
        matches=[k for k,i in left.items() if (product,n)==(i['goods_id'],i['qty'])
                 and (not sku or sku==k) and (not variant or variant==i['spec'])]
        if len(matches)!=1:return False
        del left[matches[0]]
    return not left


def refund_items(order,case,source,*,full=False):
    """Match merchandise, never a share of the order's money.

    A matching count or price cannot break a tie. In particular, a customer
    can return one out of two units of the same variant.
    """
    if (case['mid'],case['sn'])!=(order['mid'],order['sn']):return ()
    title=None
    if source:
        title,sn,ref,spec,qty=source
        if ((sn is not None and str(sn)!=case['sn']) or (ref is not None and str(ref)!=case['ref'])
                or (spec is not None and str(spec).strip()!=(case['spec'] or ''))
                or (qty is not None and qty!=case['qty'])):return ()
        if not sn:title=None
    if (full and not case['spec'] and case['qty']==order['qty']
            and (not title or all(i['goods']==title for i in order['bundle']))):
        return order['bundle']
    if not case['spec'] and not title:return ()
    choices=[i for i in order['bundle'] if i['spec']==(case['spec'] or '')
             and (not title or i['goods']==title)]
    if len(choices)!=1:return ()
    item=choices[0]
    if (type(case['qty']) is not int or not 0<case['qty']<=item['qty']
            or (not case['spec'] and case['qty']!=item['qty'])):return ()
    return choices


def full_refund(order,case,stage,debit,coupon):
    """Require a complete principal and coupon reversal, not just matching unit counts."""
    return (stage.get('extent')=='全额' and stage.get('stage') in ('未发货','已发货未收货','已收货')
            and (case['kind']!='未发货退款' or stage['stage']=='未发货')
            and case['order_amount'] in (None,order['paid'])
            and type(debit) is int and debit>0 and type(coupon) is int and coupon>=0
            and (debit,coupon)==(order['paid'],order['platform'])
            and case['coupon'] in (None,0,coupon) and type(case['qty']) is int
            and (case['amount']==debit or (case['coupon']==coupon and case['amount']==debit+coupon)))


def quick_mismatches(bundles,cache):
    """A known bundle cannot be checked from its primary product alone."""
    sales=cache.get('sales',{})
    items=cache.get('orderItems',{})
    if not isinstance(items,dict):items={}
    days=set(cache.get('order_days',()))
    observed=(cache.get('stamp') or '')[:10]
    return {sn for sn,b in bundles.items()
            if (sn in sales and not same_quick(b,sales[sn],items.get(sn)))
            or (sn not in sales and (sn in items or b['day'] in days and b['day']<observed))}


def order_row(lines,b):
    """Check the retained raw rows again. Mismatches stay separate and fail normal checks."""
    if not b or len(lines)!=len(b['items']):return None
    fields=('sku','spec','qty','total','paid','platform','received')
    actual=Counter((r['gid'],*(r[k] for k in fields)) for r in lines)
    expected=Counter((i['goods_id'],*(i[k] for k in fields)) for i in b['items'])
    if (actual!=expected or any(any(r[k]!=b[k] for k in ('mid','sn','day','status')) for r in lines)):
        return None
    return dict(lines[0],gid='',sku='',spec=f"{len(lines)} 个 SKU",bundle=b['items'],
                **{k:b[k] for k in ('qty','total','paid','platform','received')})


def verified_rows(db,mid,folder):
    """One projection per proven cart for closed payment and receipt checks."""
    from contextlib import closing
    from pathlib import Path
    import sqlite3
    from business_ledger import verified_days
    from import_conflicts import read
    if not folder:return {}
    with closing(sqlite3.connect((Path(folder)/'pdd.db').resolve().as_uri()+'?mode=ro',uri=True)) as sales:
        sales.execute('begin')
        bundles=load(sales,mid)
    if not bundles:return {}
    invalid=payment_mismatches(db,mid,bundles)
    closed=verified_days(db,mid,'orders')
    disputed=read(db,mid)['orders']
    parts=defaultdict(list)
    for line in db.execute('select * from parts where mid=?',(mid,)):
        if line['sn'] in bundles:parts[line['sn']].append(line)
    result={}
    for sn,lines in parts.items():
        b=bundles[sn]
        if sn in invalid or b['day'] not in closed or b['day'] in disputed:continue
        row=order_row(lines,b)
        if row:result[sn]=row
    return result


def collapse(parts,bundles):
    """Replace verified raw groups in a read model only. Keep raw rows in SQLite."""
    for sn,b in bundles.items():
        rows=parts.get(sn,())
        if len(rows)<2:continue
        row=order_row(rows,b)
        if row:parts[sn]=[row]


def project(rows,bundles):
    if not bundles:
        yield from rows
        return
    batches=defaultdict(list)
    for r in rows:
        if r['sn'] in bundles:batches[r['sn']].append(r)
        else:yield r
    collapse(batches,bundles)
    for batch in batches.values():yield from batch
