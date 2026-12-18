"""Versioned, shop-local launch workflow. Rehearsal data cannot reach a live approval."""
import datetime as dt
import json
import re
import sqlite3

import launch_media
import launch_plans
import ops_center as ops
import ops_insights as insight
import ops_product as product
import ops_publish as publish
from business_ledger import stamp

require=ops.require
FIELDS={'brand','origin','materials','description','category','logistics'}
DAY=dt.timedelta(days=1)


def load(db,mid,ref=None):
    if not db.execute("select 1 from sqlite_master where type='table' and name='launch_runs'").fetchone():
        return []
    if ref is not None:
        rows=db.execute('select data from launch_runs where mid=? and id=?',(mid,ref))
    else:
        rows=db.execute('select data from launch_runs where mid=? order by rowid desc limit 30',(mid,))
    return [json.loads(r[0]) for r in rows]


def _save(db,mid,r):
    require(len(ops._dump(r))<300000,'方案内容过长，请缩小观察范围')
    db.execute("""create table if not exists launch_runs(
               mid integer,id text,data text,primary key(mid,id))""")
    db.execute('insert or replace into launch_runs values(?,?,?)',(mid,r['id'],ops._dump(r)))
    return r


def _memory(data,analysis):
    trials={t['id']:t for t in analysis['trials']}
    latest={x['experimentId']:x for x in analysis['learning']['rows'] if x.get('latest')}
    rows=[]
    for item in data['feedback']:
        trial=trials.get(item['experimentId'])
        report=latest.get(item['experimentId'])
        if not trial or not report or report['id']!=item['id']:continue
        rows.append(dict(goodsId=trial['goodsId'],title=trial['title'],stage=trial['stage'],
                         note=item['note'],verdict=item['verdict'],checked=item['checked'],
                         outcome=report['outcome'],changeBps=report['changeBps']))
    return rows


def _attach(folder,mid,runs,key):
    photos=launch_media.library(folder,mid) if runs else []
    by_key={p['key']:p for p in photos}
    for r in runs:
        r['photos']=[dict(by_key[k],src='/desk/v1/launch-photo?shop='+key+'&key='+k)
                     for k in r.get('photoKeys',[]) if k in by_key]


def page(folder,mid,data,analysis,runs,key):
    _attach(folder,mid,runs,key)
    for r in runs:
        if r.get('priceVersion')!=launch_plans.PRICE_VERSION:
            r['historicalPricing']=True
    # Preserve inputs and historical identities. Show improved coverage after
    # late reconciliations without silently shifting the 30-day observation window.
    refresh_replays(folder,mid,runs)
    return dict(runs=runs,memory=_memory(data,analysis),catalog=[
        dict(goodsId=r['goodsId'],title=r['title'],sku=r['spec'],price=r['price'],state=r['state'])
        for r in analysis['opportunities']],trials=analysis['trials'])


def refresh_replays(folder,mid,runs):
    if not any(r.get('replay') for r in runs):return
    stock,info,tables,_=insight._read(folder,mid)
    today=dt.date.fromisoformat(stamp()[:10])
    facts=insight._Facts(info,tables,today)
    known={item['goodsId'] for item in facts.catalog(stock)}
    for r in runs:
        old=r.get('replay')
        if not old:continue
        start=dt.date.fromisoformat(old['start'])
        expired=not 30<=(today-start).days<=89
        # A missing day must invalidate the cumulative values, not hide the
        # change in coverage. Never silently present a stored result as current.
        t=insight._trial(facts,old,set() if expired else known)
        if expired or old['goodsId'] not in known or not info.get('days'):
            reason='原观察期已超出可复核范围' if expired else '本店原商品或报表暂不可读'
            t.update(stale=True,status='待核',nextDay=None,stages=[],gaps=[reason],
                     evidence=reason+'。',action='暂停参考原结论，请先核对历史资料。',
                     basis='历史回放已失效，原方案时间 '+str(r.get('asOf') or '待核')+'。')
        else:
            t['basis']='本店历史商品回放，覆盖整款各规格。原窗口按现有报表复核，不能代表新品收益。'
        r['replay']=t
        r['lessons']=[t['evidence']+' '+t['action'] if old['evidence'] in s else s for s in r.get('lessons',[])]


