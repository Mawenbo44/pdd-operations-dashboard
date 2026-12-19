"""Deterministic shop analysis. Facts are read-only, amounts remain in fen."""
from collections import Counter, defaultdict
from contextlib import closing
import datetime as dt
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
import sqlite3

from business_ledger import TZ
from profit_calc import yuan
from reconciliation_rules import profit_pending_reason

DAY = dt.timedelta(days=1)
# name, destination, source definition, fallback action, follow-up
SCENES = {
    2: ('支付与单均金额', 'sales.dailySales', '支付额 ÷ 支付单数，先看单量再看单价',
        '检查日报和订单笔数，再按商品比较成交结构。', '下个等长周期核对单量和单均金额。'),
    3: ('订单状态变化', 'sales.changes', '按发现日统计状态变化，非完整支付漏斗',
        '抽查变动订单的履约和售后进度。', '比对相同成交批次的最终状态，缺支付全量时不推算流失。'),
    4: ('商品与规格贡献', 'products.variants', '实收扣关联退款、退券、含同单补偿的售后净支出和商品成本，未分摊申诉补回、公共费或推广',
        '拆看主力规格的件数、退款和采购价。', '用相同售后观察期比较该规格的每件毛利。'),
    5: ('在售与库存', 'products.stock', '最新可售数量和在售标记，非历史库存',
        '核对实际可售量、在途量及补货周期。', '下次同步检查缺货规格和在售状态，未核实交期不预测采购量。'),
    6: ('到手价与平台优惠', 'products.items', '同一商品、SKU 和件数的每单买家实付与商家实收，按单统计优惠覆盖',
        '核实活动条件、平台优惠和规格标价。', '再次比较同一规格的实付、成交和毛利，不把价差重复入账。'),
    7: ('店铺访客与支付', 'traffic.trend', '汇总支付买家人次 ÷ 汇总访客人次，浏览深度为 PV ÷ UV',
        '核对访客入口、主力商品和活动时段。', '按相同星期复看访客、买家和转化率。'),
    8: ('商品流量效率', 'traffic.traffic', '按商品、支付日核对平台与订单支付件数，另列成交日件数',
        '查看重点商品库存、到手价和详情页。', '核对同商品支付日差异，跨日成团保留在实际成交日，件数不能替代人数。'),
    9: ('推广带来的成交', 'ads.adproducts', '点击率为点击 ÷ 展现，净投产为归因净交易额 ÷ 消耗',
        '核实推广效果报表和主投商品的净成交。', '对照相似商品复核净成交、消耗与毛利，归因不等同于增量。'),
    10: ('推广消耗核对', 'ads.ads', '账户、官方分天报表与商品归属分开核对，返款另列',
         '等待账户结算后补核分天报表及返款。', '核对账户差额与未归属消耗，避免将充值当作费用。'),
    11: ('退款与商家承担', 'returns.returns', '按完成日计算成功售后，分别核对商家实际扣账和退券',
         '按原因、规格和订单逐笔核实扣账。', '使用成熟期相同的订单批次复查退款，不能用跨期金额推退款率。'),
    12: ('成本缺口与变动', 'profit.costGaps', '按成交日及实际核算依据匹配 SKU 成本，不用当前价回填',
         '核对 SKU 生效日和每单固定费用，预览后再保存。', '检查受影响订单和历史版本，复算扣成本前后差额。'),
    13: ('利润变化拆解', 'profit.profits', '实收减成本、退款、推广、平台费用及其他扣款',
         '先补核利润明细中标记的缺项。', '六项贡献之和应等于利润差额，支出增加本身不代表浪费。'),
    14: ('待核回款与账龄', 'funds.pending', '按成交日筛选，按截至当前的分笔回款核对，退款订单单列',
         '按账龄查订单、分笔回款和优惠券结算。', '下次账单同步后核销，待核差额不等于平台待结算余额。'),
    15: ('费用与资金划转', 'funds.expenses', '平台净费用与其他净扣款之和，提现、划转单列',
         '核对服务费、退费和人工归类项目。', '复查同一笔费用是否已返还或冲抵，划转不进入利润。'),
    16: ('可用资金与限制', 'funds.balance', '所选区间内最新两次资金快照，余额不跨日相加',
         '对照资金流水、限制原因及保证金记录。', '复查下一次余额与限制状态，未取得付款计划不预测现金缺口。'),
    17: ('数据覆盖与同步', 'health.daily', '按来源核对每日覆盖和利润缺口，保留已确认的零',
         '查看逐日核验和最近一次同步记录。', '补采后刷新，确认缺口消失且旧日期未被空响应覆盖。'),
}


def parse_window(query, today=None):
    today = today or dt.datetime.now(TZ).date()
    if not query:
        return str(today-7*DAY), str(today-DAY)
    if set(query) != {'from','to'} or any(len(x)!=1 for x in query.values()):
        raise ValueError('日期范围不完整')
    a,b = (query[k][0] for k in ('from','to'))
    start,end = map(dt.date.fromisoformat,(a,b))
    if not (str(start)==a and str(end)==b and today-89*DAY<=start<=end<=today):
        raise ValueError('日期范围无效')
    return a,b


