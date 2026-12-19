"""One-store launch scenarios. Deterministic integer-fen maths, no writes or platform calls."""
from collections import defaultdict
from contextlib import closing
import datetime as dt
from decimal import Decimal
import json
from pathlib import Path
import re
import sqlite3

import buyer_samples
import competition
import ops_insights as evidence
import ops_product as product
import ops_sourcing
from decisions import cash

BPS = product.BPS
UNITS = {'斤':500, '公斤':1000, '件':1}
SIZE_VERSION = 2
PRICE_VERSION = 2
LABELS = dict(shipping='运费', pack='包装费', risk='售后及其他预留', feeBps='平台费率', promo='商家优惠')
# Different test sizes and fractions of available headroom are planning constraints, never forecasts.
MODES = (
    ('steady', '稳健盈利', 2, 25, 3, '优先本店有成交的规格，少量验证，保留更多单笔余量。'),
    ('balanced', '均衡增长', 3, 50, 6, '优先覆盖本店主力规格和买家端有报价的规格，分开看各自转化。'),
    ('test', '市场测试', 4, 70, 4, '优先验证有买家样本但本店证据较少的规格，固定入口，每次只改一项。'),
)
ceil = product._ceil


def _clean(raw):
    keys={'name','cost','unit','goalType','goal','daily','specs','ad',*LABELS}
    if not isinstance(raw,dict) or raw.keys()-keys:
        raise ValueError('请核对上新参数')
    name=product._text(raw.get('name'),100,True)
    unit=raw.get('unit','斤')
    kind=raw.get('goalType','amount')
    if not isinstance(unit,str) or unit not in UNITS or kind not in ('amount','rate'):
        raise ValueError('请选择采购单位和利润目标口径')
    if raw.get('cost') is None or raw.get('goal') is None:
        raise ValueError('请填写采购成本和期望利润')
    cost=product._int(raw['cost'],'采购成本',1)
    goal=product._int(raw['goal'],'期望利润',0,9999 if kind=='rate' else product.MAX_FEN)
    out=dict(name=name,cost=cost,unit=unit,goalType=kind,goal=goal)
    for k,label in dict(LABELS,ad='单笔推广费',daily='每日预算').items():
        out[k]=product._int(raw.get(k),label,0,9999 if k=='feeBps' else product.MAX_FEN)
    if kind=='rate' and out['feeBps'] is not None and goal+out['feeBps']>=BPS:
        raise ValueError('平台费率与目标利润率之和必须低于 100%')
    specs=raw.get('specs')
    if specs is None:
        specs=[]
    if (not isinstance(specs,list) or len(specs)>8 or any(type(n) is not int or not 1<=n<=10000
            for n in specs) or len(set(specs))!=len(specs)):
        raise ValueError('请填写最多 8 个不重复的正整数规格，每项不超过 10000')
    out['specs']=sorted(specs)
    return out


def _qty(sig,unit):
    if sig['ambiguous']:
        return None
    if unit=='件':
        if sig['unit']!='件':
            return None
        amount=sig['count']
    else:
        grams=sig['grams']
        if not grams or grams!=int(grams):
            return None
        # Quantities are serialized as JSON numbers. Prices always use the
        # exact gram count, never multiplication with a binary floating point.
        amount=Decimal(grams)/UNITS[unit]
    if not amount or not 0<amount<=10000:
        return None
    return int(amount) if amount==int(amount) else float(amount)


