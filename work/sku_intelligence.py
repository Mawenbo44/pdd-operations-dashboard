"""Evidence-preserving product tracking. No cross-shop joins or network calls."""
from collections import defaultdict, Counter
from contextlib import closing
import datetime as dt
import hashlib
import json
from pathlib import Path
import sqlite3

import business_ledger as ledger
import buyer_samples
import competition
import ops_insights as insights
import ops_sourcing
import ops_reviews
import retail_feed
import sku_validation

DAY = dt.timedelta(days=1)


def _key(*parts):
    return hashlib.sha256(json.dumps(parts,ensure_ascii=False).encode()).hexdigest()[:32]


def _wholesale_history(folder,mid,today):
    if not (Path(folder)/'collection.db').is_file():
        return []
    result=[]
    with closing(ledger.connect(folder,True)) as db:
        if not db.execute("select 1 from sqlite_master where type='table' and name='supply_snapshot'").fetchone():
            return []
        for day,term,checked,raw in db.execute("""select day,term,checked,items from supply_snapshot
             where mid=? and day between ? and ? and checked<=? order by day""",
             (mid,str(today-89*DAY),str(today),ledger.stamp())):
            try:
                if checked!=competition._local_stamp(checked) or day!=checked[:10]:
                    continue
                result.extend(ops_sourcing._snapshot(json.loads(raw),term,checked))
            except (TypeError,ValueError,RecursionError):
                continue
    return result


def _lead_rows(snapshot):
    # Opportunity titles have no stable listing ID. Never stitch them into a false price history.
    return [dict(channel='opportunity',checked=snapshot['checked'],title=r['title'],sku='',
                 price=r['cents'],level='goods',heat=r['heat'],source='拼多多机会商品',
                 key=_key(snapshot['day'],snapshot['keyword'],r['title'],r['cents']))
            for r in snapshot['rows'] if r.get('related')]


def _track_id(row):
    channel=row['channel']
    if channel=='buyer':
        return _key(channel,row['key'],row['source'],row['sku'],row['priceBasis'],row['conditions'])
    if channel=='wholesale':
        # Only the selected variant, within the same public goods link, can share a price history.
        return _key(channel,row['url'],row['level'],row['sku'],row['title'])
    return _key(channel,row['key'],row['title'],row['level'],row.get('sku'),row.get('priceBasis'))


def _number(n):
    return type(n) is int and n>=0


def _price(row):
    value=row.get('price')
    if _number(value) and value>0 and row.get('priceMax') in (None,value):
        return value


def _points(rows):
    result=[]
    last=prior=None
    for row in sorted(rows,key=lambda r:r['checked']):
        day=dt.date.fromisoformat(row['checked'][:10])
        sales=row.get('goodsSales') if row['channel']=='wholesale' else row.get('sales')
        p=dict(day=str(day),price=_price(row),sales=sales if _number(sales) else None,
               heat=row.get('heat'),salesLower=row.get('salesLower') is True,delta=None,change=None)
        if row['channel']=='buyer':
            p.update(salesText=row['salesText'],salesUnit=row['salesUnit'],conditions=row['conditions'])
        if last and last['day']==str(day-DAY):
            if p['price'] is not None and last['price'] is not None:
                p['change']=p['price']-last['price']
            if (row.get('cumulative') is True and prior.get('cumulative') is True
                    and row.get('unitScope') in ('sku','goods') and row.get('unitScope')==prior.get('unitScope')
                    and row.get('salesUnit') and row['salesUnit']==prior.get('salesUnit')
                    and row.get('period') and row['period']==prior.get('period')
                    and row['channel']=='retail' and not (p['salesLower'] or last['salesLower'])
                    and p['sales'] is not None and last['sales'] is not None and p['sales']>=last['sales']):
                p['delta']=p['sales']-last['sales']
        result.append(p)
        last,prior=p,row
    return result