def stock_table(folder,mid):
    fields='快照时间 商品ID SKU 商品名称 规格 在售状态 可售件数 单买价¥ 拼团价¥ 近30天商品销量'.split()
    rows=[]
    with closing(sqlite3.connect((folder/'pdd.db').resolve().as_uri()+'?mode=ro',uri=True)) as db:
        have={r[0] for r in db.execute("select name from sqlite_master where type='table'")}
        if {'detail_skus','detail_goods'} <= have:
            for r in db.execute("""select s.updated_at,s.goods_id,s.sku_id,g.goods_name,s.spec,
                g.is_onsale,s.quantity,s.price_yuan,s.group_price_yuan,g.sold_30d,g.updated_at
                from detail_skus s left join detail_goods g on g.mall_id=s.mall_id and g.goods_id=s.goods_id
                where s.mall_id=? order by s.goods_id,s.sku_id""",(mid,)):
                def local(value):
                    if not value:return None
                    try:
                        t=dt.datetime.fromisoformat(value)
                        return t.astimezone(TZ).strftime('%Y-%m-%d %H:%M') if t.tzinfo else None
                    except ValueError:return None
                stamps=[local(r[0]),local(r[10])]
                stamp=min(stamps) if all(stamps) else None
                rows.append([stamp,str(r[1]),str(r[2]),r[3],r[4],{1:'在售',0:'未在售'}.get(r[5],'待核'),
                             r[6],yuan(r[7]) if r[7] is not None else None,yuan(r[8]) if r[8] is not None else None,r[9]])
    return dict(fields=fields,rows=rows)


def cash(v):
    if v is None:return '待核'
    return f'¥{Decimal(v)/100:,.2f}'


def delta(v):
    return ('+' if v>0 else '−' if v<0 else '')+cash(abs(v))


def div(a,b):
    return (Decimal(a)/b).quantize(Decimal('1'),rounding=ROUND_HALF_UP) if b else None


def rate(a,b):
    return f'{100*a/b:.2f}%' if b else '不适用'


def groups(rows,key):
    out=defaultdict(list)
    for row in rows:out[key(row)].append(row)
    return out


def total(rows,i):
    return sum(r[i] for r in rows) if all(type(r[i]) is int for r in rows) else None


def margin(r):
    """The order calculation already includes confirmed receivable offsets."""
    if len(r)>19:return r[19] if type(r[19]) is int else None
    if len(r)<=16 or any(type(r[i]) is not int for i in (10,11,14,15,16)):return None
    return r[10]-r[11]-r[14]-r[15]-r[16]


def verified_payment(day):
    """Only fully reconciled payment cohorts support same-day / late explanations."""
    p=day.get('payment') or {}
    return (day.get('available',{}).get('paymentProof') is True
            and (p.get('verified') is True or day.get('accounting',{}).get('paymentBasis')=='settlement')
            and all(type(p.get(k)) is int and p[k]>=0 for k in ('sameDay','laterDeals','priorPaid','noDealRefunds'))
            and not any(p.get(k) for k in ('pending','other','missingPayment'))
            and day.get('reportedOrders')==p['sameDay']+p['laterDeals']+p['noDealRefunds']
            and day.get('detailOrders')==p['sameDay']+p['priorPaid'])


