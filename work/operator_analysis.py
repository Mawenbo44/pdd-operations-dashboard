"""Evidence-backed operating decisions. Preserve the original v1 contract for installed clients."""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime
from fractions import Fraction
import re
import sqlite3

from business_ledger import TZ
from decisions import DAY, cash, delta, div, rate, groups, total, verified_payment
import decision_book as book
import decision_cohorts as cohorts
import market_reference
import peer_daily
import competition

# name, evidence view, owner, risk or stopping condition
RULES = {
    1:('多店贡献','compare.vsPrior','店主','店铺范围或核算口径变化时停止排名。'),
    2:('支付结构','sales.dailySales','运营','支付与成交批次不同，不能用支付增量估算利润。'),
    3:('订单状态','sales.changes','客服','缺转移时点时不能判断具体流失渠道。'),
    4:('规格贡献','products.variants','商品运营','缺成本、退款或推广分摊时暂停扩量。'),
    5:('可售量','products.stock','仓库','在途与活动锁库存未核实前不增加采购。'),
    6:('活动价格','products.items','活动运营','对照组每单贡献下降即暂停扩大让利。'),
    7:('访客支付','traffic.trend','运营','入口或活动变化时重做分组对照。'),
    8:('商品流量','traffic.traffic','商品运营','商品访客覆盖不全时停止全店外推。'),
    9:('净投产','ads.attribution','投手','未分摊消耗或增量贡献待核时不追加预算。'),
    10:('消耗差异','ads.ads','投手','返款、跨期归因未拆开时不按单品调预算。'),
    11:('退款','returns.returns','售后','缺商家实扣时不能按申请金额判断损失。'),
    12:('成本','profit.costGaps','采购','生效日期不明确时保留原版本。'),
    13:('利润','profit.profits','店主','六项贡献之和与利润差不一致时停止归因。'),
    14:('回款','funds.pending','财务','已退、分笔、退券先剔除再催核。'),
    15:('费用','funds.expenses','财务','冲回未配对前不重复计损。'),
    16:('资金','funds.balance','财务','未核付款期限和冻结原因时不作调拨建议。'),
    17:('覆盖','health.daily','数据负责人','缺日报时不以零值决策。'),
    18:('营业状态与复售','products.stock','店主','可购状态确认前，暂缓扩量、补货与降价实验。'),
    19:('支付与成团核对','sales.payments','运营','缺少支付时间或结果时不推算流失，未成交退款不计售后损失。'),
    20:('发货前快速退款','returns.returns','售后','退款改善但有效发货或贡献恶化时停止扩大。'),
    21:('双件优惠门槛','products.items','履约负责人','两种门槛结论不同或分包不明时，不改活动价。'),
    22:('推广归因与加投','ads.attribution','投手','未核归因、毛利或触及预算上限时暂停加投。'),
    23:('平台优惠退出压力','products.items','活动运营','平台券与商家让利分开，禁止重复扣减。'),
    24:('买家变化来源','traffic.trend','运营','两期访客口径不同或活动切换时重新分组。'),
    25:('主力规格与采购敏感度','products.variants','采购','缺实际库存、周转与账期时不决定囤货量。'),
    26:('同行同层成交对标','traffic.trend','运营','类目、层级或统计日改变时停止对比。'),
    27:('竞品展示价线索','products.items','商品运营','未核实规格、地区与优惠条件前不跟价。'),
    28:('原料到仓报价','products.variants','采购','含税、交期、等级或运费条件变化时重新询价。'),
    29:('食糖行业供需','products.stock','采购','全国年度预测不能代替当地现货或成交成本。'),
}
GROWTH={2,4,5,6,7,8,9,21,23,24,25,26,27,28,29}
GOAL={'保利润':[13,12,4,21,25],'稳销量':[24,19,2,7,8],'控退款':[20,11,3],'促回款':[14,16,15]}


def snapshot(folder,mid,today):
    with closing(sqlite3.connect((folder/'pdd.db').resolve().as_uri()+'?mode=ro',uri=True)) as db:
        have={x[0] for x in db.execute("select name from sqlite_master where type='table'")}
        if not {'detail_runs','detail_goods'}<=have:
            return None
        run=db.execute("""select row_count,finished_at from detail_runs where mall_id=? and kind='goods'
                       and status='complete' order by finished_at desc limit 1""",(mid,)).fetchone()
        if not run or not run[0] or not run[1]:
            return None
        t=datetime.fromisoformat(run[1])
        if not t.tzinfo or not today-DAY<=t.astimezone(TZ).date()<=today:
            return None
        statuses=Counter(r[0] for r in db.execute(
            'select is_onsale from detail_goods where mall_id=? and updated_at=?',(mid,run[1])))
        if sum(statuses.values())!=run[0] or set(statuses)-{0,1}:
            return None
        return statuses[1],run[0],t.astimezone(TZ).strftime('%Y-%m-%d %H:%M')


