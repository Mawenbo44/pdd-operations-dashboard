"""Read-only product drafts, per-order pricing and supplier comparisons.

Money is integer fen. Rates are basis points of price less merchant discount.
Neither the model nor this module writes shop costs, listings or purchase orders.
"""
import datetime as dt
import http.client
import json
import re
import unicodedata
from concurrent.futures import TimeoutError as WaitTimeout

from business_ledger import TZ

BPS=10_000
MAX_FEN=9_999_999_999
MAX_QTY=1_000_000
TEXT={'name':120,'category':100,'brand':80,'origin':100,'materials':250,
      'description':1500,'sku':160,'logistics':240}
NUMBER={'units':'每单件数','cost':'每件采购价','shipping':'每单运费','pack':'包装费',
        'ad':'推广费','risk':'风险预留','feeBps':'平台费率','targetBps':'目标利润率',
        'price':'整单标价','promo':'商家优惠','stock':'可售库存'}
RATE={'feeBps','targetBps'}


def _text(value,limit,required=False):
    if value is None:value=''
    if not isinstance(value,str) or len(value)>limit:
        raise ValueError('请检查文字字段的类型和长度')
    text=' '.join(value.split())
    if any(unicodedata.category(c) in ('Cc','Cs','Cf') for c in text) or '<' in text or '>' in text:
        raise ValueError('资料中不能含有标记或不可见字符')
    if required and not text:raise ValueError('请填写必要的商品名称或供应商信息')
    return text


def _int(value,label,minimum=0,maximum=MAX_FEN):
    if value is None:return None
    if type(value)!=int or not minimum<=value<=maximum:
        raise ValueError(f'{label}须为 {minimum} 至 {maximum} 的整数')
    return value


def _clean(data):
    if not isinstance(data,dict) or data.keys()-TEXT.keys()-NUMBER.keys():
        raise ValueError('商品资料字段不正确')
    p={k:_text(data.get(k),size,k=='name') for k,size in TEXT.items()}
    for k,label in NUMBER.items():
        upper=BPS if k in RATE else MAX_QTY if k in ('stock','units') else MAX_FEN
        p[k]=_int(data.get(k),label,int(k=='units'),upper)
    if p['price'] is not None and p['promo'] is not None and p['promo']>p['price']:
        raise ValueError('商家优惠不能超过整单标价')
    return p


def _ceil(a,b):
    return (a+b-1)//b


def _floor_price(total,fee,goal):
    """Lowest achievable receipt. Reserve fees and profit separately to the fen."""
    if None in (total,fee,goal) or fee+goal>=BPS:return None
    start=max(int(goal>0),_ceil(total*BPS,BPS-fee-goal))
    # Two independently rounded reserves can add one fen. At the next multiple
    # of 10000 there is no rounding, so the search is bounded even at 99.99%.
    for receipt in range(start,start+BPS):
        if receipt-_ceil(receipt*fee,BPS)-total>=_ceil(receipt*goal,BPS):
            return receipt


def _offer_window(total,fee,goal,price,promo):
    """Target list price and continuous discount cap, in fen.

    The first feasible receipt can have a later neighbour that fails. Retain
    the safe interval containing the quoted price, then, if necessary, move
    the target up until every discount from zero through promo works.
    """
    first=_floor_price(total,fee,goal)
    if first is None:return None,None
    # A free order has no margin denominator and cannot pass publication.
    first=max(1,first)
    # ceil(a)+ceil(b) <= ceil(a+b)+1. Above this bound every receipt
    # qualifies, so even a very large price/discount costs <= 10000 checks.
    end=_ceil((total+1)*BPS,BPS-fee-goal) if fee and goal else first
    lowest=first
    for x in range(min(price if price is not None else first,end-1),first,-1):
        if x-_ceil(x*fee,BPS)-total<_ceil(x*goal,BPS):
            lowest=x+1
            break
    limit=price-lowest if price is not None and price>=lowest else None
    if promo is None:return None,limit
    for x in range(max(first,price or 0)+1,end):
        if x>lowest+promo:break
        if x-_ceil(x*fee,BPS)-total<_ceil(x*goal,BPS):
            lowest=x+1
    return lowest+promo,limit