def analyze(info,tables,items,stock,window=None,*,offsets=None,supplements=()):
    """One consistent generation, current selection compared with the adjacent equal period."""
    today=dt.date.fromisoformat(info['today'])
    lo,hi=window or parse_window({},today)
    a,b=map(dt.date.fromisoformat,(lo,hi))
    n=(b-a).days+1
    dates=[str(a+i*DAY) for i in range(-n,n)]
    db={r['day']:r for r in info['days']}
    previous,current=dates[:n],dates[n:]
    complete=hi<info['today']
    cards={}
    stats={}
    def rows(key,period=current):
        if period is current:
            return [r for r in tables[key]['rows'] if r[0] and lo<=r[0]<=hi]
        return [r for r in tables[key]['rows'] if r[0] and previous[0]<=r[0]<=previous[-1]]
    def ready(period,*sources):
        return all(d in db and d<info['today'] and all(db[d].get('available',{}).get(k) for k in sources) for d in period)
    def value(k,period=current):
        values=[db.get(d,{}).get(k) for d in period]
        return sum(values) if all(type(v) is int for v in values) else None
    def pair(k):
        return value(k),value(k,previous)
    def add(num,status,fact,action=None,*,evidence='',impact=None,tab=None,query='',sample=None):
        name,path,basis,default,check=SCENES[num]
        cards[num]=dict(id=num,name=name,status=status,fact=fact,action=action or default,
                        check=check,basis=basis,evidence=evidence,target=tab or path,query=str(query or ''),
                        sample=sample if sample is not None else f'{n} 天',impact=impact)
    def insufficient(num,reason,action=None,**kwargs):
        add(num,'待核',reason,action,**kwargs)
    def few(num,reason,**kwargs):
        add(num,'样本不足',reason,**kwargs)
    def notes(period):
        problems=Counter()
        for d in period:
            row=db.get(d,{})
            if not row:problems['日期未覆盖']+=1
            else:
                issues=set(row.get('gaps',[]))
                if row.get('audit')!='核心核验通过':
                    issues.update((row.get('audit') or '待核验').split('；'))
                if not issues and row.get('profitPendingReason'):issues.add(row['profitPendingReason'])
                problems.update(sorted(issues))
        return '、'.join(f'{k} {v} 天' for k,v in problems.most_common(4))
    covered=sum(d in db and db[d].get('audit')=='核心核验通过' for d in current)
    profit_days=sum(not profit_pending_reason(db.get(d),info['today']) for d in current)
    issues=notes(current)
    sync=info.get('sync') or {}
    live='实时资金接口受限，历史账单单独核验。' if info.get('onlineDenied') else ''
    if info.get('needsLogin'):live+='店铺授权待更新。'
    if sync.get('busy'):live+='同步中，等待更新完成。'
    if sync.get('ok') is False:live+='上次同步有未完成步骤。'
    early=(hi==str(today-DAY) and today==dt.datetime.now(TZ).date() and dt.datetime.now(TZ).hour<3
           and not ready([hi],'trade'))
    if early:
        live=f'{hi} 日报通常03:00后更新，等05:00采集再核对。'+live
    add(17,'待核' if issues else '关注' if live else '稳定',
        f'核心核验 {covered}/{n} 天，利润可计算 {profit_days}/{n} 天。'+issues,
        '昨日尚在等待平台发布，先用更早的完整日报。' if early else
        '进入数据来源核实可用渠道，再检查执行历史。' if live and not issues else
        '当前范围完整，保留正常同步频率。' if not issues else None,
        evidence=live+' '.join(f'{d} {notes([d])}' for d in current if notes([d]))[:360],
        tab='health.sources' if live and not issues else None)
    def trade_ok(period):
        return ready(period,'trade') and all(
            db[d]['reportedOrders']==db[d]['orders'] and db[d]['gmv'] is not None for d in period)
    def sales_ok(period):
        return all(not db.get(d,{}).get('available',{}).get('dealConflict') and
                   (ready([d],'dealEvidence') or (trade_ok([d]) and ready([d],'orders') and
                    db[d].get('detailOrders',db[d]['orders'])==db[d]['orders'])) for d in period)
    def exact(period):
        return sales_ok(period) and all(not db[d].get('incomeEstimated') for d in period)
    def profit_ok(period):
        return all(not profit_pending_reason(db.get(d),info['today']) for d in period)
    def rollup(period):
        checked=trade_ok(period)
        paid=exact(period)
        funds=ready(period,'bills')
        metrics={k:value(k,period) if ok else None for k,ok in (
            ('gmv',checked),('orders',checked),('income',paid),('profit',profit_ok(period)),
            ('detailOrders',paid),
            ('cost',paid),('fee',funds),('other',funds),('cash',funds),
            ('uv',ready(period,'traffic')),('buyers',checked),('spend',ready(period,'ads')),
            ('debited',funds and ready(period,'refunds','debits')))}
        if checked and paid and all(verified_payment(db[d]) for d in period):
            for k in ('sameDay','laterDeals','priorPaid','noDealRefunds'):
                metrics[k]=sum(db[d]['payment'][k] for d in period)
        return metrics
    stats=dict(current=rollup(current),prior=rollup(previous))
    if complete and trade_ok(dates):
        g,g0=pair('gmv')
        q,q0=pair('orders')
        fact=f'日报支付额 {cash(g)}，较上期 {delta(g-g0)}。支付 {q0} → {q} 笔。'
        detail=f'支付额 {cash(g0)} → {cash(g)}，单均金额 {cash(div(g0,q0)) if q0 else "不适用"} → {cash(div(g,q)) if q else "不适用"}。'
        if q0 and q:
            volume=int(div(g0*(q-q0),q0))
            price=g-g0-volume
            driver='单量' if abs(volume)>=abs(price) else '单均金额'
            detail+=f'以上期单价计，单量贡献 {delta(volume)}，单均金额贡献 {delta(price)}。'
            action=('先对照访客和转化，定位单量变化的来源。' if driver=='单量' else '先查高低价规格占比和活动到手价。')
        else:action='核实店铺营业状态、在售情况和推广消耗。基期无订单时只看绝对变化。'
        add(2,'关注' if g<g0 else '增长' if g>g0 else '稳定',fact,action,evidence=detail,
            impact=g-g0,sample=f'{q} 笔 / 上期 {q0} 笔')
    changes=rows('changes')
    if complete and ready(current,'orders'):
        counter=Counter((x[2],x[3]) for x in changes)
        if counter:
            (start,end),count=counter.most_common(1)[0]
            add(3,'关注',f'{len(changes)} 次状态变化，最多为「{start} → {end}」{count} 次。',
                f'先抽查变为「{end}」的订单，核实发生时间与退款原因。',query=end,
                evidence=f'涉及 {len(set(x[1] for x in changes))} 个订单。发现日可能晚于实际变动日。')
        else:few(3,'期间未观察到状态变化。支付后是否成团请查看支付与成团核对。',tab='sales.payments')
    def itemset(period):
        selected=[x for x in items if x[0] and period[0]<=x[0]<=period[-1]]
        if not exact(period):return None
        byday=groups(selected,lambda x:x[0])
        for d in period:
            lines=byday[d]
            count=db[d].get('detailOrders',db[d]['orders'])
            if (len(lines)!=count or len({x[1] for x in lines})!=count
                    or total(lines,10)!=db[d]['income']):return None
        if any(x[12]=='成交估算' or not x[2] or not x[3] or not x[6] for x in selected):return None
        if total(selected,10)!=value('income',period):return None
        # Check gross receipts before selecting physical packs for demand and unit comparisons.
        return [r for r in selected if r[1] not in supplements]
    selected,prior=itemset(current),itemset(previous)
    key=lambda x:(x[2],x[3])
    def label(row):
        return f'{str(row[4])[:18]} · {row[5] or row[3]}'
    if selected is not None:
        if not selected:
            note='本期只有补差价订单，没有可比较的实物商品。' if any(
                r[1] in supplements and r[0] in current for r in items) else '本期已核成交为 0 笔，没有可比较的订单。'
            for num in (4,6,12):few(num,note)
        else:
            sku=groups(selected,key)
            missing=[x for x in selected if x[11] is None]
            if missing:
                top=max(groups(missing,key).values(),key=lambda v:sum(r[6] for r in v))
                insufficient(12,f'{len(missing)} 笔缺成本，优先补 {label(top[0])}，涉及 {total(top,6)} 件。',
                    '按原单生效日期补录成本。涉及实收仅表示核对范围，不能当作亏损。',
                    evidence=f'该规格涉及实收 {cash(total(top,10))}。',query=top[0][3])
            else:
                old=groups(prior or [],lambda x:(*key(x),x[6]))
                shifts=[]
                for k,gr in groups(selected,lambda x:(*key(x),x[6])).items():
                    if k in old and total(old[k],11) is not None:
                        last=div(total(old[k],11),len(old[k]))
                        now=div(total(gr,11),len(gr))
                        shifts.append((int(now-last),gr[0],last,now))
                if shifts:
                    diff,r,last,now=max(shifts,key=lambda x:abs(x[0]))
                    add(12,'关注' if diff else '稳定',f'{label(r)}，同为 {r[6]} 件的单均成本 {cash(last)} → {cash(now)}。',
                        '检查生效版本、按单运费和发货前全退豁免。',tab='profit.orderMargin',query=r[3])
                else:few(12,f'本期 {len(selected)} 笔已核成本。上期缺同规格同件数的可比成本。',tab='profit.orderMargin')
            if any(margin(r) is None for r in selected):
                top=max(sku.values(),key=lambda v:total(v,10))
                insufficient(4,f'实收最多的规格为 {label(top[0])}，共 {cash(total(top,10))}。成本或售后未齐，暂不排毛利。',query=top[0][3])
            else:
                margins=[(sum(margin(x) for x in v),v) for v in sku.values()]
                low=min(margins,key=lambda v:v[0])
                amount,gr=low if low[0]<0 else max(margins,key=lambda v:v[0])
                add(4,'关注' if amount<0 else '稳定',f'{label(gr[0])} 毛利{"最低" if amount<0 else "最高"}，{cash(amount)}。',
                    '优先拆查该规格退款和成本。' if amount<0 else '核对该规格可售量及推广分摊，再考虑增加供给。',
                    query=gr[0][3],evidence=f'{total(gr,6)} 件，实收 {cash(total(gr,10))}，未扣店铺公共费用及推广。',impact=amount)
            if prior is not None:
                bypack=lambda x:(*key(x),x[6])
                old=groups(prior,bypack)
                common=[(v,old[k]) for k,v in groups(selected,bypack).items() if k in old]
                if not common:few(6,'两期没有同款、同规格、相同件数的可比订单。')
                else:
                    v,w=max(common,key=lambda x:min(len(x[0]),len(x[1])))
                    if all(total(gr,i) is not None for gr in (v,w) for i in (8,9,10)):
                        mean=lambda gr,i:div(total(gr,i),len(gr))
                        text=f'{label(v[0])} 每单 {v[0][6]} 件。实付均值 {cash(mean(w,8))} → {cash(mean(v,8))}。'
                        add(6,'样本不足' if min(len(v),len(w))<2 else '关注' if mean(w,8)!=mean(v,8) or mean(w,9)!=mean(v,9) else '稳定',
                            text,query=v[0][3],sample=f'{len(v)} 笔 / 上期 {len(w)} 笔',
                            evidence=f'实收均值 {cash(mean(w,10))} → {cash(mean(v,10))}，本期平台优惠覆盖 {rate(sum(x[9]>0 for x in v),len(v))}，优惠均值 {cash(mean(w,9))} → {cash(mean(v,9))}。')
    # Stock is a point-in-time observation, even on a historical report.
    fresh=[r for r in stock if r[0] and str(today-DAY)<=r[0][:10]<=str(today)
           and r[5]!='待核' and isinstance(r[6],(int,float)) and r[6]>=0]
    if not fresh:
        insufficient(5,'暂无近两天有效的商品及规格快照。','更新商品库存与在售状态后再判断。')
    else:
        on=[r for r in fresh if r[5]=='在售']
        zero=[r for r in on if r[6]==0]
        sold=Counter()
        for r in selected or []:sold[key(r)]+=r[6]
        focus=min(on or fresh,key=lambda r:(r[6]!=0,-sold[r[1],r[2]],r[6]))
        risk=[r for r in on if 0<r[6]<sold[r[1],r[2]]]
        if risk and not zero:focus=min(risk,key=lambda r:r[6]/sold[r[1],r[2]])
        desc=f'{focus[3] or focus[1]} · {focus[4] or focus[2]}'
        add(5,'待核' if len(fresh)<len(stock) else '关注' if zero or not on or risk else '稳定',
            f'最新 {len(fresh)}/{len(stock)} 个有效规格，{len(on)} 个在售，其中 {len(zero)} 个可售量为零。',
            '当前没有在售规格，核实是否计划停业。' if not on else f'优先盘点 {desc}，确认可售量及活动占用。' if zero or risk else '重点核对主销规格和在途量，不凭一次快照决定采购。',
            evidence=f'{desc} 可售 {focus[6]:g} 件，单买 {cash(focus[7])}、拼团 {cash(focus[8])}。'+
            (f'选期成交 {sold[focus[1],focus[2]]} 件。' if selected is not None else '')+'快照不能还原历史缺货时长。',
            sample='最新快照 '+focus[0],query=focus[2])
    if ready(dates,'traffic','trade') and all(value(k,dates) is not None for k in ('uv','buyers','pv')):
        u,u0=pair('uv')
        y,y0=pair('buyers')
        if min(u,u0)==0:few(7,f'访客 {u0} → {u} 人次，零访客时不计算转化率。')
        elif y>u or y0>u0:insufficient(7,'买家人次高于访客人次，请复核两份报表的覆盖范围。')
        else:
            drop=y*u0<y0*u
            add(7,'关注' if u<u0 or drop else '增长' if y>y0 else '稳定',
                f'访客 {u0} → {u} 人次，支付转化率 {rate(y0,u0)} → {rate(y,u)}。',
                '访客和转化均下降，分别核对流量入口与商品活动。' if u<u0 and drop else
                '优先排查在售状态和推广入口。' if u<u0 else '优先核对到手价、评价和详情页。' if drop else '保留当前方案，复核增长是否伴随推广成本上升。',
                evidence=f'买家 {y0} → {y} 人次，本期每次访问平均浏览 {value("pv")/u:.2f} 页。',sample=f'{u} 访客人次')
    if complete and sales_ok(current):
        traffic=rows('traffic')
        eligible=[r for r in traffic if r[2] is not None and r[4] is not None and r[5] is not None]
        buckets=groups(eligible,lambda r:r[1])
        valid=[rs for rs in buckets.values() if len(rs)==n and len({r[0] for r in rs})==n and total(rs,2) is not None]
        if valid:
            gr=max(valid,key=lambda x:total(x,2))
            units,paid,visitors=total(gr,5),total(gr,4),total(gr,2)
            checked=[x for x in gr if len(x)>=9 and verified_payment(db[x[0]])
                     and type(x[7]) is int and x[7]>=0 and x[8]==x[7]-x[4]]
            diff=[x for x in checked if x[8]]
            # Older snapshots only support displaying platform observations.
            legacy=all(len(x)==7 and x[4]==x[5] for x in gr)
            pending=not legacy and len(checked)!=len(gr)
            if diff:
                x=max(diff,key=lambda r:abs(r[8]))
                proof=f'{len(diff)} 天支付件数不符，{x[0]} 平台 {x[4]} 件，订单 {x[7]} 件，差 {x[8]:+d} 件。'
            elif pending:proof=f'订单支付件数仅核实 {len(checked)}/{n} 天，暂不判断差异。'
            elif legacy:proof='历史记录缺少按支付时间的订单件数，仅展示平台数据。'
            else:
                proof=f'按支付时间核实 {total(gr,7)} 件，逐日与平台一致。'
                if any(x[6] for x in gr):proof+='支付和成交分别按发生日统计。'
            lead=f'完整披露商品中，{gr[0][1]} 访客最多' if visitors else f'商品 {gr[0][1]}'
            add(8,'待核' if diff or pending else '样本不足' if not visitors else '关注' if legacy or not paid else '稳定',
                f'{lead}，{visitors} 人次，平台支付 {paid} 件，按成交日计 {units} 件。',
                '查看该商品逐日支付差异，复核支付明细、商品和件数。' if diff or pending else
                '访客为零，暂不判断转化效率。' if not visitors else
                '补齐支付时间明细后复核商品支付件数。' if legacy else
                '有访客但无当日支付，检查库存、优惠和详情页。' if not paid else '结合库存和毛利判断是否继续引流。',
                query=gr[0][1],evidence=proof+f'{len(valid)} 个商品具备完整样本。未披露的商品未参加排序。')
        elif eligible:
            focus=max(eligible,key=lambda x:x[2])
            few(8,f'已披露 {len(eligible)}/{len(traffic)} 条商品日，缺连续可比数据。{focus[0]} 商品 {focus[1]} 有 {focus[2]} 访客人次、支付 {focus[4]} 件。',
                query=focus[1],action='只核对已披露的单日明细，不把空白补成零。')
        else:insufficient(8,'选期内未取得完整商品访客和支付件数。','查看商品流量的披露日期，等待平台更新。')
    if ready(current,'ads') and value('spend') is not None:
        spend=value('spend')
        un=value('unassigned')
        conflict=any(db[d].get('adStatus')!='金额相符' for d in current)
        credit=value('adCredit')
        add(10,'待核' if un is None or conflict or un else '稳定',
            f'账户与分天报表一致，消耗 {cash(spend)}。未分到商品 {cash(un)}。',
            '核对推广商品汇总与未归属费用，暂缓单品预算判断。' if conflict or un or un is None else '保留正常核验频率，返款与消耗分开查看。',
            evidence=f'返款、退款及冲正净额 {cash(credit)}。'+'、'.join(sorted({db[d].get('adStatus','待补') for d in current})))
        if not spend:few(9,'已核实本期推广消耗为零，无投产样本。')
        elif all(value(k) is not None for k in ('views','clicks','adNet','adRevenue')):
            net=value('adNet')
            focus=''
            query=''
            incomplete=False
            if not conflict and un==0:
                ads=groups(rows('adproducts'),lambda r:r[1])
                incomplete=not ads or any(total(group,4) is None for group in ads.values())
                if incomplete:
                    focus='商品消耗有未披露项，暂不排名。'
                else:
                    g=max(ads.values(),key=lambda rs:total(rs,4))
                    query=g[0][1]
                    focus=f'消耗最高的商品 {query} 花费 {cash(total(g,4))}，净归因 {cash(total(g,6))}。'
            prior_text=''
            decline=ctr_drop=False
            if ready(previous,'ads') and value('adNet',previous) is not None and value('spend',previous):
                prior_text=f'上期净投产 {value("adNet",previous)/value("spend",previous):.2f}。'
                decline=net*value('spend',previous)<value('adNet',previous)*spend
                if value('views',previous) and value('views') and value('clicks',previous) is not None:
                    ctr_drop=value('clicks')*value('views',previous)<value('clicks',previous)*value('views')
                    prior_text+=f'上期点击率 {rate(value("clicks",previous),value("views",previous))}。'
            add(9,'待核' if conflict or un!=0 or incomplete else '关注' if net<=0 or net<spend or decline or ctr_drop else '稳定',
                f'消耗 {cash(spend)}，归因净成交 {cash(net)}，净投产 {net/spend:.2f}。',
                '先核对未披露的商品消耗，暂缓单品预算判断。' if incomplete else
                '核对归因窗口与退款，优先看有消耗无净成交的计划。' if net<=0 else
                '点击率下降，先抽查高消耗商品的展示价格与素材，单独测试一项改动。' if ctr_drop else
                '净投产下降，拆查点击后的成交与退款。暂缓追加预算。' if decline else
                '先核对商品毛利和未分摊费用，暂不据此加预算。',
                evidence=f'展现 {value("views")}，点击 {value("clicks")}，点击率 {rate(value("clicks"),value("views"))}。'+prior_text+focus,
                query=query,tab='ads.adproducts' if focus else 'ads.attribution')
    elif complete:
        details=[d+' '+('账户或分天报表待补' if db.get(d,{}).get('adDelta') is None else
                   '差额 '+delta(db[d]['adDelta'])) for d in current if not ready([d],'ads')]
        insufficient(10,'推广账户和分天报表尚未逐日对齐。',evidence='，'.join(details[:5]))
    if ready(current,'refunds'):
        claims=[r for r in rows('returns') if r[10]=='退款成功']
        undated=sum(len(r)>16 and r[16]!=r[0] for r in claims)
        if undated:
            insufficient(11,f'已采售后中 {undated} 笔退款完成日待核，暂不按完成日汇总。',
                         '核对售后完成日期，避免用申请日代替。',tab='returns.returns')
        elif not claims:
            if value('refundOrders')==0 and all(db[d].get('refundCases',0)==0 for d in current):
                few(11,'本期成功退款为 0 单，没有可排序的退款原因。')
            else:
                insufficient(11,'成功退款汇总与售后明细未对齐。','核对各日成功退款笔数和售后明细。',tab='returns.refundTrend')
        else:
            from refund_analysis import prevention_check
            def reason_of(row):
                return str(row[11] or '').strip() or '原因未提供'
            reason=Counter(map(reason_of,claims)).most_common(1)[0]
            from refund_links import verified_offset
            def offset(r):return verified_offset(r,offsets)
            def posted(group,i):return total([r for r in group if not offset(r)],i)
            def reductions(group):return sum(offset(r) or 0 for r in group)
            debit,coupon=posted(claims,6),posted(claims,7)
            reduced=reductions(claims)
            missing=sum(x[6] is None and not offset(x) for x in claims)
            unallocated=sum(x[7] is None and len(x)>14 and '同单退券待分配' in (x[14] or '') for x in claims)
            missing_coupon=sum(x[7] is None and not offset(x) for x in claims)-unallocated
            orders=len({x[2] for x in claims})
            by_day=groups(claims,lambda r:r[0])
            complete_cases=all('refundCases' not in db[d] or db[d]['refundCases']==len(by_day.get(d,()))
                               for d in current)
            clear=(complete_cases and ready(current,'debits','bills') and debit is not None and not missing_coupon
                   and value('debited')==debit and all(
                       posted(v,6)==db[d].get('debited') and posted(v,7)==db[d].get('refundCoupon',posted(v,7))
                       and reductions(v)==(db[d].get('receivableRefund') or 0)
                       and len({x[2] for x in v})==db[d].get('refundOrders')
                       for d,v in by_day.items()))
            prior_debit=value('debited',previous) if ready(previous,'refunds','bills','debits') else None
            trend=f'较上期实扣 {delta(debit-prior_debit)}。' if clear and prior_debit is not None else ''
            sku_counts=Counter(x[3] for x in claims if reason_of(x)==reason[0] and x[3])
            sku_note=''
            if sku_counts:
                top,count=sku_counts.most_common(1)[0]
                sku_note=f'在该原因下，SKU {top} 涉及 {count} 笔。'
            coupon_note='已按整单核实，未分配至单笔' if clear and unallocated else cash(coupon) if clear else '待核'
            reduction_note=f'冲减应收 {cash(reduced)}，' if clear and reduced else ''
            add(11,'待核' if not clear else '关注' if debit or coupon or reduced else '稳定',
                f'{len(claims)} 笔成功售后，涉及 {orders} 单，商家实扣本金 {cash(debit) if clear else "待核"}，{reduction_note}退券 {coupon_note}。最多原因为「{reason[0]}」{reason[1]} 笔。',
                '系统将复查各日成功退款笔数和售后明细。' if not complete_cases else
                '系统按售后编号复查本金、退券及跨日扣账，未核实的金额不计入利润。' if not clear else prevention_check(reason[0]),
                evidence=trend+sku_note+f'售后金额 {cash(total(claims,5))}，缺扣账依据 {missing} 笔，退券待核 {missing_coupon} 笔。运费补偿、申诉补回按资金日另列。',
                tab='returns.exceptions' if missing or missing_coupon or unallocated else 'returns.causes' if clear else 'returns.refundTrend')
    measures=[('income','实收'),('cost','成本'),('refund','退款'),('spend','推广'),('fee','平台费用'),('other','其他扣款')]
    if profit_ok(dates) and all(value(k,dates) is not None for k,_ in measures):
        parts=[(name,(value(k)-value(k,previous))*(1 if k=='income' else -1)) for k,name in measures]
        now,last=pair('profit')
        change=now-last
        if sum(v for _,v in parts)==change:
            main,amt=min(parts,key=lambda p:p[1]) if change<0 else max(parts,key=lambda p:p[1])
            add(13,'关注' if change<0 or now<0 else '增长' if change else '稳定',
                f'利润 {cash(last)} → {cash(now)}，变化 {delta(change)}。',
                f'先核查{"拖累" if amt<0 else "拉动"}利润最多的{main}项（贡献 {delta(amt)}），分开看件数与单价。' if amt else '六项均未变动，继续观察。',
                evidence=' · '.join(f'{k} {delta(v)}' for k,v in parts),impact=change)
        else:
            stats['current']['profit']=None
            insufficient(13,'六项差额与利润变动不符，暂停归因。')
    elif complete:
        current_profit=cash(value('profit')) if profit_ok(current) else '待核'
        insufficient(13,f'本期利润 {current_profit}，暂不能拆解两期变化。',
                     evidence=notes(dates) or '包含暂估实收或待确认的报表。')
    if ready(current,'bills','orders'):
        pending=rows('aging')
        plain=[r for r in pending if r[8] is None]
        old=max(plain,key=lambda x:x[2]) if plain else None
        add(14,'关注' if pending else '稳定',f'待核 {len(plain)} 单，参考差额 {cash(total(plain,7))}。另有退款相关 {len(pending)-len(plain)} 单。',
            f'先核 {old[0]} 的订单，距今 {old[2]} 天。核对分笔回款与退券。' if old else
            '核实退款订单的剩余回款。' if pending else '未发现待核订单，保持日常对账。',
            evidence='账龄按查询日计算。'+('实时资金明细受限，仅按已覆盖的账单核对。' if info.get('onlineDenied') else ''))
    if ready(dates,'bills') and all(value(k,dates) is not None for k in ('fee','other')):
        change=sum(value(k)-value(k,previous) for k in ('fee','other'))
        names=tables['expenses']['fields']
        gr,old=rows('expenses'),rows('expenses',previous)
        detail=''
        status=names.index('核验') if '核验' in names else -1
        if len(gr)==len(old)==n and all(r[status]=='已核账单' for r in gr+old):
            indices=[*range(1,10),*(i for i,k in enumerate(names) if k in (
                '消费者体验提升计划¥','平台补贴汇入¥','平台补贴退回¥','订单分账支出¥'))]
            changes=[(names[i].rstrip('¥'),total(gr,i)-total(old,i)) for i in indices]
            label_,diff=max(changes,key=lambda x:abs(x[1]))
            if diff:detail=f'原始流水中{label_}变化最大，按收支方向 {delta(diff)}。'
        add(15,'关注' if change>0 else '稳定',f'费用及其他净扣款较上期 {delta(change)}，另有 {len(rows("moves"))} 笔提现或划转。',
            evidence=detail+f'平台净费用 {cash(value("fee"))}，其他净扣款 {cash(value("other"))}。')
    snapshots=sorted(rows('balance'),key=lambda r:r[:2])
    if snapshots:
        last=snapshots[-1]
        fact=f'{last[0]} {last[1]} 可用 {cash(last[3])}，{last[6]}。'
        if last[3] is None:insufficient(16,fact)
        elif len(snapshots)<2 or snapshots[-2][3] is None:few(16,fact+'缺少上一次可比快照。')
        else:
            prev=snapshots[-2]
            diff=last[3]-prev[3]
            add(16,'关注' if diff<0 or last[6]=='限制中' else '稳定',fact+f'较上次 {delta(diff)}。',
                evidence=f'上次 {prev[0]} {prev[1]} 可用 {cash(prev[3])}。店铺保证金 {cash(last[4])}，活动保证金 {cash(last[5])}。'+
                ('无明确解限证据，需核对限制明细。' if prev[6]!=last[6] else ''),sample=f'{len(snapshots)} 次快照')
    else:few(16,'所选日期没有资金快照，不能推断余额或资金限制。')
    requires={2:'交易日报及订单',3:'订单',4:'正式订单和规格',6:'实付、优惠及实收',7:'访客和买家',8:'商品流量与订单',
              9:'推广消耗与效果',10:'账户和分天报表',11:'售后及退款日报',12:'正式订单及成本依据',13:'利润核算',14:'订单与账单',15:'账单及费用分类'}
    for num in SCENES:
        if num not in cards:
            missing_prior=num in (2,6,7,13,15) and previous[0]<info['first']
            reason='今日未结，单独查看实时进度。' if not complete else '对照期超出报表覆盖范围。' if missing_prior else requires.get(num,'相关数据')+'尚未完整核实。'
            insufficient(num,reason,evidence='请选已结束的自然日。' if not complete else '本期 '+(notes(current) or '核对明细字段或暂估状态')[:150])
    progress=None
    if hi==lo==info['today']:
        live=db.get(hi,{})
        progress=dict(orders=live.get('reportedOrders'),detailOrders=live.get('detailOrders'),
                      income=live.get('income'),spend=live.get('spend'),profit=live.get('profit'))
    release=info.get('home') or {}
    eligible=set(release.get('ready',()))-set(release.get('blocked',()))
    def published(key,period):
        return (release.get('version')==1 and not sync.get('busy') and all(d in eligible and d<info['today'] for d in period)
                and all(type(stats[key][metric]) is int for metric in ('income','gmv','profit')))
    return dict(version=1,first=lo,last=hi,priorFirst=previous[0],priorLast=previous[-1],totals=stats,progress=progress,
                home=dict(version=1,current=published('current',current),prior=published('prior',previous)),
                stamp=sync.get('finished') or info.get('stamp'),cards=[cards[i] for i in sorted(cards)])