def operating(profile,snap,today):
    state=profile['state']
    expired=bool(profile['resume'] and profile['resume']<=str(today))
    if state=='计划暂停' and not expired:
        return True, ('已记录暂停'+('，计划 '+profile['resume']+' 恢复' if profile['resume'] else '')), (
            '按计划保留售后、回款和异常消耗核对。'+('快照仍有在售商品，核对暂停范围。' if snap and snap[0] else ''))
    if expired:
        return True,'已到计划恢复日','店主重新确认经营状态，再核验在售、配送范围和买家端下单路径。'
    if not snap:
        return True,'近两天缺完整商品快照','先同步商品状态，核实主力规格在目标区域是否可购。'
    if not snap[0]:
        if state=='已确认可购买':
            return True,'可购反馈与在售快照冲突','按相同店铺、商品和时点复核快照，先排除数据错误。'
        return True,'快照内没有在售商品',('先确认是否计划暂停。' if state=='待确认' else '')+'若应正常营业，查平台通知、主力款上架状态和买家端配送限制。'
    return False,'已观察到在售商品','复查主力款配送范围、库存和下单路径，再对比相同星期的流量。'


def proven(rows,days,supplements=()):
    """Exclude entire unverified days, retaining honest subset coverage."""
    grouped=groups(rows,lambda r:r[0])
    result=[]
    good=set()
    for d,x in days.items():
        subset=grouped[d]
        if (not x['available'].get('dealEvidence') or x.get('incomeEstimated') or
                x.get('detailOrders')!=len(subset) or total(subset,10)!=x.get('income') or
                len({r[1] for r in subset})!=len(subset) or
                any(not r[1] or not r[2] or not r[3] or type(r[6]) is not int or r[6]<=0 or r[12]=='成交估算'
                    for r in subset)):
            continue
        result.extend(r for r in subset if r[1] not in supplements)
        good.add(d)
    return result,good


_SIZE=re.compile(r'(?<![\d.])(\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百千万半][零〇一二两三四五六七八九十百千万半点]*)(公斤|千克|斤|kg|克|g|毫升|升|ml)(?![a-z])')
_CODE=re.compile(r'(sku|规格号|商品\s*id)\s*[：:#]?\s*([a-z0-9_-]+)')
_DIGITS=str.maketrans('零〇一二两三四五六七八九','001223456789')


def _size_token(match):
    amount,unit=match.groups()
    if amount=='半':
        amount='0.5'
    elif not amount[0].isdigit():
        # Parse the complete token. Unsupported forms keep their exact
        # spelling, so a failed conversion cannot silently match all rows.
        digits=amount.translate(_DIGITS)
        if re.fullmatch(r'(?:[1-9]千)?(?:0?[1-9]百)?(?:0?[1-9]?十)?0?[1-9]?(?:点[0-9]+)?',digits):
            whole,_,fraction=digits.partition('点')
            parts=re.findall(r'([1-9]?)([千百十])',whole)
            n=sum(int(v or '1')*{'千':1000,'百':100,'十':10}[k] for v,k in parts)
            if whole and whole[-1].isdigit():
                n+=int(whole[-1])
            amount=str(n)+('.'+fraction if fraction else '')
    if '.' in amount:
        amount=amount.rstrip('0').rstrip('.')
    return amount+unit


def without_identifiers(text):
    """Do not read a size or a calendar day inside a product code."""
    return _CODE.sub('、',text.lower())


def _filters(text):
    text=text.lower()
    # A SKU ending with a digit must not swallow the following size.
    sizes=''.join(without_identifiers(text).split())
    codes=_CODE.findall(text)
    return ({_size_token(m) for m in _SIZE.finditer(sizes)},
            {value for kind,value in codes if kind.startswith('商品')},
            {value for kind,value in codes if not kind.startswith('商品')})


def selector(text):
    """Canonical query filters only, with no merchant facts or free-form prose."""
    sizes,goods,skus=_filters(text)
    return '、'.join(sorted(sizes)+['商品id:'+code for code in sorted(goods)]
                    +['sku:'+code for code in sorted(skus)])


def locate(rows,question):
    """Match explicit SKU, exact spec or independent weight tokens, never fuzzy-match another size."""
    sizes,goods,skus=_filters(question)
    if not sizes and not goods and not skus:
        return rows,''
    def wanted(r):
        if (goods and r[2].lower() not in goods) or (skus and r[3].lower() not in skus):
            return False
        return not sizes or sizes.intersection(_filters(str(r[5] or ''))[0])
    return [r for r in rows if wanted(r)],selector(question)