def _replay_limits(r):
    sku=(r.get('variants') or r['plans'][1]['skus'])[0]
    amount=r['input']['daily']
    base=sku.get('price')
    promo=sku.get('promo')
    limit=sku.get('maxAd')
    bps=None
    if limit is not None and base and promo is not None and base>promo:
        bps=min(10000,limit*10000//(base-promo))
    return dict(budget=amount*30 if amount is not None else None,targetBps=bps)


def _replay(folder,mid,r):
    """A reference product from this shop, evaluated retrospectively. No synthetic orders."""
    own=r['market'].get('own',[])
    if not own:return None
    stock,info,tables,_=insight._read(folder,mid)
    today=dt.date.fromisoformat(r['asOf'])
    facts=insight._Facts(info,tables,today)
    known={o['goodsId'] for o in facts.catalog(stock)}
    start=today-30*DAY
    if not any(str(start+i*DAY) in facts.sales for i in range(30)):return None
    candidates=[o for o in own if o['goodsId'] in known]
    if not candidates:return None
    ref=max(candidates,key=lambda o:o.get('units') or 0)
    t=insight._trial(facts,dict(id='replay',title=ref['title'],goodsId=ref['goodsId'],
                     start=str(start),**_replay_limits(r)),known)
    t['basis']='本店历史商品回放，覆盖整款各规格。按本次试算的费率与 30 日累计预算检查，不能代表新品收益。'
    return t


def _plan(db,mid,data,folder,body,now,ref):
    demo=body.get('demo',False)
    require(type(demo) is bool,'演练标记无效')
    raw=body.get('facts',{})
    require(isinstance(raw,dict) and not raw.keys()-FIELDS,'请核对商品资料')
    facts={k:product._text(raw.get(k),product.TEXT[k]) for k in FIELDS}
    memory=_memory(data,ops._analysis(folder,mid,data)) if data['feedback'] else []
    r=launch_plans.build(folder,mid,body['input'],memory=memory)
    name=r['input']['name']
    product._facts(dict(name=name,sku='',**facts),[])
    r.update(id=ref,checked=now,state='planned',demo=demo,facts=facts)
    related={v['goodsId'] for v in r['market']['own']}
    media=launch_media.library(folder,mid)
    _,_,matches=launch_plans._matcher(r['input'])
    r['photoKeys']=[p['key'] for p in media if p['goodsId'] in related or matches(p['title'])]
    if demo:r['gaps'].insert(0,'成本、目标和各项费用为演练参数，不写入账本，禁止真实发布或创建推广任务。')
    r['replay']=_replay(folder,mid,r)
    lessons=[]
    for m in memory:
        if m['goodsId'] in related:
            label={'keep':'保留','stop':'停止','adjust':'调整'}[m['verdict']]
            lessons.append(f"{m['title']} · 上次选择{label}。{m['outcome']}")
    if r['replay']:
        t=r['replay']
        lessons.append('可比老品近 30 天 · '+t['evidence']+' '+t['action'])
    r['lessons']=lessons[:6] or ['暂无同类复盘记录，先验证首单履约成本和实际优惠。']
    return _save(db,mid,r)


def _source(r,sku):
    fixed=launch_plans._fixed_quantity(r['input'])
    require(fixed is None or sku['units']==fixed,'商品名称与规格不一致，请重新生成方案')
    return dict(r['facts'],name=r['input']['name'],sku=sku['sku'],**sku['productInput'])


def _select(db,mid,r,body,now,folder,workspace):
    require(r['state']=='planned','已确认的方案不可替换，修改后请重新生成')
    plan=next((p for p in r['plans'] if p['id']==body.get('plan')),None)
    require(plan,'请选择本次生成的经营方案')
    units=body.get('units')
    require(isinstance(units,list) and units and all(type(u) in (int,float) and 0<u<=10000 for u in units),
            '至少选择一个有效规格')
    chosen=[s for s in plan['skus'] if s['units'] in units]
    require(len(chosen)==len(units),'规格重复或已变化，请重新选择')
    combined=_source(r,chosen[0])
    if len(chosen)>1:combined['sku']=' / '.join(s['sku'] for s in chosen)+' 可选'
    ai=body.get('ai') is True
    if ai:
        last=db.execute("select checked from journal where mid=? and op='selectPlan' and nonce<>? order by rowid desc limit 1",
                        (mid,body['nonce'])).fetchone()
        require(not last or (dt.datetime.fromisoformat(now)-dt.datetime.fromisoformat(last[0])).total_seconds()>=5,
                '请稍等 5 秒再生成 AI 方案')
    copy=product.build(combined,ai=ai,workspace=workspace)
    sections=copy['description'].splitlines()
    if len(chosen)>1:
        common=publish._bundle_copy(dict(input=combined,variants=[dict(input=_source(r,s)) for s in chosen]))
        sections=common['description'].splitlines()
        titles=list(dict.fromkeys([t for t in common['titles'] if ' / ' in t]+copy['titles']+common['titles']))
        preferred=copy['title'] if copy['generator']=='deepseek' and combined['sku'] in copy['title'] else titles[0]
        copy.update(title=preferred,titles=titles,bullets=common['bullets'])
    r.update(selected=plan['id'],variants=chosen,selectedAt=now,state='selected',
             copy=dict(title=copy['title'],titles=copy['titles'],bullets=copy['bullets'],detail=sections,
                       provider=copy['generator'],model=copy['model'],checks=copy['checks']))
    allowed={s['units'] for s in chosen}
    candidates=launch_media.library(folder,mid)
    refs={}
    for p in candidates:
        if p['key'] not in r['photoKeys']:continue
        qty=launch_plans._qty(insight._signature(p['title'],''),r['input']['unit'])
        if not qty or qty in allowed:refs[p['key']]=qty
    r['photoKeys']=sorted(refs,key=lambda k:refs[k]!=chosen[0]['units'])
    r['photoSizes']=refs
    r['missingImages']=[s['sku'] for s in chosen if s['units'] not in refs.values()]
    if r['replay']:
        r['replay'].update(_replay_limits(r))
        refresh_replays(folder,mid,[r])
    elif r['asOf']==now[:10]:
        r['replay']=_replay(folder,mid,r)
    _save(db,mid,r)
    _attach(folder,mid,[r],body['shop'])
    return r


def _draft(db,mid,data,r,body,now,ref):
    require(r['state']=='selected','请先确认经营方案，不要重复创建草稿')
    ops._require_draft_space(data)
    rows=body.get('variants')
    require(isinstance(rows,list) and len(rows)==len(r['variants']),'请确认全部已选规格')
    title=body.get('title') or r['copy']['title']
    require(title in r['copy']['titles'],'标题不属于当前方案')
    blocks=[]
    if r['demo']:blocks.append('演练数据不可正式发布')
    if body.get('verified') is not True:blocks.append('未核实实物、成本、库存和素材')
    variants=[]
    for row,s in zip(rows,r['variants']):
        n=s['units']
        require(isinstance(row,dict) and type(row.get('units')) in (int,float) and row['units']==n,'规格顺序已变化')
        stock=row.get('stock')
        raw=_source(r,s)
        pack=raw['units']
        raw['stock']=None if stock is None else ops._integer(stock,product.MAX_QTY//pack)*pack
        raw['price']=row.get('price',s['price'])
        child=product.build(raw)
        m=child['pricing']
        if not s['ready'] or m['net'] is None or not m['receipt']:
            blocks.append('费用未齐或售价缺失')
        sid=row.get('specId') or ''
        require(isinstance(sid,str) and re.fullmatch(r'(?:[1-9][0-9]{0,17})?',sid),'规格编号格式错误')
        thumb=row.get('image') or ''
        require(not thumb or publish._image(thumb),'请使用拼多多图片空间地址')
        single=product._int(row.get('singlePrice',s['singlePrice']),'单买价')
        fixed=r['input']['goal'] if r['input']['goalType']=='amount' else 0
        if m['net'] is not None and not product.covers_offer(raw,m,single,fixed=fixed):
            blocks.append(s['sku']+' 的拼单价或单买价在优惠范围内未达到本次目标利润')
        variants.append(dict(input=child['input'],pricing=m,groupPrice=raw['price'],singlePrice=single,
                             specId=sid,image=thumb))
    base=variants[0]
    p=product.build(base['input'])
    p.update(variants=variants,catId='',templateId='',specId=base['specId'],
             groupPrice=base['groupPrice'],singlePrice=base['singlePrice'])
    for k,limit in [('carouselGallery',10),('detailGallery',20)]:
        urls=body.get(k,[])
        require(isinstance(urls,list) and (not urls or publish._gallery(urls,limit)),'请核对平台图片地址、张数及重复项')
        if urls:p[k]=urls
    p,image=publish.autofill(mid,p,(p.get('carouselGallery') or [''])[0])
    if title in p['titles']:p['title']=title
    elif all(p['input'][k]==base['input'][k] for k in FIELDS):
        p.update(title=title,titles=r['copy']['titles'])
    if not p.get('detailGallery'):blocks.append('尚未确认详情图片')
    preview=publish.preview(mid,p,image)
    d=dict(product=p,image=image,id=ref,checked=now,preview=preview,state='draft',launchId=r['id'],
           demo=r['demo'],sizeVersion=launch_plans.SIZE_VERSION,
           launchBlocks=list(dict.fromkeys(blocks)),launchGoal=r['input']['goal'],
           launchGoalType=r['input']['goalType'])
    r.update(draftId=ref,state='drafted')
    _save(db,mid,r)
    return ops._put(db,mid,'draft',d)


def validate_draft(db,mid,draft):
    """Recheck quantities and all offer prices, including saved older plans."""
    runs=load(db,mid,draft['launchId'])
    require(runs and not runs[0]['demo'] and runs[0].get('draftId')==draft['id'],
            '请重新核实正式方案和草稿')
    run=runs[0]
    variants=draft['product'].get('variants',[])
    require(len(variants)==len(run['variants']) and variants,'草稿规格已变化，请重新生成')
    for sku,row in zip(run['variants'],variants):
        expected=_source(run,sku)
        raw=row['input']
        require(all(raw[k]==expected[k] for k in ('name','sku','cost','units')) and
                sku['purchase']==launch_plans._purchase(run['input']['unit'],sku['units'],run['input']['cost'])
                ==raw['cost']*raw['units'],'采购量或成本与方案不符，请重新生成')
        goal=run['input']['goal']
        fixed=goal if run['input']['goalType']=='amount' else 0
        require(all(raw[k]==expected[k] for k in ('promo','feeBps','shipping','risk','pack','ad')) and
                raw['targetBps']==goal-fixed and raw['price']==row.get('groupPrice') and
                product.covers_offer(raw,product.build(raw)['pricing'],row.get('singlePrice'),fixed=fixed),
                '售价、优惠或费用不符合本次目标利润，请重新试算')


def validate_trial(db,mid,data,task):
    """A local trial becomes bound to the official listing once submitted."""
    runs=load(db,mid,task['launchId'])
    require(runs and not runs[0]['demo'] and runs[0].get('selected')==task['plan'],
            '测款方案已变化，请刷新')
    run=runs[0]
    if run['state']=='selected':
        return
    require(run['state']=='drafted' and run.get('draftId'),'请先确认上新方案')
    draft=ops._find(data,'draft',run['draftId'])
    require(draft.get('launchId')==run['id'] and not draft.get('demo'),'请核对测款方案与草稿')
    receipt=draft.get('submission') or {}
    if not draft.get('sent') and not receipt.get('goodsId') and draft['state'] not in (
            'submitted','editing','reviewing','unknown','uncertain','approved','rejected'):
        return
    report=draft.get('report') or {}
    require(draft.get('mode')=='live' and draft['state']=='approved' and report.get('state')=='approved'
            and receipt.get('commitId') and receipt['commitId']==report.get('commitId')
            and receipt.get('goodsId')==report.get('goodsId')==task['goodsId']
            and all(str(r.get('mallId',mid))==str(mid) for r in (receipt,report)),
            '请先核对本店正式审核回执，测款商品须与审核通过的商品一致')


def perform(db,mid,data,folder,op,body,now,ref,workspace):
    try:
        if op=='plan':return _plan(db,mid,data,folder,body,now,ref)
        key=body.get('id')
        require(isinstance(key,str) and re.fullmatch('[0-9a-f]{32}',key),'无效的方案编号')
        rows=load(db,mid,key)
        require(rows,'当前店铺没有此方案')
        r=rows[0]
        if op=='selectPlan':return _select(db,mid,r,body,now,folder,workspace)
        if op=='launchDraft':return _draft(db,mid,data,r,body,now,ref)
        require(op=='launchTrial' and not r['demo'] and r['state'] in ('selected','drafted'),'演练方案仅支持历史回放')
        require({'amount','start','targetBps','goodsId'}<=body.keys(),'请核对待测商品、测试日期、累计预算和推广费率')
        require(not any(t.get('launchId')==key and t['state'] in ('pending','approved') for t in data['task']),
                '此方案已有待审批或执行中的测试')
        task=ops._task(db,mid,data,folder,'trial',dict(body,title=r['input']['name']+' · 新品测款'),now,ref)
        task.update(launchId=key,plan=r['selected'])
        validate_trial(db,mid,data,task)
        return ops._put(db,mid,'task',task)
    except ValueError as e:
        if isinstance(e,ops.Invalid):raise
        # Only expose bounded validation messages, never database paths or raw response bodies.
        message=str(e)
        raise ops.Invalid(message if re.fullmatch(r'[\u4e00-\u9fff、，。0-9 至%]{1,110}',message)
                          else '准备经营方案失败，请核对商品名称、成本、目标和规格') from None