def compare(results,missing):
    """Fixed cohort. A fallback uses the same measure for every selected store."""
    count=len(results)+len(missing)
    card=dict(id=1,name='多店贡献',target='compare.vsPrior',query='',impact=None,
              sample=f'{len(results)}/{count} 家可读取',basis='固定所选店铺，按同一指标计算本期减上期',
              check='逐店差额之和应与合计变化一致。新增或停用店铺需另选相同范围比较。')
    if missing:
        return dict(card,status='待核',fact=f'{len(missing)} 家店铺读取不完整，暂停合计。',
                    action='检查缺失店铺的数据来源和最近同步状态。',evidence='、'.join(x['label'] for x in missing))
    if count<2:
        return dict(card,status='样本不足',fact='当前只有一家可比店铺。',action='选择至少两家已就绪店铺再比较。',evidence='')
    for key,label in [('profit','利润'),('income','实收'),('gmv','支付金额')]:
        if all(all(type(x['totals'][k][key]) is int for k in ('current','prior')) for x in results):
            changes=[(x['totals']['current'][key]-x['totals']['prior'][key],x['label']) for x in results]
            diff=sum(x[0] for x in changes)
            focus=min(changes) if min(changes)[0]<0 else max(changes)
            current=sum(x['totals']['current'][key] for x in results)
            action=f'先看{focus[1]}，核对{label}变化 {delta(focus[0])} 的商品和费用来源。' if focus[0] else '各店持平，继续观察。'
            details='；'.join(f'{s} {delta(v)}' for v,s in sorted(changes))
            return dict(card,status='关注' if min(changes)[0]<0 else '增长' if diff>0 else '稳定',
                        fact=f'{count} 店{label} {cash(current-diff)} → {cash(current)}，变化 {delta(diff)}。',
                        evidence=('利润证据不齐，按可比'+label+'展示。' if key!='profit' else '')+details,
                        action=action,impact=diff,target='compare.comparison' if key!='income' else 'compare.vsPrior')
    return dict(card,status='待核',fact='两期没有全部店铺共同可用的指标，暂停合计。',
                action='检查缺失日期，或选择已完成同步的相同周期。',evidence='暂估收入不参与正式利润对比。')