def receipt_bridge(before,after):
    """Keep pack sizes separate. Round only the aggregate volume effect, with a residual for price."""
    if not before and not after:
        return None
    def pack(r):
        return (r[2],r[3],r[6])
    old,new=groups(before,pack),groups(after,pack)
    volume=Fraction()
    appearing=disappearing=0
    diffs=Counter()
    sizes=defaultdict(Counter)
    labels={}
    for k in sorted(old.keys() | new.keys()):
        a,b=old[k],new[k]
        prior,current=total(a,10),total(b,10)
        change=current-prior
        diffs[k[:2]]+=change
        sizes[k[:2]][k[2]]+=change
        row=(b or a)[0]
        labels[k[:2]]=str(row[5] or row[3])[:36]
        if a and b:
            volume+=Fraction(prior*(len(b)-len(a)),len(a))
        elif b:
            appearing+=current
        else:
            disappearing-=prior
    change=total(after,10)-total(before,10)
    if sum(diffs.values())!=change:
        return None
    focus=min(diffs,key=diffs.get) if change<0 else max(diffs,key=diffs.get)
    if change==0:focus=max(diffs,key=lambda k:abs(diffs[k]))
    qty=max(sizes[focus],key=lambda q:abs(sizes[focus][q]))
    quantity=cohorts.rounded(volume)
    price=change-quantity-appearing-disappearing
    effects=[quantity,price,appearing,disappearing]
    detail='，'.join(label+' '+delta(v) for label,v in zip(
        ('同规格同件数的单量','单均实收','仅本期组合','仅上期组合'),effects))
    note=(f'两期成交实收变化 {delta(change)}。{detail}。'
          f'{labels[focus]} 合计变化 {delta(diffs[focus])}，其中每单 {qty} 件变化 {delta(sizes[focus][qty])}。'
          '组合按规格与每单件数区分，只在一期出现不能证明上架或下架。')
    return dict(change=change,effects=effects,sku=focus[1],largest=diffs[focus],detail=note)


def payment_card(add,days,n):
    valid=[d for d in sorted(days) if days[d]['available'].get('trade') and verified_payment(days[d])]
    pending=[d for d in sorted(days) if d not in valid]
    coverage=f'全店 · 双向核实 {len(valid)}/{n} 天'
    basis='按支付日追到成团或未成交退款，按成交日反查原支付日。未成交退款不计售后损失。'
    review='下次同步复查待成交结果，比较相同星期、相同活动条件下的支付后成团情况。'
    note=''
    amounts=[d for d in pending if (days[d].get('payment') or {}).get('amountDelta')]
    audit_action=''
    if amounts:
        same_count=sum(days[d]['payment']['orderDelta']==0 for d in amounts)
        date=max(amounts,key=lambda d:abs(days[d]['payment']['amountDelta']))
        p=days[date]['payment']
        counts=('支付单数待核' if p['orderDelta'] is None else f'支付单数均为 {p["paidOrders"]} 单'
                if p['orderDelta']==0 else f'日报 {p["reportedOrders"]} 单，支付明细 {p["paidOrders"]} 单')
        note=(f'{len(amounts)} 天支付金额待核，其中 {same_count} 天支付单数相符。'
              f'金额差异最大日 {date}，{counts}，日报支付额 {cash(p["reportedAmount"])}，'
              f'按支付时间订单合计 {cash(p["paidAmount"])}，明细减日报 {delta(p["amountDelta"])}。'
              '差额原因待核，不补差入账。')
        audit_action=(f'系统将按支付时间复查 {date} 的订单、买家实付、平台优惠券等优惠和实际回款。'
                      '在核实前保留两份原始金额，差额不计入利润。')
    elif pending:
        date=max(pending,key=lambda d:sum((days[d].get('payment') or {}).get(k) or 0
                                         for k in ('pending','other','missingPayment')))
        p=days[date].get('payment') or {}
        counts='、'.join(f'{label} {p[k]} 单' for k,label in (
            ('pending','待成交'),('other','状态未知'),('missingPayment','成交缺支付时间')) if p.get(k))
        note=f'{date} '+(counts or p.get('reason') or '支付时间或成交明细待补采')+'，暂不解释该日差额。'
    if not valid:
        add(19,basis,audit_action or '系统会在同步时复查支付日报、订单报表和成交明细。',review,
            status='待核',sample=coverage,fact='尚无完整核实的支付批次，支付与成交单数之差不能视为流失。',
            evidence=note+'未成交退款不计售后损失。')
        return
    def count(key):return sum(days[d]['payment'][key] for d in valid)
    paid=sum(days[d]['reportedOrders'] for d in valid)
    deals=sum(days[d]['detailOrders'] for d in valid)
    same,later,prior,returned=map(count,('sameDay','laterDeals','priorPaid','noDealRefunds'))
    fact=(f'仅已核 {len(valid)} 天，支付 {paid} 单，其中当日成团 {same} 单、后续成团 {later} 单、'
          f'未成交退款 {returned} 单。按成交日共 {deals} 单，其中以前支付、本日成团 {prior} 单。')
    evidence='未成交退款不计售后损失。'+note
    action='跨日成团按实际成交日核实订单实收，不按支付与成交的单数差调整预算。'
    if returned:
        peak=max(valid,key=lambda d:days[d]['payment']['noDealRefunds'])
        sample=days[peak]
        evidence+=(f'{peak} 未成交退款最多，{sample["payment"]["noDealRefunds"]}/{sample["reportedOrders"]} 单。'
                   '需核对活动条件和等待时长，不能据此确定原因。')
        action=f'先抽查 {peak} 的未成交退款，按活动入口核对拼团时限和取消时间，暂不将退款单数折算成损失。'
    add(19,basis,audit_action or action,review,status='待核' if len(valid)!=n else '关注' if returned else '稳定',
        sample=coverage,fact=fact,evidence=evidence)