def _grade(row):
    # A single row found in a search is never proof that a listing has only one SKU.
    if row['channel']=='buyer':
        if row.get('salesLower') and row.get('salesText'):
            return 'S','标签属于该规格，统计期未披露。仅保留原单位和下限，不换算为订单数或日销量。'
        return 'D','当前选项没有可核的销量标签，不能视为零销量。'
    if row['channel']=='retail' and row.get('periodVerified') is True and row.get('period') and (
            row.get('salesUnit')=='件' and _number(row.get('sales')) and row.get('salesLower') is False):
        if row['level']=='sku' and row.get('sku') and row.get('unitScope')=='sku':
            return 'A','平台直接披露的本规格件数'
        if row.get('singleSkuEntirePeriod') is True and row.get('sku') and row.get('unitScope')=='goods':
            return 'B','整个统计期已核仅有一个规格，整款件数可归属该规格'
    if row['channel']=='opportunity':
        return 'D','商品热度，不是销量'
    return 'D','整款商品已售，不能分摊到各规格'


def _catalog(folder,mid,today):
    by_family=defaultdict(list)
    if not (Path(folder)/'pdd.db').is_file():
        return by_family
    stock=insights.decisions.stock_table(folder,mid)['rows']
    for o in insights._Facts({}, {}, today).catalog(stock):
        sig=insights._signature(o['title'],o['spec'])
        if sig['family']:
            by_family[sig['family']].append((o,sig))
    return by_family


def _match(row,by_family,today):
    sig=insights._signature(row['title'],row.get('sku') or '')
    choices=by_family.get(sig['family'])
    sample=insights._sample(row,today)
    if not choices or not sample:
        return dict(match='未找到本店同类规格',reason='仅供选品参考。',comparable=False,
                    ownPrice=None,ownTitle='',ownSpec='',perJin=insights._per_jin(row.get('price'),sig)
                    if row['channel']=='buyer' else None,ownPerJin=None)
    own,own_sig=max(choices,key=lambda c:insights._proximity(c[1],sig))
    match=insights._match(own,own_sig,sample,sig)
    eligible=bool(row['channel']=='retail' and match['comparable'] and
                  own['state']=='在售' and row.get('priceBasis')==own.get('priceBasis') and
                  row.get('conditionsVerified') is True and row['checked'][:10]==str(today))
    return dict(match=match['match'],reason=match['reason'],ownTitle=own['title'],ownSpec=own['spec'],
                ownPrice=own['price'],ownPerJin=match['perJin'],perJin=match['peerPerJin'],comparable=eligible)


def series(rows,today,by_family,latest):
    """Use one end-of-day reading per identity. Exclude duplicates and ambiguous daily readings."""
    buckets=defaultdict(dict)
    for row in rows:
        stamp=competition._local_stamp(row.get('checked'))
        if not stamp or not 0<=(today-insights._day(stamp)).days<90:
            continue
        key=_track_id(row)
        day=stamp[:10]
        old=buckets[key].get(day)
        if day in buckets[key] and old!=row:
            buckets[key][day]=None
        else:
            buckets[key][day]=row
    tracks,alerts=[],[]
    for key,by_day in buckets.items():
        window=[v for k,v in sorted(by_day.items()) if v is not None]
        if not window:
            continue
        row=window[-1]
        channel=row['channel']
        points=_points(window)
        p=points[-1]
        current=row['checked']==latest.get(channel) and p['day']==str(today)
        if channel=='buyer':
            current=bool(latest.get(channel) and p['day']==str(today))
        grade,basis=_grade(row)
        same=_match(row,by_family,today)
        change=p['change'] if current else None
        if not current:
            same['comparable']=False
            action='上次样本未在今天核实，不能据此判断下架或价格变化。'
        elif channel=='buyer':
            action='按选中规格核价。此为一个买家账号的单件拼单展示价，活动、人群和配送条件可能不同，不能据此直接跟价。'
        elif channel=='wholesale':
            action='询价前核对起订量、分装方式、含税运费和交期。批发报价不参与零售跟价。'
        elif channel=='opportunity':
            action='先核实零售链接与实际规格。同名线索不跨天合并，热度不能推算成交件数。'
        elif not same['comparable']:
            action='核对销售规格、拼单条件与优惠人群。当前不能确认同口径价格，先保持本店价格。'
        else:
            action='先核对本店保本标价与优惠后实收，再用单款小样观察转化和毛利。'
        t=dict(key=key,title=row['title'],sku=row.get('sku') or '',level=row['level'],channel=channel,
               source=row['source'],checked=row['checked'],url=row.get('url',''),grade=grade,basis=basis,
               price=row.get('price'),priceMax=row.get('priceMax'),sales=p['sales'],salesLower=p['salesLower'],
               salesUnit=row.get('salesUnit',''),period=row.get('period',''),heat=p['heat'],change=change,
               delta=p['delta'] if current else None,points=points,action=action,current=current,**same)
        if channel=='buyer':
            t.update(priceBasis=row['priceBasis'],conditions=row['conditions'],listPrice=row['listPrice'],
                     salesText=row['salesText'])
        tracks.append(t)
        if change:
            amount=abs(change)
            before=p['price']-change
            alerts.append(dict(key=key,title=t['title'],sku=t['sku'],kind=('批发' if channel=='wholesale' else '零售')+
                    ('涨价' if change>0 else '降价'),message=f'相邻两日展示价从 ¥{before/100:.2f} 到 ¥{p["price"]/100:.2f}，'
                    f'变化 ¥{amount/100:.2f}（{change/before:+.1%}）。',action=action))
    tracks.sort(key=lambda t:(not t['current'],-int(t['checked'][:10].replace('-','')),t['channel']!='buyer',t['grade']!='S',
                              not t['comparable'],not t['change'],t['level']!='sku',
                              t['match'] not in ('仅重量相近','相近批发规格'),t['key']))
    return tracks,alerts