def _ad_limit(base,fee,goal,price,promo):
    """Largest per-order spend meeting the goal at *every* permitted checkout price."""
    if None in (base,fee,goal,price,promo) or fee+goal>=BPS or price<=promo:return None
    receipt=price-promo
    reserve=receipt-_ceil(receipt*fee,BPS)-_ceil(receipt*goal,BPS)
    if reserve<base:return None
    if promo and fee and goal:
        # Two ceilings differ from a single ceiling by at most one fen.
        # The single-ceiling remainder never decreases as receipt rises.
        # So the worst case is this reserve or exactly one fen lower.
        _,cap=_offer_window(reserve,fee,goal,price,None)
        if cap is None or cap<promo:reserve-=1
    return reserve-base if reserve>=base else None


def covers_offer(p,pricing,single,*,fixed=0):
    """Check both list prices again on edits, old drafts and approvals."""
    promo=p.get('promo')
    if any(type(x) is not int for x in (promo,single,p.get('price'),pricing.get('total'),
                                        p.get('feeBps'),p.get('targetBps'),fixed)):
        return False
    for price in (p['price'],single):
        if price<=promo:return False
        _,limit=_offer_window(pricing['total']+fixed,p['feeBps'],p['targetBps'],price,promo)
        if limit is None or limit<promo:return False
    return True


def _pricing(p,checks):
    missing=[label for k,label in NUMBER.items() if k!='stock' and p[k] is None]
    if missing:checks.append('试算缺少'+'、'.join(missing)+'。未填写的项目按未知处理。')
    cost,units,ad=p['cost'],p['units'],p['ad']
    rate,goal,price,promo=p['feeBps'],p['targetBps'],p['price'],p['promo']
    purchase=None if None in (cost,units) else cost*units
    parts=(purchase,p['shipping'],p['pack'],p['risk'])
    base=None if None in parts else sum(parts)
    total=None if None in (base,ad) else base+ad
    receipt=None if None in (price,promo) else price-promo
    fee=None if None in (receipt,rate) else _ceil(receipt*rate,BPS)
    net=None if None in (fee,total) else receipt-fee-total
    margin=None if not receipt or net is None else net*BPS//receipt
    even=_floor_price(total,rate,0)
    break_even=None if None in (even,promo) else even+promo
    target,max_promo=_offer_window(total,rate,goal,price,promo)
    if target is not None and target>max(1,_floor_price(total,rate,goal))+promo:
        checks.append('平台费和目标利润分别向上取整。目标标价与优惠上限已避开不达标的金额，优惠从零起逐分核验。')
    max_ad=_ad_limit(base,rate,goal,price,promo)
    if max_ad is None and None not in (base,fee,goal) and receipt and rate+goal<BPS:
        checks.append('即使取消推广，当前优惠范围内仍有价格达不到目标利润率，请复核售价和履约成本。')
    elif max_ad is not None and ad is not None and ad>max_ad and margin is not None and margin>=goal:
        checks.append('用足优惠时达标，但部分优惠金额下无法达标，请降低推广费或重新定价。')
    if None not in (rate,goal) and rate+goal>=BPS:
        checks.append('平台费率与目标利润率合计达到或超过 100%，无法给出可靠的目标价。')
    if receipt==0:checks.append('优惠后金额为零，无法计算利润率。')
    if net is not None and net<0:checks.append('当前方案预计单笔亏损，建议先复核商家优惠和每单支出。')
    elif None not in (margin,goal) and margin<goal:
        checks.append('按当前标价和优惠，单笔利润率低于目标。')
    if None not in (p['stock'],units) and p['stock']<units:
        checks.append('可售库存不足一单，请先确认可售数量。')
    pricing=dict(purchase=purchase,total=total,receipt=receipt,fee=fee,net=net,marginBps=margin,
                 breakEven=break_even,target=target,maxAd=max_ad,maxPromo=max_promo)
    if any(v is not None and abs(v)>2**53-1 for v in pricing.values()):
        raise ValueError('试算超出可精确显示范围，请检查件数、金额和费率')
    return pricing