def extend(report,folder,mid,info,items,stock,question='',*,supplements=()):
    today=date.fromisoformat(info['today'])
    start,end=map(date.fromisoformat,(report['first'],report['last']))
    n=(end-start).days+1
    ledger=book.read(folder,mid)
    profile=ledger['profile']
    current=report['totals']['current']
    prior=report['totals']['prior']
    days={r['day']:r for r in info['days'] if report['first']<=r['day']<=report['last'] and r['day']<info['today']}
    rows,good=proven(items,days,supplements)
    rows,focus=locate(rows,question)
    report['focus']=focus
    insights=[]
    coverage=f'核实成交 {len(good)}/{n} 天'
    sample=coverage+f' · {len(rows)} 笔'+('实物订单' if supplements else '')+(' · '+focus if focus else '')
    def add(num,basis,action,check,*,status='样本不足',fact='本期缺少可比样本。',evidence='',
            sample=sample,query='',**extra):
        name,path,owner,stop=RULES[num]
        insights.append(dict(id=num,name=name,target=path,status=status,sample=sample,query=query,
                             fact=fact,basis=basis,evidence=evidence,action=action,check=check,impact=None,**extra))

    try:
        snap=snapshot(folder,mid,today)
    except (sqlite3.Error,ValueError,TypeError):
        snap=None
    hold,reason,action=operating(profile,snap,today)
    proof=f'{snap[2]} 完整快照，{snap[1]} 个商品中 {snap[0]} 个在售。' if snap else ''
    # Use two contiguous three-week windows ending on the latest verified sales and traffic day.
    recent={date.fromisoformat(d['day']):d for d in info['days'] if d['day']<str(today) and
            d['available'].get('dealEvidence') and d['available'].get('traffic') and type(d.get('uv')) is int}
    if recent:
        hi=max(recent)
        history=[recent.get(hi-i*DAY) for i in reversed(range(42))]
        if all(history) and hi>=today-2*DAY:
            def pair(k):
                return ' → '.join(str(sum(x[k] for x in g)) for g in (history[:21],history[21:]))
            proof+=f'截至 {hi}，前后各21天访客 {pair("uv")} 人次，成交 {pair("detailOrders")} 单。'
    add(18,'当前快照无法回溯历史上架时间。',action,'下次同步复核完整商品数和实际可购性。',status='关注' if hold else '稳定',
        sample='最新状态 · '+profile['state'],fact=reason+'。'+proof,evidence='经营目标为'+profile['goal']+'。库存数量不能证明买家可下单。')
    payment_card(add,days,n)
    matched={}
    if rows and start<=today-21*DAY:
        try:
            until=min(end+7*DAY,today-DAY)
            src=cohorts.evidence(folder,mid,str(start),str(until),str(today))
            saving=re.findall(r'(?:节省|省下|省|节约)\s*(\d{1,6}(?:\.\d{1,2})?)\s*元(?!/斤)',question)
            from decimal import Decimal
            if len(good)==n:
                future={x['day']:x for x in info['days'] if str(end)<x['day']<=str(until)}
                valid,later_days=proven(items,future,supplements)
                matched[20]=cohorts.rapid(rows,src,valid,good|later_days)
            matched[21]=cohorts.bundles(rows,src,int(Decimal(saving[0])*100) if len(saving)==1 else None)
        except (sqlite3.Error,ValueError,OSError):
            pass
    add(20,'同规格单件、同实付/实收/平台优惠。成交后5分钟内申请且21天内未发货退款成功。每组至少50笔。',
        '还原分界日前后活动、拼团条件与流量入口，先查有变更记录的项。对照时固定价格、库存和配送承诺。',
        '先看申请率，再等21天核对最终退款和有效发货。按入口与星期复算。',
        **(matched.get(20) or dict(fact='尚无满足21天观察期、时间可匹配的两组同价订单，或选期成交未核齐。')))
    add(21,'同规格共同成交日，已履约单成交日起45个自然日的交易收入、券结算及退款净额。至少3个共同日、每组20笔。',
        '分别抽查单件、双件各20笔运单，把少付的运费和包材减去分包、续重和补寄成本，再与两种门槛比较。',
        '固定地区和促销条件，复核实际节约与每千访客贡献。可追问“每笔双件节省3元划算吗”。',
        **(matched.get(21) or dict(fact='缺可匹配的单件与双件已履约订单，或连续45天账单尚未齐备。')))
    if current['spend'] and all(type(d.get('adNet')) is int for d in days.values()):
        spend=current['spend']
        net=sum(d['adNet'] for d in days.values())
        later=sum(d['adNet'] for d in days.values() if d['spend']==0)
        missing=[d.get('unassigned') for d in days.values()]
        un=sum(missing) if all(type(v) is int for v in missing) else None
        cap=profile['budget']
        over=cap is not None and any(d['spend']>=cap for d in days.values())
        blocked=over or un!=0 or later!=0 or any(d.get('adStatus')!='金额相符' for d in days.values())
        add(22,'全店消耗 ÷ 净归因额。假设归因全部新增、无跨期、口径一致，仅作必要门槛。',
            '抽查零消耗仍有归因的日期与投放计划，再按同款同周期留一组不调预算。' if blocked else
            '核对扣除履约和退款后的投前贡献率，保留同款对照组验证真实增量。',
            '同归因窗口到期看增量贡献减新增消耗。'+('有日期达到所设日预算。' if over else ''),
            fact=f'消耗 {cash(spend)}，净归因 {cash(net)}，'+(f'需投前贡献率至少 {rate(spend,net)} 才能覆盖消耗。' if net>0 else '净归因非正，无法计算覆盖门槛。'),
            evidence=f'零消耗日仍归因 {cash(later)}，未分到商品的差额 {cash(un)}。'+('先不加投。' if blocked else '净归因不能代替增量。'),
            status='关注' if blocked or net<=spend else '稳定',sample='全店选期')
    else:
        add(22,'消耗与净归因同口径。','核对消耗与效果报表。','只看核齐的归因窗口。',sample='全店选期',
            fact='全店选期消耗为零，无法验证加投效果。' if current['spend']==0 else '推广消耗或效果尚未核齐。')
    packs=groups([r for r in rows if r[6]==1 and type(r[8]) is int and type(r[9]) is int],lambda r:(r[2],r[3]))
    if packs:
        g=max(packs.values(),key=lambda v:(len(v)>=20,total(v,9),len(v)))
        covered=sum(x[9]>0 for x in g)
        avg=int(div(total(g,9),len(g)))
        add(23,'同一规格单件。假设商家实收和其它优惠不变，平台优惠全部退出。',
            '对照同款有券与无券的曝光、支付和退款，先核实券由谁承担。','活动结束后看实付与支付转化是否同步变化，分渠道复看。',
            fact=f'{g[0][5] or g[0][3]} 平台优惠覆盖 {rate(covered,len(g))}，若全部退出，平均到手价静态增加 {cash(avg)}。',
            evidence=f'实付均值 {cash(div(total(g,8),len(g)))}，实收均值 {cash(div(total(g,10),len(g)))}。未预测转化变化。',
            status='样本不足' if len(g)<20 else '关注' if covered*2>=len(g) else '稳定',query=g[0][3],sample=f'{coverage} · {len(g)} 笔')
    else:
        add(23,'只比较同规格单件。','补齐实付与平台优惠。','核对官方订单明细。')
    a,b=current['uv'],prior['uv']
    x,y=current['buyers'],prior['buyers']
    if all(type(v) is int for v in (a,b,x,y)) and a and b and 0<=x<=a and 0<=y<=b:
        traffic=int(div((a-b)*y,b))
        conv=x-y-traffic
        add(24,'按上期买家/访客比率固定，先替换访客，再分配转化差。','优先核对主力款在售、来源和展现，再查点击。' if traffic<conv else
            '优先核对同款优惠、配送与库存，再按相同渠道验证。','同星期对照买家、支付及最终发货，不用人次推算订单损失。',
            fact=f'全店买家 {y} → {x} 人次，访客变化对应 {traffic:+d} 人次，转化变化对应 {conv:+d} 人次。',
            evidence=f'两期访客 {b} → {a} 人次，转化率 {rate(y,b)} → {rate(x,a)}。为算术拆解，无法证明因果。',
            status='关注' if min(traffic,conv)<0 else '增长' if x>y else '稳定',sample='全店两期')
    else:
        add(24,'按访客、转化拆解。','确认两期都有人次且口径一致。','核对访客日报。',sample='全店两期')
    fulfilled=[r for r in rows if r[12] in ('已收货','已发货','已发货，退款成功','已收货，退款成功')]
    if fulfilled and total(fulfilled,10)>0:
        g=max(groups(fulfilled,lambda r:(r[2],r[3])).values(),key=lambda v:total(v,10))
        share=rate(total(g,10),total(fulfilled,10))
        profit=None if any(total(g,i) is None for i in (11,14,15,16)) else total(g,10)-sum(total(g,i) for i in (11,14,15,16))
        cost='成本或售后未核齐，不能估算单均毛利。' if profit is None else f'扣除关联售后，单均毛利 {cash(div(profit,len(g)))}，未扣公共费用及投放。'
        cost=f'单均实收 {cash(div(total(g,10),len(g)))}。'+cost
        add(25,'已履约含发货后退款，按原始成交实收选主力规格。采购试算按每件，不假设未来销量。',
            '先拿同等级、含税到仓报价和实际可消化库存量，再比账期与次品率。','按实际入库批次复核单位成本、退货和库存占用。',
            fact=f'{g[0][5] or g[0][3]} 已履约 {len(g)} 单、{total(g,6)} 件，实收 {cash(total(g,10))}，占所核履约实收 {share}。',
            evidence=cost+f'假设每件采购价降低 ¥0.10，等量静态少支出 {cash(10*total(g,6))}。',
            sample=sample,status='关注' if profit is None or profit<0 or total(g,10)*2>=total(fulfilled,10) else '稳定',
            query=g[0][3],quantity=total(g,6))
    else:
        add(25,'已履约单中按规格汇总。','请选有成交的历史窗口，或核对商品规格。','复核实际履约状态。')
    market(add,ledger['observations'],days,rows,stock,today,start,end,folder,mid)
    if focus:
        report['focusedCount']=len(rows)
        report['focusedSkus']=len({(r[2],r[3]) for r in rows})
    if question:
        report['research']=research(days,good,rows)
    if len(good)==n:
        previous={r['day']:r for r in info['days'] if report['priorFirst']<=r['day']<=report['priorLast']}
        prior_rows,prior_days=proven(items,previous,supplements)
        prior_rows,_=locate(prior_rows,question)
        bridge=receipt_bridge(prior_rows,rows) if len(prior_days)==n else None
        if bridge:
            if supplements:
                bridge['detail']='仅比较实物商品，不含补差价。'+bridge['detail']
            if question:
                report['research']['实收变化']=(4,bridge['detail'])
            if not focus:
                contribution=next(c for c in report['cards'] if c['id']==4)
                contribution['evidence']+=bridge['detail']
                contribution['receiptBridge']=bridge
                if bridge['change']<0:
                    contribution['action']=('在商品明细筛选 SKU '+bridge['sku']+'，核对两期同件数订单、实收和退款。'
                                            '单量变化先查访客与在售，单均实收变化先查优惠和活动。')
                    contribution['query']=bridge['sku']
                    contribution['target']='products.items'
                    if contribution['status'] in ('稳定','增长','样本不足'):contribution['status']='关注'
    all_cards=report['cards']+insights
    for c in all_cards:
        i=c['id']
        _,_,owner,stop=RULES[i]
        c.update(owner=owner,stop=stop,priority=60)
        if i==18 and hold:
            c['priority']=0
        elif i==17 and c['status']=='待核':
            c['priority']=9
        elif i in GOAL[profile['goal']]:
            c['priority']=10+GOAL[profile['goal']].index(i)
        elif i in (20,22,11,14,10,19):
            c['priority']=20+(20,22,11,14,10,19).index(i)
        if hold and i in GROWTH:
            c['priority']=100
            c['action']='复售并确认可购后再评估。'+c['action']
        if i==22 and hold:
            c['action']='先核对暂停期是否仍有有效投放，暂不加投。'
        if i>=26 and c['status'] in ('样本不足','待核'):
            c['priority']=100
    ledger['mall']=str(mid)
    report.update(insights=insights,book=book.display(ledger,info),hold=hold,coverage=coverage)
    return report


