"""Matched event cohorts, separate from the financial ledger. No order identifiers returned."""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime
from fractions import Fraction
import json
import sqlite3

from business_ledger import TZ, verified_days
from decisions import DAY, cash, delta, rate


def stamp(value):
    if isinstance(value,str) and not value.isdigit():
        dt=datetime.fromisoformat(value)
        return dt.astimezone(TZ) if dt.tzinfo else dt.replace(tzinfo=TZ)
    number=int(value)
    return datetime.fromtimestamp(number/(1000 if number>=10**12 else 1),TZ)


def evidence(folder,mid,first,last,today):
    result=dict(trades={},requests=defaultdict(list),bills=defaultdict(list),refundDays=set(),billDays=set())
    def read(key):
        return sqlite3.connect((folder/key).resolve().as_uri()+'?mode=ro',uri=True,timeout=2)
    with closing(read('collection.db')) as db:
        for source,key in (('refunds','refundDays'),('bills','billDays')):
            result[key]={date.fromisoformat(d) for d,t in verified_days(db,mid,source).items()
                         if t and d<t[:10] and d<today}
        for sn,day,v,kind,detail in db.execute(
            """select sn,day,amount,kind,detail from bills where mid=? and day>=? and day<?
               and kind in ('交易收入','优惠券结算','退款')""",(mid,first,today)):
            result['bills'][sn].append((date.fromisoformat(day),v,kind,detail))
    with closing(read('pdd.db')) as db:
        for sn,t,sku,qty,v,status in db.execute(
            'select sn,trade_time,sku,qty,income,status from p_sale where mid=? and day between ? and ?',
            (mid,first,last)):
            try:
                result['trades'][sn]=(stamp(t),str(sku),qty,v,status)
            except (TypeError,ValueError,OverflowError,OSError):
                continue
        for raw, in db.execute("select data from profit_source where shop=? and kind='refunds'",(mid,)):
            try:
                obj=json.loads(raw)
                if str(obj.get('afterSalesTitle','')).split('，')[-1].strip()=='退款成功':
                    result['requests'][obj['orderSn']].append((stamp(obj['createdAt']),stamp(obj['closeTime'])))
            except (ValueError,TypeError,LookupError,OverflowError,AttributeError,OSError):
                continue
    return result


def windows(days,length):
    return {d for d in days if all(d+i*DAY in days for i in range(1,length))}


def rapid(rows,source,validation=(),covered=None):
    # Exactly 21 x 24 hours can touch 22 different local calendar dates.
    mature=windows(source['refundDays'],22)
    covered={date.fromisoformat(d) for d in covered} if covered is not None else {
        date.fromisoformat(r[0]) for r in [*rows,*validation]}
    verified=covered & mature
    buckets=defaultdict(lambda:defaultdict(Counter))
    labels={}
    last=max((r[0] for r in rows),default='')
    first=min((r[0] for r in rows),default='')
    for r in [*rows,*validation]:
        if r[6]!=1 or any(type(r[i]) is not int for i in (8,9,10)):
            continue
        k=(r[2],r[3],r[8],r[9],r[10])
        d=date.fromisoformat(r[0])
        if d not in mature:
            continue
        labels[k]=str(r[5] or r[3])[:38]
        obs=buckets[k][d]
        sale=source['trades'].get(r[1])
        if not sale or sale[0].date()!=d or sale[1:]!=(r[3],r[6],r[10],r[12]):
            obs['unknown']+=1
            continue
        obs['n']+=1
        if r[12]=='未发货，退款成功':
            matches=source['requests'].get(r[1],[])
            if len(matches)!=1 or not sale[0]<=matches[0][0]<=matches[0][1]:
                obs['unknown']+=1
            elif matches[0][1]-sale[0]<=21*DAY:
                obs['refund']+=1
                if (matches[0][0]-sale[0]).total_seconds()<=300:
                    obs['fast']+=1
    tests=[]
    for key,daily in buckets.items():
        def block(start,n,daily=daily):
            return sum((daily.get(start+i*DAY,Counter()) for i in range(n)),Counter())
        for d in sorted(daily):
            if str(d-5*DAY)<first or str(d+DAY)>last:
                continue
            if not all(d+i*DAY in verified for i in range(-5,2)):
                continue
            a,b=block(d-5*DAY,5),block(d,2)
            if a['unknown'] or b['unknown'] or min(a['n'],b['n'])<50:
                continue
            if sum(day in daily for day in [d-5*DAY+i*DAY for i in range(7)])<5:
                continue
            diff=b['fast']/b['n']-a['fast']/a['n']
            tests.append((abs(diff),d,key,a,b,block(d+2*DAY,7),diff))
    if not tests:
        return None
    _,d,key,a,b,c,diff=max(tests,key=lambda x:x[0])
    def describe(g):
        return f'{g["fast"]}/{g["n"]}（{rate(g["fast"],g["n"])}）'
    follow='后续7天未完整覆盖，不能判断持续性。'
    if not c['unknown'] and c['n']>=50 and all(d+i*DAY in verified for i in range(2,9)):
        follow=f'另看 {d+2*DAY} 至 {d+8*DAY}，快速退款占比 '+describe(c)+'。'
    return dict(query=key[1],sample=f'{d-5*DAY} 至 {d+DAY} · {len(tests)} 个候选分界',
                fact=f'{labels[key]} 实付 {cash(key[2])}，以 {d} 为界，快速退款占比 {describe(a)} → {describe(b)}。',
                evidence=f'前5天与后2天发货前退款分别 {a["refund"]}、{b["refund"]} 笔，快速退款占成交单变化 {diff*100:+.2f} 个百分点。'
                         +follow+'选取差异最大的一组，可能有活动和渠道干扰，不折算损失。',
                status='关注' if abs(diff)>=.05 else '稳定')