# Copy is assembled only from supplied fields. No performance, quality,
# certification or delivery guarantee can be inferred from price or category.
_RISK=re.compile(
    r'全网|全平台|最低价|最便宜|最优|最好|最佳|最强|顶级|第一|首选|首家|唯一|独家|国家级|'
    r'百分百|100%|绝对|零风险|永久|承诺|保证|保真|假一赔|正品|官方|授权|旗舰店|'
    r'认证|专利|特供|专供|有机|绿色食品|无公害|[0零无]添加|无残留|纯天然|进口正宗|'
    r'治疗|治愈|疗效|药用|抗癌|降糖|降血|减肥|瘦身|防病|免疫力|抗炎|消炎|根治|'
    r'包邮|必达|秒发|发货承诺|限时|秒杀|销量|爆款|热销|好评率|返现|买一送|赠品|'
    r'[¥￥]|[\d.]+元|https?[:/]|www\.|@|微信|加微|加群|私聊|二维码|联系|电话|手机号|'
    r'\d{7,}|[A-Za-z0-9_-]{16,}|ignore.*instruction|prompt|指令|系统消息|提示词',re.I)
_LABEL={'name':'品名','brand':'品牌','sku':'规格','category':'类目','origin':'产地',
        'materials':'原料或材质','logistics':'物流说明','description':'商品说明'}
_TITLE=('brand','origin','name','sku','materials','category')
_BULLET=('sku','materials','origin','description','brand','logistics','category','name')
_LAYOUTS=(('brand','name','sku'),('origin','name','sku'),('name','sku','materials'),
          ('name','brand','origin','sku'),('category','name','sku'),('name','sku'),('name',))


def _facts(p,checks):
    facts={}
    omitted=[]
    for k,label in _LABEL.items():
        value=p[k]
        if not value:continue
        compact=re.sub(r'[\s·•*~_—-]+','',unicodedata.normalize('NFKC',value))
        if _RISK.search(compact):
            if k=='name':raise ValueError('请用商品本名，移除宣传承诺、联系方式或未经核实的表述')
            omitted.append(label)
            continue
        facts[k]=value
    if omitted:checks.append('暂不采用'+'、'.join(omitted)+'，请核实宣传承诺、联系方式或证明资料。')
    if 'sku' not in facts:checks.append('请按实物补充商品规格、净含量或包装数量。')
    if 'category' not in facts:checks.append('请核对当前店铺适用的商品类目和资质要求。')
    return facts


def _compose(facts,layouts,order):
    titles=[]
    for layout in layouts:
        parts=[]
        for k in layout:
            val=facts.get(k)
            if not val or val in parts:continue
            if k!='name' and val in facts['name']:continue
            if k!='name' and len(' '.join([*parts,val]+([] if facts['name'] in parts else [facts['name']])))>60:
                continue
            parts.append(val)
        title=' '.join(parts)
        if facts['name'] in parts and title not in titles:titles.append(title)
        if len(titles)==5:break
    bullets=[]
    used=set()
    for k in order:
        value=facts.get(k)
        if not value or value in used or len(value)>120:continue
        if k=='name' and bullets:continue
        bullets.append(_LABEL[k]+'　'+value)
        used.add(value)
        if len(bullets)==4:break
    description='\n'.join(_LABEL[k]+'　'+facts[k] for k in _LABEL if k in facts)
    return titles,bullets,description


_PROMPT="""设计拼多多商品标题和卖点展示方案。输入为商品大类、可用字段和字数，不能增加事实或卖点。
从 titleFields 选择字段，生成 2 至 4 种不同的标题组合，每组包含 name，优先照顾规格，尽量不超过 60 字。
从 bulletFields 选择 1 至 4 个重要属性，按买家决策顺序排列。每一组都不重复字段。仅输出 JSON 对象。
格式 {"titles":[["name","sku"],["brand","name","sku"]],"bullets":["sku","materials"]}。不要输出文案、解释或其他字段。"""