def research(days,good,rows):
    """Bounded, ordered aggregates for follow-up queries. No free SQL, order IDs or customer text."""
    result={}
    if not rows:
        return result
    cohorts_by_sku=groups(rows,lambda r:(r[2],r[3]))
    leaders=sorted(cohorts_by_sku.values(),key=lambda g:total(g,10),reverse=True)[:5]
    summaries=[]
    for i,g in enumerate(leaders,1):
        n=len(g)
        delivered=[r for r in g if r[12] in ('已收货','已发货','已发货，退款成功','已收货，退款成功')]
        count=total(delivered,6)
        description=f'规格{i} · {str(g[0][5] or "名称待核")[:36]} · 已核成交 {n} 笔，实收 {cash(total(g,10))}，已履约 {count} 件。'
        if delivered:
            description+=f'履约单均实收 {cash(div(total(delivered,10),len(delivered)))}。'
        summaries.append(description)
    result['规格排名']=(25,'按核实日的成交实收排序，含后续退款，不按利润排序。'+' '.join(summaries))
    ordered=groups(rows,lambda r:r[0])
    if len(good)>=2:
        by_volume=sorted(good,key=lambda d:(len(ordered[d]),d))
        low,peak=by_volume[0],by_volume[-1]
        result['成交波动']=(19,f'在 {len(good)} 个已核实日中，成交最低 {low} 有 {len(ordered[low])} 单，最高 {peak} 有 {len(ordered[peak])} 单。')
    if len(days)==len(good):
        by_status=groups([r for r in rows if r[12]],lambda x:x[12])
        result['履约去向']=(3,'成交批次的最新状态，未按支付日归组。'+'、'.join(
            f'{str(s)[:24]} {len(v)} 笔' for s,v in sorted(by_status.items(),key=lambda item:-len(item[1]))[:6]))
    return result


