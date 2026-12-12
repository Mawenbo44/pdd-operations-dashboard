"""Read-only evidence tables. All amounts use integer cents, all days use China time."""
import datetime as dt
import json
import sqlite3
from collections import Counter,defaultdict
from contextlib import closing
from business_ledger import TZ,connect,ad_days,category,verified_days,dates
from profit_calc import count,yuan
from detail_store import verified_promotion_days


def coverage(db,mid):
    return {source:verified_days(db,mid,source) for source in ('bills','orders','refunds','ad_account')}


def split_refund(case,ledger,unique,verified):
    """Separate a merchant debit only with unambiguous evidence; discounts are not platform liabilities."""
    if case['status']!='退款成功':return None,None,'未完成退款'
    if not verified:return None,None,'资金未齐'
    if not unique:return None,None,'同日多售后待核'
    principal=[-a for cat,a in ledger if cat=='订单退款']
    coupon=[-a for cat,a in ledger if cat=='退款退券']
    if len(principal)!=1 or len(coupon)>1 or min(principal+coupon)<0:
        return None,None,'无唯一同日退款扣账'
    p=principal[0];v=sum(coupon)
    if case['amount'] not in (p,p+v):return p,v,'售后与扣账不同'
    return p,v,('退款已含退券' if v and p+v==case['amount'] else '同日扣账匹配')


def report(folder,mid,label):
    with closing(connect(folder,True)) as db:
        db.execute('attach database ? as mainshop',((folder/'pdd.db').resolve().as_uri()+'?mode=ro',))
        db.execute('begin')
        if {r[0] for r in db.execute('select distinct mall_id from detail_daily where mall_id>0')}!={mid}:
            raise ValueError('店铺身份不符')
        with closing(sqlite3.connect((folder/'pdd.db').resolve().as_uri()+'?mode=ro',uri=True)) as source:
            return build(db,mid,label,verified_promotion_days(source,mid))