def _outline(facts):
    """No merchant text, private identifiers, prices, stock or raw field values."""
    text=facts.get('category','')+facts['name']
    kind='其他'
    for group,terms in (('食品','食糖|砂糖|食品|粮油|饮料|零食|水果|蔬菜'),
                        ('服饰','服饰|服装|上衣|裤|裙|鞋|帽'),
                        ('家居','家居|床品|餐具|厨具|收纳|清洁'),
                        ('园艺','鲜花|绿植|盆栽|园艺')):
        if re.search(terms,text):
            kind=group
            break
    spec=facts.get('sku','')
    shape='重量或容量' if re.search(r'\d\s*(?:斤|克|公斤|毫升|升|kg|ml|g)',spec,re.I) else '其他'
    return dict(group=kind,specType=shape,titleFields={k:len(facts[k]) for k in _TITLE if k in facts},
                bulletFields=[k for k in _BULLET if k in facts and len(facts[k])<=120])


def _plan(raw,outline):
    plan=json.loads(raw)
    if not isinstance(plan,dict) or set(plan)!={'titles','bullets'}:raise ValueError()
    titles,bullets=plan['titles'],plan['bullets']
    def valid(keys,choices,limit):
        return (isinstance(keys,list) and 1<=len(keys)<=limit
                and all(type(k)==str and k in choices for k in keys) and len(set(keys))==len(keys))
    if not isinstance(titles,list) or not 1<=len(titles)<=4:raise ValueError()
    if any(not valid(keys,outline['titleFields'],len(_TITLE)) or 'name' not in keys for keys in titles):
        raise ValueError()
    if not valid(bullets,outline['bulletFields'],4):raise ValueError()
    return titles,bullets


def _ask(outline,deadline):
    import shop_assistant as assistant
    provider,model,env=assistant.MODELS['standard']
    if provider!='deepseek':raise ValueError()
    key=assistant.configured_key(env)
    if not key:raise ValueError()
    payload=dict(model=model,max_tokens=400,stream=False,thinking={'type':'disabled'},
                 response_format={'type':'json_object'},messages=[
                     dict(role='system',content=_PROMPT),
                     dict(role='user',content=json.dumps(outline,ensure_ascii=False))])
    conn=http.client.HTTPSConnection('api.deepseek.com',timeout=min(5,assistant._remaining(deadline)))
    try:
        conn.connect()
        conn.sock.settimeout(assistant._remaining(deadline))
        conn.request('POST','/chat/completions',json.dumps(payload,ensure_ascii=False).encode(),
                     {'Content-Type':'application/json','Authorization':'Bearer '+key})
        response=conn.getresponse()
        if response.status!=200:raise ValueError()
        result=json.loads(response.read(65536))
    finally:
        conn.close()
    actual=assistant._confirmed_model(model,result.get('model'))
    choice=result['choices'][0]
    if choice.get('finish_reason')!='stop':raise ValueError()
    layouts,order=_plan(choice['message']['content'],outline)
    return layouts,order,actual


def _recommend(facts,workspace):
    import shop_assistant as assistant
    import time
    deadline=time.monotonic()+20
    if not assistant.permit(workspace):raise ValueError()
    pending=None
    try:
        pending=assistant._online.submit(_ask,_outline(facts),deadline)
        return pending.result(timeout=assistant._remaining(deadline))
    finally:
        if pending is None:assistant._slots.release()
        else:pending.add_done_callback(lambda _,release=assistant._slots.release:release())


def build(data:dict,*,ai=False,workspace='ops-product-drafts')->dict:
    """Draft from submitted attributes only. Optional AI can order fields, never invent copy."""
    if type(ai)!=bool:raise ValueError('请明确选择是否使用 AI')
    p=_clean(data)
    checks=[]
    facts=_facts(p,checks)
    pricing=_pricing(p,checks)
    layouts,order,model=(),(),None
    if ai and len(facts)>1:
        try:
            layouts,order,model=_recommend(facts,workspace)
        except (WaitTimeout,OSError,http.client.HTTPException,LookupError,ValueError,TypeError,
                AttributeError,RuntimeError):
            checks.append('未得到可核验的 AI 方案，已保留本地标题和卖点。')
    elif ai:checks.append('只有商品名称可用，未调用 AI。补充规格或产地后可重新生成。')
    titles,bullets,description=_compose(facts,(*layouts,*_LAYOUTS),(*order,*_BULLET))
    if len(titles[0])>60:checks.append('商品名称较长，请确认标题字数并手动精简，保留关键规格。')
    checks.append('发布前请对照实物、包装标签和授权资料核实文案。价格为单笔试算，不写入账本。')
    return dict(input=p,title=titles[0],titles=titles,bullets=bullets,description=description,
                checks=checks,pricing=pricing,generator='deepseek' if model else 'local',model=model)