def _notes(tracks,validation):
    available=[t for t in tracks if t['current']]
    same=[t for t in available if t['comparable']]
    buy=[t for t in available if t['channel']=='wholesale' and t['level']=='sku']
    selected=[t for t in available if t['channel']=='buyer']
    tips=[]
    if selected:
        above=[t for t in selected if _number(t['listPrice']) and t['price']>t['listPrice']]
        message=f'已切换核实 {len(selected)} 个规格，{len(above)} 个规格的单件拼单价高于搜索展示价。'
        if above:
            t=max(above,key=lambda x:x['price']-x['listPrice'])
            message+=f"例如{t['sku']}在搜索页显示 ¥{t['listPrice']/100:.2f}，选中后为 ¥{t['price']/100:.2f}。"
        tips.append(dict(title='先选规格再看价格',message=message,action='比较同规格的单件价格，另行核对多件折扣和账号优惠。'))
    if same:
        gaps=[t['ownPrice']-t['price'] for t in same]
        tips.append(dict(title='检查同规格售价',
                         message=f'{len(gaps)} 条可比展示价中，本店高于 {sum(d>0 for d in gaps)} 条。每款分别核对活动条件。',
                         action='只对核实毛利后仍有让利空间的规格做小流量测试。'))
    else:
        tips.append(dict(title='暂缓跟价',
            message=f'当前有 {len(buy)} 条规格批发报价，尚无同条件的零售规格价格。最低价可能来自小包装。',
            action='按净含量筛选相近商品，核对包装、产地和券后条件。先在商品制作页核算保本价。'))
    if buy:
        aligned=sum(t['match']=='相近批发规格' for t in buy)
        near=sum(t['match']=='仅重量相近' for t in buy)
        tips.append(dict(title='采购复核',message=f'有 {aligned} 条相近批发规格，另有 {near} 条仅重量相近。',
             action='同品优先核对运费、交期与阶梯起订量，再比较含运成本。' if aligned else
                    '重量相同仍需核实等级和拆包费用，暂不替换已核采购价。'))
    pair=validation.get('headToHead',{})
    if pair.get('units'):
        tips.append(dict(title='同款同周的事后对照',message=(
            f"共 {pair['productWindows']} 个商品周、{pair['units']} 件成交、{pair['reviewCount']} 条评价。"
            f"历史份额误差 {pair['historyWape']:.2%}，评价占比误差 {pair['reviewWape']:.2%}，"
            f"均分误差 {pair['baselineWape']:.2%}。"),
            action='误差越小越好。只取两种方法都有样本的商品周。评价可能晚于成交，不用于推算同行销量。'))
    else:
        tips.append(dict(title='暂不输出同行销量估计',
                message='尚无历史多规格成交、验证周多规格成交和关联评价同时具备的商品周。',
                action='保留缺失项。单个规格获评不代表其他规格没有销量。'))
    return tips