def build(db,mid,label,official):
    today=dt.datetime.now(TZ).date()
    start=today-dt.timedelta(days=89)
    span=dates(start,today)
    lo,hi=span[0],span[-1]
    def query(sql):
        return db.execute(sql,(mid,))
    def rows(table):
        return query('select * from '+table+' where mid=?')
    result=dict(shop=label,first=lo,last=hi,tables={},warnings=[])
    def table(key,title,fields):
        result['tables'][key]=dict(title=title,fields=fields.split(),rows=[])
        return result['tables'][key]['rows']
    daily=table('daily','逐日核验','日期 核验结果 订单行数 退款单数 资金笔数 推广账户支出¥ 推广报表¥ 支出差额¥ 店铺UV 店铺PV')
    cash=table('cash','资金流水','入账日期 时间 订单号 分类 金额¥ 原始类型 业务项目 业务描述 流水号 核验 原扣款候选流水号')
    orders=table('orders','订单与结算','成交日 订单号 商品ID SKU 件数 商品总价¥ 用户实付¥ 平台优惠¥ 商家实收¥ 订单状态 结算核对')
    receipts=table('receipts','分笔回款','入账日 订单号 成交日 项目 金额¥ 流水号 本单累计回款¥ 官方实收¥ 差额¥')
    returns=table('returns','退款与售后','归档日 售后编号 订单号 SKU 商品件数 售后金额¥ 退款扣账¥ 退券扣账¥ 平台承担¥ 类型 状态 售后原因 同单售后数 部分退款 核验 申请日 完成日 售后退券原值¥ SKU依据 跨日扣账候选日 候选流水号')
    ads=table('ads','推广核验','日期 账户总消耗¥ 现金实际消耗¥ 返款退款及冲正净额¥ 商品推广报表¥ 账户减报表¥ 核验')
    adjustments=table('adjustments','推广返款','日期 时间 类别 资金类型 金额¥ 摘要')
    trade=table('trade','交易与流量','日期 支付金额¥ 支付单数 支付买家数 转化率原值 日报成功退款¥ 日报退款单数 店铺UV 店铺PV 售后成功金额¥ 退款订单数')
    products=table('products','商品汇总','日期 商品ID 销售件数 退款涉及件数 售后金额¥ 核验')
    goods=table('goods','SKU 汇总','日期 商品ID SKU 销售件数 退款涉及件数 售后金额¥ 核验')
    traffic=table('traffic','商品流量','日期 商品ID 商品UV 商品PV 平台支付件数 订单成交件数 差异')
    changes=table('changes','订单变化','发现日期 订单号 之前状态 最新状态')
    scopes=coverage(db,mid)
    def complete(k,d):
        return d in scopes[k] and scopes[k][d][:10]>d
    sources={r['source']:r for r in rows('source_state')}
    result['warnings']=[r['msg'] for r in sources.values() if r['status']!='ok']
    result['stamps']={s:max(v.values(),default=None) for s,v in scopes.items()}
    result['coverage']={s:sum(complete(s,d) for d in span) for s in scopes}
    account=ad_days(db,mid)
    result['coverage']['ad_account']=sum(bool(account.get(d,{}).get('settled')) for d in span)
    product_spend=Counter()
    for d,v in query('select date,spend_yuan from detail_promotion where mall_id=?'):
        if d in official and yuan(v) is not None:product_spend[d]+=yuan(v)
    for r in rows('ad_flow'):
        if r['category'] in ('推广消耗','充值','红包发放') or r['day']<lo:continue
        adjustments.append([r['day'],r['happened'][11:],r['category'],r['fund'],r['amount'],r['summary']])
    parts=defaultdict(list)
    missing=defaultdict(list)
    order_count=Counter();order_lines=Counter();q=Counter();saleqty=Counter()
    for r in rows('parts'):
        parts[r['sn']].append(r)
        d=r['day']
        if d and lo<=d<=hi:
            q[d,r['gid'],r['sku']]+=r['qty']
            saleqty[d,r['gid']]+=r['qty']
            order_lines[d]+=1
    refunds=defaultdict(list)
    by_day_order=defaultdict(list)
    by_sn=defaultdict(list)
    bill_count=Counter()
    cross_day=defaultdict(list)
    for r in rows('bills'):
        d,sn=r['day'],r['sn']
        if not lo<=d<=hi:continue
        bill_count[d]+=1
        cat=category(r['kind'],r['detail'],r['description'] or '')
        by_day_order[d,sn].append((cat,r['amount']))
        if sn and cat in ('订单回款','优惠券补贴'):by_sn[sn].append((d,cat,r['amount'],r['bid']))
        if cat=='订单退款' and sn:cross_day[sn,-r['amount']].append((d,r['bid']))
        if cat=='非经营划转':continue
        if cat=='未分类':missing[d].append('资金未分类')
        when=json.loads(r['meta']).get('createdAt')
        t=dt.datetime.fromtimestamp(when/1000 if when>10**12 else when,TZ).strftime('%H:%M:%S') if when else None
        note='来源缺订单号' if not sn else '可关联' if sn in parts else '订单不在当前报表'
        cash.append([d,t,sn or None,cat,r['amount'],r['kind'],r['detail'],r['description'],r['bid'],note])
    debits=defaultdict(list)
    for entry in cash:
        if entry[2] and entry[4]<0 and entry[5]=='扣款':
            debits[entry[2],-entry[4]].append(entry)
    for entry in cash:
        linked=None
        if entry[3]=='申诉补回':
            candidates=[x for x in debits[entry[2],entry[4]] if (x[0],x[1] or '')<=(entry[0],entry[1] or '')]
            if len(candidates)==1:
                linked=candidates[0][8]
                entry[9]='同单等额扣款，关联待确认'
            else:entry[9]='未唯一对应原扣款'
        entry.append(linked)
    for sn,lines in parts.items():
        r=lines[0];d=r['day']
        if d and lo<=d<=hi:
            order_count[d]+=1
            if len(lines)>1:missing[d].append('多行金额待核')
        paid=sum(x[2] for x in by_sn[sn]) if by_sn[sn] else None
        note='待回款核对' if paid is None else '一致' if paid==r['received'] else '入账差异'
        if len(lines)>1:note='多行原值，勿重复汇总'
        for x in lines:
            if (d and d<lo) or (not d and x['checked'][:10]<lo):continue
            orders.append([d,sn,x['gid'],x['sku'],x['qty'],x['total'],x['paid'],x['platform'],x['received'],x['status'],note])
    for sn,entries in by_sn.items():
        if not entries:continue
        r=parts[sn][0] if len(parts[sn])==1 else None
        received=r['received'] if r else None
        total=sum(x[2] for x in entries)
        for d,cat,amount,bid in entries:
            receipts.append([d,sn,r['day'] if r else None,cat,amount,bid,total,received,total-received if received is not None else None])
    for r in rows('changes'):
        if r['checked'][:10]>=lo:changes.append([r['checked'][:10],r['sn'],r['previous'],r['current']])
    cases=list(rows('cases'))
    history=defaultdict(list)
    for item in query('select sn,goods_id as gid,sku,spec,qty,day from mainshop.p_sale where mid=? and day is not null'):
        if item['sn'] not in parts and item['sku'] and item['gid'] and item['day']<lo:
            history[item['sn']].append(item)
    refs=Counter(r['sn'] for r in cases)
    same=Counter((r['day'],r['sn']) for r in cases if r['day'])
    refunded=Counter();refund_amount=Counter();refqty=Counter();unknown_qty=set()
    uncertain=set()
    for r in cases:
        sn,d=r['sn'],r['day']
        if (d or r['opened'])<lo:continue
        candidates=parts.get(sn) or history[sn]
        matches=[p for p in candidates if p['spec']==r['spec'] and p['sku'] and r['spec']]
        line=matches[0] if len(matches)==1 else None
        debit,v,reason=split_refund(r,by_day_order[d,sn],same[d,sn]==1,complete('bills',d))
        partial='待核'
        if line and len(parts[sn])==1 and line['paid'] and r['amount'] is not None and d:
            partial='低于实付，待核' if r['amount']<line['paid'] else '与实付相同' if r['amount']==line['paid'] else '高于实付，待核'
        if d:
            refunds[d].append((sn,r['amount'],debit))
            if not line:
                missing[d].append('退款 SKU 待核')
                uncertain.add(d)
            else:
                key=(d,line['gid'],line['sku'])
                refund_amount[key]+=r['amount']
                if type(r['qty']) is int and 0<r['qty']<=line['qty']:refqty[key]+=r['qty']
                else:unknown_qty.add(key)
        possible=cross_day[sn,r['amount']]
        candidate=(None,None)
        if d and debit is None and refs[sn]==1 and len(possible)==1 and possible[0][0]!=d:
            candidate=possible[0]
            reason+='，有同单等额跨日扣账'
        returns.append([d or r['opened'],r['ref'],sn,line['sku'] if line else None,r['qty'],r['amount'],debit,v,None,r['kind'],r['status'],r['reason'],refs[sn],partial,reason,r['opened'],d,r['coupon'],'待核' if not line else '历史订单' if sn in history else '本期订单',*candidate])
    raw_ref={d:json.loads(v) for d,v in query('select state_date,payload from detail_daily where mall_id=?')}
    summary=defaultdict(list)
    for d,gid,sku in sorted(set(q)|set(refund_amount)):
        s=(d,gid,sku)
        qty=q.get(s,0 if complete('orders',d) else None)
        zero=0 if complete('refunds',d) and d not in uncertain and count(
            raw_ref.get(d,{}).get('sucRfOrdrCnt1d'))==len({x[0] for x in refunds[d]}) else None
        rc=refqty.get(s,zero)
        if s in unknown_qty:rc=None
        goods.append([d,gid,sku,qty,rc,refund_amount.get(s,zero),
                      '售后商品件数待核' if s in unknown_qty else '按成交日和退款完成日分别汇总'])
        if d in uncertain:goods[-1][-1]='当日有无法匹配的售后，仅列已匹配记录'
        summary[d,gid].append(goods[-1])
    for (d,gid),lines in summary.items():
        values=[sum(x[i] for x in lines) if all(x[i] is not None for x in lines) else None for i in (3,4,5)]
        products.append([d,gid,*values,'当日有未匹配售后' if d in uncertain else '部分数据待核' if None in values else '已匹配记录汇总'])
    shopflow={}
    good_traffic={d for (d,) in query("select day from source_days where mid=? and source='traffic' and status='complete'")}
    for r in rows('traffic'):
        d,gid=r['day'],r['gid']
        if d<lo:continue
        if not gid:
            shopflow[d]=(r['uv'],r['pv'])
        else:
            sold=saleqty.get((d,gid),0 if complete('orders',d) else None)
            diff=sold-r['sold'] if sold is not None and r['sold'] is not None else None
            traffic.append([d,gid,r['uv'],r['pv'],r['sold'],sold,diff])
            if diff:missing[d].append('商品销量有差异')
    day_ok={d for (d,) in query("""select day from mainshop.detail_coverage where mall_id=? and kind='daily'
        and status='complete' and row_count=1 and date(updated_at,'+8 hours')>day""")}
    raw=raw_ref
    for d in reversed(span):
        a=account.get(d)
        final=a and a['settled']
        debit=a['spend'] if final and not a['unknown'] else None
        verified=d in official and dt.datetime.fromisoformat(official[d]).astimezone(TZ).date().isoformat()>d
        promo=product_spend[d] if verified else None
        diff=debit-promo if debit is not None and promo is not None else None
        if not final:note='账户未结或待补采'
        elif a['unknown']:note='账户有未分类流水'
        elif promo is None:note='仅账户已核验'
        elif diff:note='推广范围或金额有差异'
        else:note='金额相符'
        if diff!=0:missing[d].append(note)
        if d==hi:missing[d].append('当日未结')
        ads.append([d,debit,a['cash'] if final else None,a['credit'] if final else None,promo,diff,note])
        flow=shopflow.get(d,(None,None))
        if None in flow or d not in good_traffic:missing[d].append('店铺流量待补')
        day=raw.get(d,{})
        paid=count(day.get('payOrdrCnt'))
        rf=yuan(day.get('sucRfOrdrAmt1d'))
        rc=count(day.get('sucRfOrdrCnt1d'))
        values=[yuan(day.get('payOrdrAmt')),paid,count(day.get('payOrdrUsrCnt')),day.get('payUvRto'),rf,rc]
        seen=len({x[0] for x in refunds[d]})
        amount=sum(x[1] for x in refunds[d]) if seen else (0 if rc==0 and rf==0 and complete('refunds',d) else None)
        trade.append([d,*values,*flow,amount,seen if amount is not None else None])
        if None in values:missing[d].append('日报缺'+ '、'.join(k for k,v in zip(('支付额','订单数','买家数','转化率','退款额','退款单数'),values) if v is None))
        elif d not in day_ok:missing[d].append('日报快照未核实')
        for k,name in [('orders','订单'),('refunds','售后申请'),('bills','资金')]:
            if not complete(k,d):missing[d].append(name+'未结或待补')
        if complete('orders',d) and paid is not None and paid!=order_count[d]:missing[d].append(f'订单差 {order_count[d]-paid:+d} 单')
        refcount=len({x[0] for x in refunds[d]})
        if complete('refunds',d) and rc is not None and rc!=refcount:missing[d].append(f'退款差 {refcount-rc:+d} 单')
        known=sum(x[2] if x[2] is not None else x[1] for x in refunds[d])
        if complete('refunds',d) and rf is not None and known!=rf:missing[d].append('退款差 %+.2f 元'%((known-rf)/100))
        if any(x[2] is None for x in refunds[d]):missing[d].append('退款扣账待核')
        issues=list(dict.fromkeys(missing[d]))
        daily.append([d,'；'.join(issues) if issues else '核心核验通过',
                      order_lines[d] if complete('orders',d) or order_lines[d] else None,
                      refcount if amount is not None else None,
                      bill_count[d] if complete('bills',d) else None,debit,promo,diff,*flow])
    result['coverage']['traffic']=sum(d in good_traffic and None not in shopflow.get(d,(None,None)) for d in span)
    return result