def _fixed_quantity(p):
    """An explicit weight is a constraint, even when no local SKU matches."""
    name=evidence._text(p['name'])
    if re.search(r'[零〇一二两三四五六七八九十百半](?:公斤|千克|斤|克|'+evidence.PACK+')',name):
        raise ValueError('请用阿拉伯数字和计量单位标注品名中的净重或件数')
    grams,count,unit,ambiguous=evidence._size(name)
    if not (evidence.WEIGHT.search(name) or evidence.COUNT.search(name) or
            re.search(r'\d(?:公斤|千克|kg|斤|克|g)',name)):
        return None
    if ambiguous:
        raise ValueError('商品名称中的规格不明确，请只保留一个净重或使用明确的组合装乘数')
    # Do not silently drop a second quantity in an unsupported packing unit.
    remainder=evidence.WEIGHT.sub('净重',name)
    remainder=evidence.COUNT.sub('包装',evidence.SPLIT.sub('包装',remainder))
    remainder=re.sub(r'(?:[x×*]\d+|\d+[x×*])','',remainder)
    if re.search(r'\d',remainder):
        raise ValueError('品名中还有无法核实的数量，请单独标明整份净重或件数')
    fixed=_qty(dict(grams=grams,count=count,unit=unit,ambiguous=False),p['unit'])
    if not fixed:
        raise ValueError('品名规格无法按当前采购单位精确换算，请核对整克净重或件数与采购单位')
    return fixed


def _purchase(unit,qty,cost):
    """Round the total purchase cost up once per pack, to a whole fen."""
    scale=UNITS[unit]
    measured=Decimal(str(qty))*scale
    if measured!=int(measured) or not 0<measured<=10000*scale:
        raise ValueError('请核对商品净重与采购单位')
    return ceil(int(measured)*cost,scale)