def build(folder,mid):
    import launch_monitor
    if type(mid)!=int or mid<=0:
        raise ValueError('店铺身份无效')
    today=dt.datetime.now(ledger.TZ).date()
    folder=Path(folder)
    validation=sku_validation.validate(folder,mid,ops_reviews.read(folder,mid),today)
    catalog=_catalog(folder,mid,today)
    retail=retail_feed.read(folder,mid)
    buyer=buyer_samples.read(folder,mid)
    wholesale=ops_sourcing.read(folder,mid)
    leads=competition.read(folder,mid,str(today-6*DAY),str(today))
    sources=[]
    latest={}
    for name,channel,data,desc in (
            ('买家端选规格','buyer',buyer,'单账号逐项核验，展示观察时点的价格。'+launch_monitor.status(folder,mid)['message']),
            ('机会商品','opportunity',leads,'标题与热度仅作当日选品线索，无法确认跨日商品身份。'),
            ('批发采购','wholesale',wholesale,'按商品链接与规格跟踪批发价，整款已售不拆到 SKU。'),
            ('零售参考','retail',retail,retail['message'])):
        state=data['state']
        check=data['checked']
        if check and state=='ok' and (today-insights._day(check)).days>7:
            state='stale'
        latest[channel]=check if state=='ok' else None
        sources.append(dict(name=name,state=state,checked=check,message=desc,count=len(data['rows'])))
    feed=buyer['rows']+_wholesale_history(folder,mid,today)+_lead_rows(leads)+retail_feed.history(folder,mid)
    tracks,alerts=series(feed,today,catalog,latest)
    # Only expose current and recent identities. A missing search result is not evidence of delisting.
    gaps=list(validation['gaps'])
    if not any(len(t['points'])>1 for t in tracks):
        gaps.append('当前每个对象只有一个采集日。连续两日取得同一商品的同规格报价后才计算价格变化。')
    if len(tracks)>240:
        gaps.append(f'近 90 天共 {len(tracks)} 个追踪对象，本页优先列出今日样本及最近的 240 个对象。')
        tracks=tracks[:240]
    counts=Counter(t['channel'] for t in tracks)
    summary=dict(tracks=len(tracks),buyer=counts['buyer'],retail=counts['retail'],wholesale=counts['wholesale'],
                 opportunity=counts['opportunity'],alerts=len(alerts),
                 skuPrices=sum(t['level']=='sku' and _price(t) is not None for t in tracks),
                 dated=sum(t['grade'] in ('A','B') for t in tracks),
                 comparable=sum(t['comparable'] for t in tracks))
    return dict(asOf=str(today),validation=validation,sources=sources,summary=summary,
                tracks=tracks,alerts=alerts,advice=_notes(tracks,validation),gaps=gaps)


def assistant_note(folder,mid):
    """Use aggregate facts only. Do not send prices, seller, product, order or review identifiers."""
    snap=ops_sourcing.read(folder,mid)
    date=snap.get('checked')
    message='本店最新采集的批发规格价与机会商品热度都不能作为零售成交价或规格销量。'
    if date and snap.get('state')=='ok':
        n=sum(r['level']=='sku' for r in snap['rows'])
        message+=f"截至 {date[:10]}，有 {n} 条批发规格价，按整款展示的已售数不能重复累加。"
    buyer=buyer_samples.read(folder,mid)
    if buyer['state']=='ok':
        selected=[v for v in buyer['rows'] if v['checked'][:10]==buyer['checked'][:10]]
        message+=f"买家端今日核验 {len(selected)} 个规格，其中 {sum(_number(v['listPrice']) and v['price']>v['listPrice'] for v in selected)} 个单件拼单价高于搜索展示价。"
        message+='单账号优惠不可外推，规格已拼下限和统计期不明的数量不能当作日销量。'
    return message+'跟价前要核对同一规格的买家拼单价、优惠和配送条件，用本店保本标价限制降价幅度。'