def rounded(v):
    """Round a rational number of fen once, half away from zero."""
    if v<0:
        return -rounded(-v)
    return int(v+Fraction(1,2))


def bundles(rows,source,saving=None):
    mature=windows(source['billDays'],45)
    buckets=defaultdict(lambda:defaultdict(lambda:{1:[],2:[]}))
    labels={}
    excluded=Counter()
    for r in rows:
        if r[6] not in (1,2) or r[12] not in ('已收货','已发货','已发货，退款成功','已收货，退款成功'):
            continue
        d=date.fromisoformat(r[0])
        if d not in mature:
            continue
        key=(r[2],r[3])
        labels[key]=str(r[5] or r[3])[:38]
        sale=source['trades'].get(r[1])
        entries=[(v,k,t) for day,v,k,t in source['bills'].get(r[1],[]) if d<=day<d+45*DAY]
        if (not sale or sale[0].date()!=d or sale[1:]!=(r[3],r[6],r[10],r[12]) or not entries
                or any(type(e[0]) is not int for e in entries)
                or any(k=='优惠券结算' and t not in ('优惠券补贴','退款退优惠券') for _,k,t in entries)
                or sum(v for v,k,t in entries if k=='交易收入' or (k=='优惠券结算' and t=='优惠券补贴'))!=r[10]):
            excluded[key]+=1
            continue
        buckets[key][d][r[6]].append(sum(v for v,_,_ in entries))
    choices=[]
    for key,days in buckets.items():
        matched=[v for v in days.values() if v[1] and v[2]]
        n,m=(sum(len(v[i]) for v in matched) for i in (1,2))
        if len(matched)>=3 and min(n,m)>=20:
            choices.append((m,n,key,matched))
    if not choices:
        return None
    m,n,key,matched=max(choices,key=lambda a:a[:2])
    one=sum(sum(v[1]) for v in matched)
    two=sum(sum(v[2]) for v in matched)
    simple=Fraction(2*one,n)-Fraction(two,m)
    weighted=(sum(Fraction(2*sum(v[1])*len(v[2]),len(v[1])) for v in matched)-two)/m
    trial=''
    if saving is not None:
        x,y=[rounded((saving-v)*m) for v in (simple,weighted)]
        trial=f'假设每笔双件节约 {cash(saving)}，这 {m} 笔的两种静态差额为 {delta(x)}、{delta(y)}。'
        if x*y<=0:
            trial+='方向不稳，先抽查分包。'
    return dict(query=key[1],sample=f'{len(matched)} 个共同成交日 · 单件 {n} 笔 / 双件 {m} 笔',
                fact=f'{labels[key]}，两笔单件净回款减一笔双件为 {cash(rounded(simple))}，按双件日期加权为 {cash(rounded(weighted))}。',
                evidence=f'两组净回款 {cash(one)}、{cash(two)}。该规格另有 {excluded[key]} 笔未匹配剔除。'
                         +trial+'假设顾客原本会分开购买。未扣平台费、包装与物流，不能据此确认增量利润。',
                status='关注' if max(simple,weighted)>0 else '稳定',
                thresholds=[rounded(simple),rounded(weighted)],trial=trial)