def _median(values):
    # Round the midpoint of the two middle display prices up to a whole fen.
    if not values:
        return None
    prices=sorted(values)
    n=len(prices)
    return ceil(prices[(n-1)//2]+prices[n//2],2)


def _latest_feedback(memory,known,today):
    latest={}
    for event in memory or []:
        if not isinstance(event,dict):
            continue
        gid=str(event.get('goodsId') or '')
        checked=event.get('checked')
        day=evidence._day(checked)
        if (gid in known and isinstance(checked,str) and day and day<=today and
                event.get('verdict') in ('keep','adjust','stop') and
                checked>latest.get(gid,{}).get('checked','')):
            latest[gid]=event
    return {gid:r['verdict'] for gid,r in latest.items()}


def _plain_name(text):
    """Remove explicit sizes, retaining model digits, colours and qualifiers."""
    # Preserve a space between a model number and a following weight
    # until the latter has been identified (e.g. "A12 500g").
    import unicodedata
    value=unicodedata.normalize('NFKC',str(text or '')).lower()
    for size in (evidence.WEIGHT,evidence.COUNT):
        value=size.sub('',value)
    return evidence._text(re.sub(r'\(\s*\)|【\s*】|\[\s*\]','',value))


def _same_unlisted(name,title,spec,unit):
    # A contained noun ("花瓶" in "花瓶清洁刷") is not product identity.
    # Do not generalize model numbers, pack types, gifts or arbitrary SKU text.
    if not name or _plain_name(title)!=name:return False
    if not spec:return True
    variant=_plain_name(spec)
    if variant not in ('','装',name):return False
    title_sig=evidence._signature(title,'')
    spec_sig=evidence._signature('',spec)
    if title_sig['ambiguous'] or spec_sig['ambiguous']:return False
    if (title_sig['grams'] or title_sig['count']) and (spec_sig['grams'] or spec_sig['count']):
        qty=_qty(spec_sig,unit)
        if qty is None or qty!=_qty(title_sig,unit):return False
    return True


def _matcher(p):
    """Use the same identity rules for retail, buyer samples and photos."""
    sig=evidence._signature(p['name'],'')
    known_family=sig['family'] in competition.FAMILIES
    family=sig['family'] if known_family else _plain_name(p['name'])
    def related(title,spec=''):
        if known_family:
            return (competition.related(evidence._text(title),family)
                    and sig['attrs']<=evidence._signature(title,spec)['attrs'])
        return _same_unlisted(family,title,spec,p['unit'])
    return family,known_family,related


def _observations(folder,mid,today,p,memory):
    stock,info,tables,gaps=evidence._read(folder,mid)
    facts=evidence._Facts(info,tables,today)
    family,known_family,related=_matcher(p)
    if not known_family:
        gaps.append('该品类没有预设同类词。只采用去除明确数量后品名一致、规格相容的样本，未确认同款的价格不参与中位价。')
    explicit=_fixed_quantity(p)
    own=[v for v in facts.catalog(stock) if related(v['title'],v['spec'])]
    if any(v['specConflict'] for v in own):
        gaps.append('部分历史成交规格缺失或与当前目录不同，未计入当前规格销量和付费推荐。')
    known={r['goodsId'] for r in own}
    verdicts=_latest_feedback(memory,known,today)
    offers=defaultdict(lambda:dict(own=[],buyer=[],sold=0,seen=False,stopped=0,adEvidence=False,
                                   single=[],goods=set(),local=[]))
    # Test-spend guidance requires a verified own-store sale of the proposed
    # SKU plus attributable, net positive ad results for the same listing.
    days=set(facts.recent)
    net_by_goods=defaultdict(int)
    incomplete=set()
    for row in tables.get('adproducts',{}).get('rows',[]):
        if row[0] not in days:
            continue
        gid=str(row[1])
        if (len(row)<=6 or not evidence._number(row[6]) or
                not evidence._number(row[5]) or row[6]>row[5] or
                (len(row)>8 and row[6] and not (evidence._number(row[8]) and row[8]))):
            incomplete.add(gid)
        elif row[4]:
            net_by_goods[gid]+=row[6]
    eligible=set()
    if str(today-evidence.DAY) in days and days<=facts.spend.keys():
        for gid in (net_by_goods.keys() & known) - incomplete:
            metrics=facts.measure(gid,dt.date.fromisoformat(min(days)),len(days))
            # Use the listing's verified gross margin as a screening
            # assumption only. Organic sales alone must not cover ad spend.
            gross,spend,income=metrics['gross'],metrics['spend'],metrics['income']
            if (income and gross is not None and gross>spend>0 and
                    min(income,net_by_goods[gid])*min(gross,income)//income > spend):
                eligible.add(gid)
    singles={(str(r[1]),str(r[2])):r[7] for r in stock}
    local=[]
    for r in own:
        here=evidence._signature(r['title'],r['spec'])
        n=_qty(here,p['unit'])
        gid=r['goodsId']
        price=r['price']
        local.append(dict(goodsId=gid,title=r['title'],sku=r['spec'],units=r['skuUnits'],
                          price=price,priceBasis=r['priceBasis'],checked=r['checked'],
                          state=r['state'],quantity=n,feedback=verdicts.get(gid)))
        active=r['fresh'] and r['state']=='在售' and bool(r['stock'])
        if not n or not (active or r['skuUnits']):
            continue
        obs=offers[n]
        if verdicts.get(gid)=='stop':
            obs['stopped']+=1
            continue
        obs['goods'].add(gid)
        if r['skuUnits'] is not None:
            obs['sold']+=r['skuUnits']
            obs['seen']=True
        if not active:
            continue
        if r['priceBasis']=='拼团展示价' and evidence._number(price) and price:
            obs['own'].append(price)
            if gid in eligible and r['skuUnits']:
                obs['adEvidence']=True
        single=singles.get((gid,r['sku']))
        if evidence._number(single) and single:
            obs['single'].append(single)
        obs['local'].append(r['sku'])

    samples=[]
    buyer=buyer_samples.read(folder,mid)
    distinct=set()
    for row in buyer['rows']:
        key=(row['key'],row['sku'])
        if row['key'] in known or key in distinct or not related(row['title'],row['sku']):
            continue
        distinct.add(key)
        here=evidence._signature(row['title'],row['sku'])
        n=_qty(here,p['unit'])
        fresh=buyer['state']=='ok' and row['checked'][:10]==str(today)
        samples.append(dict(title=row['title'],sku=row['sku'],channel='buyer',source=row['source'],
                            price=row['price'],listPrice=row['listPrice'],checked=row['checked'],
                            perJin=evidence._per_jin(row['price'],here),quantity=n,salesText=row['salesText'],
                            url=row['url'],current=fresh,conditions=row['conditions'] if fresh else
                            '历史参考，今日未复核。'+row['conditions']))
        if n and fresh:
            offers[n]['buyer'].append(row['price'])
    if not any(s['current'] for s in samples):
        gaps.append('今天没有本品可核的买家端规格价，不能确定竞品当前售价。')
    else:
        gaps.append('买家端报价仅覆盖观察账号，优惠、等级和包装仍需核对。已拼下限不参与销量排名。')

    start=str(today-6*evidence.DAY)
    leads=competition.read(folder,mid,start,str(today))
    clues=[v for v in leads['rows'] if v['related'] and related(v['title'])] if (
        leads['state']=='ok' and start<=(leads.get('day') or '')<=str(today)) else []
    supply=ops_sourcing.read(folder,mid)
    wholesale=[v for v in supply['rows'] if v['level']=='sku' and related(v['title'])] if supply['state']=='ok' else []
    if not local:
        gaps.append('本店没有该品类的规格样本。')
    if not facts.recent:
        gaps.append('近 30 天内没有连续已核成交明细，无法按实际成交件数排序。')
    if 'stop' in verdicts.values():
        gaps.append('已排除本店最近复盘为停止的商品，不沿用其成交表现或售价。')
    interval=(min(facts.recent)+' 至 '+max(facts.recent)) if facts.recent else '无可核区间'
    note=(f'本店同类规格 {len(local)} 个，成交件数按{interval}的已核明细汇总。'
          f'买家端 {len(samples)} 条规格样本，另有 {len(clues)} 条机会线索和 {len(wholesale)} 条批发规格报价，'
          '后两类不参与零售定价。')
    local.sort(key=lambda v:(-(v.get('units') or 0),v['state']!='在售'))
    market=dict(note=note,own=local[:16],samples=samples[:16],gaps=gaps,
                wholesaleCount=len(wholesale),opportunityCount=len(clues),buyerCount=len(samples),
                ownCount=len(local),days=len(facts.recent),family=family)
    if explicit and p['specs'] and p['specs']!=[explicit]:
        raise ValueError('商品名称含固定规格，请移除名称中的数量或仅选择该规格')
    if p['specs']:
        candidates=p['specs']
    elif explicit:
        candidates=[explicit]
    else:
        candidates=[n for n,o in offers.items() if o['goods'] or o['buyer']]
        if not candidates:
            candidates=[1]
            gaps.append('没有可换算成采购单位的规格，暂按 1 个采购单位试算，请按实物调整。')
    return market,{n:offers[n] for n in candidates}


def _rates(folder,mid,today,offers):
    """Read only individually confirmed freight and package components as planning references."""
    path=folder/'pdd.db'
    wanted={str(k) for o in offers.values() for k in o['local']}
    if not wanted or not path.is_file():
        return {}
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        tables={r[0] for r in db.execute("select name from sqlite_master where type='table'")}
        if not {'p_cost','p_cost_detail'}<=tables:
            return {}
        versions=db.execute("""select c.sku,c.cents,d.body from p_cost c
            left join p_cost_detail d on c.mid=d.mid and c.sku=d.sku and c.since=d.since
            where c.mid=? and c.since=(select max(z.since) from p_cost z
              where z.mid=c.mid and z.sku=c.sku and z.since<=?)""",(mid,str(today)))
        rates={}
        for sku,cents,raw in versions:
            if str(sku) not in wanted or not raw:
                continue
            try:
                rate=json.loads(raw)
                parts=rate['parts']
                if (set(parts)=={'purchase','pack','freight','labor','other'}
                        and all(evidence._number(v) for v in parts.values())
                        and rate['unit']==cents and sum(parts.values())==cents+rate['fixed']):
                    rates[str(sku)]=parts
            except (KeyError,TypeError,ValueError,RecursionError):
                continue
    return rates


def _floor(total,p):
    if p['goalType']=='amount':
        return product._floor_price(total+p['goal'],p['feeBps'],0)
    return product._floor_price(total,p['feeBps'],p['goal'])


def _suggest(p,mode,n,obs,rates):
    sku=f"{n}{p['unit']}"
    bits=[]
    if obs['seen']:
        bits.append(f"本店同数量已核成交 {obs['sold']} 件")
    own=_median(obs['own'])
    peer=_median(obs['buyer'])
    if own:
        bits.append('本店同数量在售拼团中位价 '+cash(own))
    if peer:
        bits.append(f"买家端同数量 {len(obs['buyer'])} 条，中位价 "+cash(peer)+
                    '，单账号人群价，等级、产地和包装与本店是否一致待核，不能直接跟价')
        if not obs['goods']:
            bits.append('尚无本店同规格在售或成交依据，请先确认能否分装、包装标识和快递计费重量')
    if obs['stopped']:
        bits.append('同数量曾有停止测试记录，先复核原因')
    if not bits:
        bits.append('暂无同数量的已核成交或有效拼团价，按候选包装试算')
    purchase=_purchase(p['unit'],n,p['cost'])
    raised=_purchase(p['unit'],n,p['cost']+10)-purchase
    if purchase>product.MAX_FEN:
        raise ValueError('单笔采购金额过大，请检查成本单位和规格')
    # A fractional procurement unit is stored as one whole consumer pack in
    # the existing integer-only stock and listing model.
    fractional=type(n) is float
    if fractional:
        bits.append(f"按 {sku} 核算整份采购成本 {cash(purchase)}，不足一分向上取整")
    form=dict(cost=purchase if fractional else p['cost'],units=1 if fractional else n,
              targetBps=p['goal'] if p['goalType']=='rate' else 0,
              ad=p['ad'],**{k:p[k] for k in LABELS})
    estimated=[]
    for key,field in (('shipping','freight'),('pack','pack')):
        if form[key] is None:
            estimates=[rates[str(s)][field] for s in obs['local'] if str(s) in rates]
            if estimates:
                form[key]=_median(estimates)
                estimated.append(key)
                bits.append(f"{LABELS[key]}暂用在售同数量成本分项中位值 {cash(form[key])}，需复核")
    missing=[LABELS[k] for k in LABELS if form[k] is None]
    fee,promo=form['feeBps'],form['promo']
    fixed=p['goal'] if p['goalType']=='amount' else 0
    floor=product._floor_price(purchase+fixed,0,form['targetBps'])
    # A theoretical lower bound must never masquerade as a viable launch price.
    target=even=net=limit=discount=roi=required=None
    # Single-account picker quotes identify pack sizes. They cannot certify matching grade,
    # merchant coupons, delivery terms or ordinary checkout price for this store.
    reference=own
    stress=[]
    paid=obs['adEvidence'] and not estimated
    if estimated:
        bits.append('履约费仍为估值，请核实并填写新品实际运费和包装费后再考虑付费推广')
    if not obs['adEvidence']:
        bits.append('缺少本规格成交或同款推广归因与正贡献依据，暂缓付费推广')
    elif paid:
        bits.append('按同款毛利率估算的净归因毛利高于推广费，仅用于筛选，不能证明广告带来增量')
    if not missing:
        base=purchase+form['shipping']+form['pack']+form['risk']
        if form['ad'] is None and not paid:
            form['ad']=0
            bits.append('本次按自然成交试算，推广费设为零')
        if form['ad'] is None:
            room=0
            if reference and reference>promo:
                room=product._ad_limit(base+fixed,fee,form['targetBps'],reference,promo) or 0
            form['ad']=max(room,0)*mode[3]//100
            if p['daily']==0:
                form['ad']=0
                bits.append('日预算设置为零，按自然成交试算')
            else:
                bits.append(f"单笔推广建议 {cash(form['ad'])}，按参考价可用余量的 {mode[3]}% 以内试算")
        total=base+form['ad']
        target=_floor(total,p)+promo
        even=product._floor_price(total,fee,0)+promo
        price=max(reference or 0,target)
        if mode[0]=='steady':
            reserve,_=product._offer_window(total+raised+fixed,fee,form['targetBps'],price,promo)
            price=max(price,reserve)
            bits.append('报价留出每采购单位 0.10 元的涨价空间')
        elif mode[0]=='test' and own:
            price=max(target,min(obs['own']))
            bits.append('在目标利润允许时用较低的本店同量价格测款')
        elif not reference:
            bits.append('缺少有效参考价，按目标利润反推底价，不代表市场接受度')
        first=target
        target,_=product._offer_window(total+fixed,fee,form['targetBps'],price,promo)
        price=max(price,target)
        if target>first:
            bits.append('平台费和目标利润分别向上取整，已避开逐分优惠时不达标的实收金额')
        if reference and target>reference:
            bits.append('目标价高于参考价 '+cash(target-reference)+'，先核实包装和成本，暂缓投放')
        if peer and target>peer:
            bits.append('达标价高于买家端样本 '+cash(target-peer)+'，先核对活动补贴与包装，暂停付费测试')
        receipt=price-promo
        net=receipt-ceil(receipt*fee,BPS)-total
        required=fixed+ceil(receipt*form['targetBps'],BPS)
        discount=price-(target-promo)
        if peer and peer>promo:
            # Stress-test a displayed price, never treat another account's coupon as our receipt.
            receipt_at_peer=peer-promo
            at_peer=receipt_at_peer-ceil(receipt_at_peer*fee,BPS)-total
            peer_goal=fixed+ceil(receipt_at_peer*form['targetBps'],BPS)
            delta=peer-target
            bits.append('仅作同价试算。按本店的费用和优惠，以样本价作拼单标价，单笔结余 '+
                        cash(at_peer)+'，目标标价'+('低于' if delta>0 else '高于' if delta<0 else '等于')+
                        '样本价'+(cash(abs(delta)) if delta else ''))
            if at_peer<peer_goal:
                bits.append('达到目标前需每单再省 '+cash(peer_goal-at_peer)+
                            '，先核对运费与推广，不直接降价')
            elif delta>=0:
                bits.append('优先核对包装和优惠门槛，验证实际转化后再追加推广')
            else:
                bits.append('样本价按当前优惠能达标，变更优惠后需重算')
        stress=[
            f"每{p['unit']}采购涨 ¥0.10 后结余 {cash(net-raised)}",
            '运费增加 ¥1 后结余 '+cash(net-100),
            '推广增加 20% 后结余 '+cash(net-ceil(form['ad'],5)),
            '售后预留增加 ¥0.50 后结余 '+cash(net-50)]
    else:
        price=max(reference or 0,floor)
        bits.append('仅采购与目标利润要求的最低收入 '+cash(floor)+'，其他费用待补，不能据此上架')
    single=max(price+1,_median(obs['single']) or ceil(price*105,100))
    if discount is not None:
        # A higher single-order quote can land in a different rounding gap.
        single_floor,_=product._offer_window(total+fixed,fee,form['targetBps'],single,discount)
        single=max(single,single_floor)
        limit=min(product._ad_limit(base+fixed,fee,form['targetBps'],value,promo)
                  for value in (price,single))
        roi=ceil(receipt*100,limit)/100 if limit else None
    if price>product.MAX_FEN or single>product.MAX_FEN:
        raise ValueError('售价超出范围，请调整进货成本、目标或费率')
    form['price']=price
    return dict(sku=sku,units=n,price=price,singlePrice=single,purchase=purchase,
                breakEven=even,target=target,net=net,maxAd=limit,maxPromo=discount,
                ad=form['ad'],shipping=form['shipping'],pack=form['pack'],promo=promo,risk=form['risk'],
                feeBps=fee,requiredProfit=required,roi=roi,stress=stress,productInput=form,
                reference=reference,buyerPrice=peer,knownFloor=floor,ready=not missing,missing=missing,
                adEvidence=obs['adEvidence'],estimated=estimated,
                review=bool(missing or obs['stopped'] or not reference or target>reference
                            or (peer and target>peer) or not paid),
                reason='。'.join(bits)+'。')


def _plan(mode,p,offers,rates):
    key,name,limit,_,sample,summary=mode
    def rank(n):
        o=offers[n]
        common=(bool(o['stopped']),)
        if key=='test':
            return common+(not o['buyer'],bool(o['sold']),-len(o['buyer']),n)
        if key=='balanced':
            return common+(not bool(o['sold']),-o['sold'],not o['buyer'],not o['own'],n)
        return common+(-o['sold'],not o['own'],not o['buyer'],n)
    choices=sorted(offers,key=rank)
    if not p['specs']:
        choices=choices[:limit]
    skus=[_suggest(p,mode,n,offers[n],rates) for n in choices]
    skus.sort(key=lambda s:(not s['ready'],s['review']))
    for i,s in enumerate(skus):
        s['role']=('优先验证' if key=='test' or s['review'] else '主推候选') if i==0 else (
                    '小包装对照' if s['units']<skus[0]['units'] else '大包装对照')
    selected=skus[0]
    ad=selected['ad']
    daily=0 if ad==0 else None
    affordable=None
    if selected['ready']:
        daily=min(ad*sample,product.MAX_FEN)
        if p['daily'] is not None:daily=min(daily,p['daily'])
        if selected['review'] or daily<ad:daily=0
        if ad>0 and not selected['review']:
            affordable=daily//ad
            if not affordable:
                summary+=f"日预算 {cash(p['daily'])} 低于单笔推广试算 {cash(ad)}，可覆盖 0 单，暂不投放。"
        elif p['daily']==0:
            summary+='日预算为零，暂不投放。'
    if daily:
        summary+=(f'首日计划观察首款 {sample} 单，按每单 {cash(ad)} 试算，'
                  f'日上限 {cash(daily)} 可覆盖 {affordable} 单，实际成交量未知。')
        stop=(f"当日消耗达 {cash(daily)} 停止追加。核清归因后单笔推广超 {cash(selected['maxAd'])} "
              '或出现亏损时暂停并复盘，不用全店投产比代替。')
    else:
        stop='暂不付费推广。先核对同规格售价、履约费用和售后预留，验证自然成交后再定预算。'
    return dict(id=key,name=name,summary=summary,daily=daily,sampleOrders=sample,
                budgetOrders=affordable,stop=stop,skus=skus)


def build(folder,mid,raw,memory=None):
    """Return options from only this store. All recommendations remain non-binding."""
    if type(mid) is not int or mid<=0:
        raise ValueError('请核实店铺')
    folder=Path(folder)
    today=dt.datetime.now(evidence.TZ).date()
    p=_clean(raw)
    market,offers=_observations(folder,mid,today,p,memory)
    rates=_rates(folder,mid,today,offers)
    plans=[_plan(mode,p,offers,rates) for mode in MODES]
    missing={m for plan in plans for sku in plan['skus'] for m in sku['missing']}
    gaps=[]
    if missing:
        gaps.append('部分规格待补'+'、'.join(m for m in LABELS.values() if m in missing)+'。没有发生的项目请明确填 0。')
    if p['daily'] is None:
        gaps.append('未设置日预算。建议金额不是授权额度，不会创建广告或发生扣费。')
    gaps.append('按一单一份规格测算，单买价优先参考本店同量单买中位价，无数据按拼单价上浮 5% 试算，至少高 1 分。')
    gaps.append('最低投产比为优惠后收入除以可承受推广费，向上保留两位。请另核平台归因、实际优惠及分地区运费。')
    first=plans[1]['skus'][0]
    if not first['ready']:
        decision='先补齐成本。当前仅提供参考试价，无法判断目标利润能否实现。'
    elif first['estimated']:
        decision='暂缓投放。履约成本采用历史估值，请填写新品实际运费和包装费后重新试算。'
    elif not first['adEvidence']:
        decision='暂缓投放。先核实同规格成交、实际成本、售后与商品推广归因，并验证扣除推广后仍有结余。'
    elif first['review']:
        decision='暂缓投放。先验证同规格零售价与目标售价的差距，复核成本后再测试。'
    elif plans[1]['budgetOrders']==0 or p['daily']==0:
        decision='日预算不足以覆盖一单推广试算，暂不投放。先观察自然成交。'
    else:
        decision=f"优先小测 {first['sku']}，按单笔结余 {cash(first['net'])} 试算，观察实际退款与推广支出后再放量。"
    return dict(input=p,market=market,decision=decision,plans=plans,gaps=gaps,asOf=str(today),
                sizeVersion=SIZE_VERSION,priceVersion=PRICE_VERSION)