def evidence_hash(card,ids,*,supplement=None):
    """Identify the exact cohort and evidence shown, independent of card ordering."""
    fields=('id','query','target','status','fact','sample','evidence','action','check','basis','impact')
    data=[sorted(ids),{key:card.get(key) for key in fields}]
    if supplement is not None:
        data.append(supplement)
    return hashlib.sha256(json.dumps(data,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def _visible(db,workspace):
    return {k:(label,mid) for k,label,mid in db.execute(
        "select id,label,mall from accounts where workspace=? and status='ready' and mall is not null",(workspace,))}


def check_bindings(base,workspace,bindings):
    """An optional provider call can finish long after the dashboard read."""
    with closing(sqlite3.connect((base/'registry.db').resolve().as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
        current=_visible(db,workspace)
    if any(current.get(k)!=binding for k,binding in bindings.items()):
        raise LookupError('店铺已变化')


def dashboard(base,workspace,ids,window,fetch,*,visible_labels=None,bindings=None):
    import re
    if not ids or len(ids)!=len(set(ids)) or any(not re.fullmatch('[a-f0-9]{32}',k) for k in ids):
        raise LookupError('店铺不可用')
    with closing(sqlite3.connect((base/'registry.db').resolve().as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
        scope=_visible(db,workspace)
        if not set(ids)<=scope.keys():raise LookupError('店铺不可用')
        if visible_labels is not None:
            # The assistant can detect an explicit shop outside the selection.
            # No unselected report is loaded or returned to the client.
            visible_labels.update(label for label,_ in scope.values() if label)
        results=[]
        missing=[]
        for k in ids:
            label,mid=scope[k]
            try:
                result=fetch(base/k,int(mid),label,'decisions',window=window)
                item=dict(result,id=k,label=label)
                for field in ('cards','insights'):
                    if field in item:
                        item[field]=[dict(c,evidenceHash=evidence_hash(c,[k])) for c in item[field]]
                results.append(item)
            except (sqlite3.Error,ValueError,TypeError,KeyError,OSError):
                missing.append(dict(id=k,label=label,reason='店铺报表暂不可读，请检查同步和来源'))
        comparison=compare(results,missing)
        comparison['evidenceHash']=evidence_hash(comparison,ids)
        comparison.update(owner='店主',stop='若店铺范围或核算口径变化，暂停排名。')
        current=_visible(db,workspace)
        if any(current.get(k)!=scope[k] for k in ids):raise LookupError('店铺已变化')
        if bindings is not None:bindings.update((k,scope[k]) for k in ids)
    return dict(version=1,shops=results,missing=missing,comparison=comparison,
                selected=len(ids),covered=len(results),asOf=dt.datetime.now(TZ).isoformat(timespec='seconds'))