_OFFER_TEXT={'id':128,'supplier':128,'product':160,'sku':160,'source':500,'valid':10}
_OFFER_NUM={'cost':('供应商单价',0,MAX_FEN),'moq':('起订量',1,MAX_QTY),
            'shipping':('本次运费',0,MAX_FEN),'lead':('交期天数',0,36500)}


def _offer(raw,qty,today):
    if not isinstance(raw,dict) or raw.keys()-_OFFER_TEXT.keys()-_OFFER_NUM.keys()-{'verified'}:
        raise ValueError('报价字段不正确')
    row={k:_text(raw.get(k),size,k in ('id','supplier','product')) for k,size in _OFFER_TEXT.items()}
    for k,limits in _OFFER_NUM.items():row[k]=_int(raw.get(k),*limits)
    verified=raw.get('verified',False)
    if type(verified)!=bool:raise ValueError('报价核实状态须为布尔值')
    valid=row['valid']
    expired=None
    if valid:
        try:
            day=dt.date.fromisoformat(valid)
            if day.isoformat()!=valid:raise ValueError()
        except ValueError:raise ValueError('报价有效期须是 YYYY-MM-DD 日期') from None
        expired=day<today
    checks=[]
    if expired:checks.append('报价已过期，请向供应商核实新价格和运费。')
    if not verified:checks.append('尚未核实供应商报价。')
    if not valid:checks.append('缺少报价有效期。')
    if not row['sku']:checks.append('缺少商品规格，不能判断是否同款。')
    if not row['source']:checks.append('缺少报价来源。')
    missing=[v[0] for k,v in _OFFER_NUM.items() if row[k] is None]
    if missing:checks.append('请核实'+'、'.join(missing)+'。')
    eligible=not checks
    state=('已过期' if expired else '待核实' if not verified else '缺有效期' if not valid
           else '可比较' if eligible else '资料不全')
    order=max(qty,row['moq']) if row['moq'] is not None else None
    excess=order-qty if order is not None else None
    if excess:checks.append(f'须多购 {excess} 件才能达到起订量，请核对库存和资金占用。')
    goods=None if None in (order,row['cost']) else order*row['cost']
    landed=None if None in (goods,row['shipping']) else goods+row['shipping']
    if landed is not None and landed>2**53-1:raise ValueError('本次采购金额超出精确显示范围')
    return dict(row,verified=verified,qty=qty,orderQty=order,excess=excess,
                landed=landed,unitCost=None if landed is None else _ceil(landed,order),
                demandCost=None if landed is None else _ceil(landed,qty),expired=expired,
                eligible=eligible,state=state,checks=checks,rank=None)


def compare(offers,qty:int)->list:
    """Compare only identical product/SKU groups, inclusive dates in Beijing time."""
    if _int(qty,'需求件数',1,MAX_QTY) is None:raise ValueError('请填写需求件数')
    if not isinstance(offers,list) or len(offers)>500:raise ValueError('请提供最多 500 条报价')
    today=dt.datetime.now(TZ).date()
    rows=[_offer(raw,qty,today) for raw in offers]
    if len({r['id'] for r in rows})!=len(rows):raise ValueError('报价编号重复')
    rows.sort(key=lambda r:(r['product'],r['sku'],not r['eligible'],
                            r['landed'] if r['eligible'] else 0,r['lead'] if r['eligible'] else 0,r['id']))
    previous=None
    for row in rows:
        if not row['eligible']:continue
        group=(row['product'],row['sku'])
        if previous!=group:rank=1
        else:rank+=1
        row['rank']=rank
        previous=group
    return rows