def _historical(observations,kind,start,end):
    # These older samples measure different things. Never merge them with platform benchmarks.
    old=next((s for s in observations if s['kind']==kind and str(start)<=s['day']<=str(end)),None)
    if not old:return ''
    value=f'{old["value"]/100:.2f}%' if kind=='同行支付转化率' else cash(old['value'])
    return f'历史记录 {old["day"]} {kind} {value}，口径不同，仅供回看。'


def _peer_card(add,folder,mid,today,start,end,history):
    try:
        rows=peer_daily.read(folder,mid,str(start),str(end))['rows'] if folder else []
    except (sqlite3.Error,OSError,ValueError):
        rows=[]
    day=max((r['day'] for r in rows),default=None)
    latest={r['metric']:r for r in rows if r['day']==day}
    pairs=[r for r in rows if r['metric']=='cfmUvRto' and r['own'] is not None and r['mean'] is not None]
    selected=(end-start).days+1
    details=dict(day=day,checked=max((r['checked'] for r in rows),default=None),
                 rows=rows,comparableDays=len(pairs),selectedDays=selected)
    basis='拼多多流量看板的全店成交转化率，按日对比同行同层均值和优秀值。支付转化率另算。'
    sample=f'全店 · 成交转化可比 {len(pairs)}/{selected} 天'
    check='下次同步后按相同星期、同一流量入口复核访客、成交转化和履约贡献。'
    status='样本不足'
    action='下次店铺流量同步时自动复查，先不按同行差距调整价格和投放。'
    fact='选期内暂无已发布的同行同层数据。'
    evidence=''
    if day:
        def fmt(value,ratio=False):
            if value is None:return '待核'
            return f'{value:.2%}' if ratio else str(value)
        def trio(key):
            return ' / '.join(fmt(latest.get(key,{}).get(k),key=='cfmUvRto') for k in ('own','mean','excellent'))
        ratio=latest.get('cfmUvRto',{})
        uv=latest.get('uv',{})
        uv_gap=(uv['own']-uv['mean']) if uv.get('own') is not None and uv.get('mean') is not None else None
        evidence=f'本店 / 同层均值 / 同层优秀值，访客数 {trio("uv")}，浏览量 {trio("pv")}。'
        if pairs:
            below=sum(r['own']<r['mean'] for r in pairs)
            evidence+=f'{len(pairs)} 个可比日中有 {below} 天成交转化低于同层均值。'
        fact=f'{day} 全店成交转化率（本店 / 同层均值 / 同层优秀值）为 {trio("cfmUvRto")}。'
        if ratio.get('own') is None or ratio.get('mean') is None:
            reason={'zero_uv':'本店访客为零','invalid_ratio':'本店转化率超出有效范围',
                    'missing_uv':'本店访客待核','missing_ratio':'本店转化率待核'}
            fact+=reason.get(ratio.get('reason'),'缺同口径转化数据')+'，不作转化差距比较。'
        else:
            gap=100*(ratio['own']-ratio['mean'])
            fact+=f'本店与同层均值相差 {gap:+.2f} 个百分点。'
            status='关注' if gap<0 or (uv_gap is not None and uv_gap<0) else '稳定'
            if uv_gap is None:
                action='先核实访客规模，再按相同入口对照主力款成交转化，暂缓调价。'
            elif uv_gap<0 and gap<0:
                action='访客和转化均低于同层均值。先核对主力款库存与配送，再分入口查曝光和点击，暂缓加投。'
            elif gap<0:
                action='访客不低于同层均值，优先查转化。固定入口和售价，对照主力款券门槛与配送承诺，每次只改一项。'
            elif uv_gap<0:
                action='转化不低于同层均值，优先查获客。先固定售价，按入口对比主力款曝光与点击，保留原主图作对照。'
            else:
                action='访客与成交转化均不低于同层均值。维持当前条件，核对退款和推广后的单均贡献，再评估扩量。'
        if day<str(min(today-DAY,end)) or day<str(today-7*DAY):
            status='待核'
            reason='最新样本距今超过7天' if day<str(today-7*DAY) else '选期末数据不完整'
            fact+=reason+'，仅供历史复盘。'
            action='等同层数据自动更新后再复核，暂缓按旧差距调整投放或价格。'
    add(26,basis,action,check,status=status,fact=fact+history,evidence=evidence,sample=sample,peer=details)


def _competition_card(add,folder,mid,today,start,end,history):
    empty=dict(day=None,checked=None,keyword='',rows=[],state='missing')
    try:
        data=competition.read(folder,mid,str(start),str(end)) if folder else empty
    except (sqlite3.Error,OSError,ValueError):
        data=dict(empty,state='unavailable')
    day=data['day']
    outside=bool(day and not str(start)<=day<=str(end))
    prices=[r['cents'] for r in data['rows'] if r['related'] is True and type(r['cents']) is int and r['cents']>0]
    details=dict(data,outsidePeriod=outside,relatedCount=len(prices))
    basis='拼多多机会商品快照。标题命中品类仅作初筛，无法确认同款同规格。'
    check='核对相同净含量、件数、配送地区、券门槛及运费后，再比较买家实付和本店履约贡献。'
    evidence='展示价不能代表成交价、券后到手价或行业均价，热度不能换算成销量。'
    sample='拼多多机会商品'
    status='样本不足'
    action='随店铺同步自动复查，先用本店已核实的成本和实收判断让利上限。'
    fact='暂未获取机会商品快照。'
    if day:
        sample+=f' · 标题相关 {len(prices)}/{len(data["rows"])}'
        fact=f'{day} '+('选期外快照，' if outside else '')
        if prices:
            shown=cash(min(prices))
            if min(prices)!=max(prices):shown+=' 至 '+cash(max(prices))
            fact+=f'{len(prices)} 个标题命中品类的机会商品，展示价 {shown}。'
            status='待核'
            action='先从标题相关的样本中筛出相同净含量和件数，再核对券后含运费价格，暂不跟价。'
        else:
            fact+='没有命中品类的有效展示价，其他商品不参与比较。'
        if outside or day<str(today-7*DAY):
            fact+='仅供参考，不用于判断选期内的价格竞争力。'
            action='等待选期内同条件样本，不用这次快照调整价格。'
    if data['state']=='unavailable':
        status='待核'
        fact+='本次未能更新，等待下次授权同步。'
    add(27,basis,action,check,status=status,fact=fact+history,evidence=evidence,sample=sample,
        competition=details)


def market(add,observations,days,rows,stock,today,start,end,folder=None,mid=None):
    _peer_card(add,folder,mid,today,start,end,_historical(observations,'同行支付转化率',start,end))
    _competition_card(add,folder,mid,today,start,end,_historical(observations,'竞品到手价',start,end))
    basis='同一来源、同规格用量和相同条款的每件原料到仓价。'
    check='再取同口径样本复核，单次记录不能代表行业走势。'
    s=next((s for s in observations if s['kind']=='原料到仓价' and str(start)<=s['day']<=str(end)),None)
    if not s:
        add(28,basis,'核对供应商的含税、运费和交期条款。',check,fact='选期内缺少原料到仓价记录。',sample='商家录入')
    else:
        d=s['day']
        series=[z for z in observations if z['day']<d and all(z[k]==s[k] for k in ('kind','source','sku','match'))]
        evidence=f'{s["source"]} · {s["match"]}。'
        status='待核'
        fact=f'{d} 原料到仓价 {cash(s["value"])}。'
        if series:
            evidence+=f'上次同条件记录 {series[0]["day"]} 为 {cash(series[0]["value"])}。'
            diff=s['value']-series[0]['value']
            fact+=f'每件报价变化 {delta(diff)}。'
            status='关注' if diff else '稳定'
        else:
            fact+='缺少同口径对照。'
        if (today-date.fromisoformat(d)).days>7:
            status='待核'
            fact+='超过7天，仅供历史复盘。'
        add(28,basis,'重新询价，并复核含税、损耗与运输条款。',check,fact=fact,evidence=evidence,
            sample='选期最近一条 · 商家录入',query=s['sku'],status=status)
    if any(re.search('白砂糖|白糖|蔗糖',str(r[3])+' '+str(r[4])) for r in stock) or any('白砂糖' in str(r[5]) for r in rows):
        ref=market_reference.latest(today)
        if ref and today-date.fromisoformat(ref['day'])<=45*DAY:
            previous=ref['previous']
            if previous is None:
                comparison='新年度首次预测，没有同年度上月区间可比。'
                status='样本不足'
            else:
                comparison=f'上月预测区间为每吨 {previous[0]:,} 至 {previous[1]:,} 元。'
                status='关注' if [ref['low'],ref['high']]!=previous else '稳定'
            add(29,'农业农村部 CASDE 年度预测。','用预测区间做采购压力测试，另取当前产地同等级含税到仓报价。','下期发布时重核预测与报价方向。',
                fact=f'{ref["period"]} 年度国内食糖价格预测区间为每吨 {ref["low"]:,} 至 {ref["high"]:,} 元。',
                evidence=comparison+'不能代替云南、广西现货。',
                sample='行业资料 · '+ref['day'],status=status,
                url='https://'+market_reference.HOST+market_reference.ROOT+ref['path'])
        else:
            add(29,'仅使用注明发布日期的行业资料。','查阅最新供需平衡表并更新报价。','核实产地与等级。',fact='没有时效内的食糖行业资料。',sample='行业资料')
