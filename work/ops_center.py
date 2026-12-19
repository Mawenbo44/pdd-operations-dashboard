"""Store-scoped catalog workflow. Only an explicit owner confirmation can submit a listing."""
import datetime as dt
import hashlib
import json
from contextlib import closing
from pathlib import Path
import re
import sqlite3
import uuid
from urllib.parse import urlsplit

import account_manager as am
from business_ledger import stamp, TZ
import ops_insights
import ops_product
import ops_publish
import ops_sourcing

FILE = 'operations.db'
OWNER = {'budget','approve','reject','confirm','check','review','scan','archive','restore'}
LAUNCH = {'plan','selectPlan','launchDraft','launchTrial'}
WRITES = OWNER | LAUNCH | {'draft','offer','trial','feedback','task','request','rehearse','discard','estimate','finish'}
SCHEMA = """
create table if not exists items(
 mid integer not null, kind text not null, id text not null, data text not null,
 primary key(mid,kind,id));
create table if not exists journal(
 mid integer not null, nonce text not null, signature text not null, checked text not null,
 role text not null, op text not null, ref text not null, state text not null,
 primary key(mid,nonce));
"""


class Invalid(ValueError):
    pass


def require(ok, msg='请检查输入内容'):
    if not ok:
        raise Invalid(msg)


def _integer(value, maximum=10**10, minimum=0):
    require(type(value) is int and minimum<=value<=maximum,'请核对件数、预算或费率')
    return value


def _text(v, limit=160, optional=False):
    require(isinstance(v,str) and len(v)<=limit and (optional or v.strip())
            and not re.search(r'[\x00-\x1f<>\ud800-\udfff]',v),'请检查文本及必填项')
    return v.strip()


def _dump(obj):
    return json.dumps(obj,ensure_ascii=False,sort_keys=True,allow_nan=False,separators=(',',':'))


def _shop(base,workspace,key):
    if not isinstance(key,str) or not re.fullmatch('[a-f0-9]{32}',key):
        raise LookupError()
    folder=Path(base)/key
    if folder.is_symlink() or not folder.is_dir():
        raise LookupError()
    with closing(sqlite3.connect((Path(base)/'registry.db').resolve().as_uri()+'?mode=ro',uri=True)) as db:
        row=db.execute("""select label,mall from accounts where id=? and workspace=? and status='ready'""",
                       (key,workspace)).fetchone()
        if row and db.execute("select 1 from accounts where mall=? and id<>? and status='ready'",(row[1],key)).fetchone():
            raise LookupError()
    if not row or not re.fullmatch('[1-9][0-9]{0,17}',str(row[1])) or (folder/FILE).is_symlink():
        raise LookupError()
    return folder,int(row[1]),row[0]


def _items(db,mid):
    data = {k:[] for k in ('offer','archived','draft','task','trial','feedback','settings')}
    if db:
        for kind,raw in db.execute('select kind,data from items where mid=? order by rowid desc',(mid,)):
            item=json.loads(raw)
            if kind=='draft':
                # Older versions released the reservation on add errors.
                # "online" distinguishes completed preflight from a local block.
                receipt=item.get('submission') or {}
                if (receipt.get('state')=='blocked' and receipt.get('online') is True
                        and receipt.get('fingerprint') and not item.get('sent')):
                    item.update(sent=receipt['fingerprint'],state='uncertain')
            data[kind].append(item)
    return data


def _require_draft_space(data):
    # Keep historical receipts and fingerprints visible to replay protection.
    count=sum(d['state'] in ('draft','blocked','refused','pending') for d in data['draft'])
    require(count<300,'活动草稿已达上限，请先撤销不再使用的草稿')


def _find(data,kind,ref):
    obj=next((r for r in data[kind] if r['id']==ref),None)
    require(obj is not None,'记录不存在，请刷新后重试')
    return obj


def _put(db,mid,kind,obj):
    db.execute('insert or replace into items values(?,?,?,?)',(mid,kind,obj['id'],_dump(obj)))
    return obj


def _budget(data,day):
    settings=next(iter(data['settings']),{})
    cap=settings.get('limit',0)
    # Amount freezes on approval day. No ad platform API is invoked.
    reserved=sum(t['amount'] for t in data['task'] if t['state'] in ('approved','done') and t.get('approved','')[:10]==day)
    pending=sum(t['amount'] for t in data['task'] if t['state']=='pending')
    return dict(day=day,limit=cap,reserved=reserved,pending=pending,available=cap-reserved,
                auto=settings.get('auto',False))


def _analysis(folder,mid,data,peers=None):
    return ops_insights.analyze(folder,mid,data['trial'],data['feedback'],peers=peers)


def _quote(rows,qty):
    try:
        return ops_product.compare(rows,qty)
    except ValueError as exc:
        raise Invalid(str(exc)) from None


def dashboard(base,workspace,key,qty=1,view='all'):
    folder,mid,label=_shop(base,workspace,key)
    require(view in ('all','market','intel','supply','studio','drafts','tasks','trials','launch'))
    if view=='intel':
        import sku_intelligence
        report=sku_intelligence.build(folder,mid)
        if _shop(base,workspace,key)!=(folder,mid,label):
            raise LookupError()
        return dict(version=1,shop=key,label=label,mall=str(mid),asOf=report['asOf'],intelligence=report)
    _integer(qty,1000000,1)
    data,history,runs=_items(None,mid),[],[]
    if (folder/FILE).is_file():
        with closing(sqlite3.connect((folder/FILE).resolve().as_uri()+'?mode=ro',uri=True)) as db:
            db.row_factory=sqlite3.Row
            db.execute('begin')
            data=_items(db,mid)
            if view=='launch':
                import launch_ops
                runs=launch_ops.load(db,mid)
            history=[dict(r) for r in db.execute("""select checked,role,op,ref,state from journal
                where mid=? order by rowid desc limit 40""",(mid,))]
    supply=ops_sourcing.read(folder,mid) if view in ('all','market','supply') else {}
    analysis=(_analysis(folder,mid,data,supply.get('rows')) if view in ('all','market','trials','launch')
              else dict(asOf=stamp()[:10]))
    if view=='launch':
        import launch_ops
        analysis['launch']=launch_ops.page(folder,mid,data,analysis,runs,key)
    if _shop(base,workspace,key)!=(folder,mid,label):
        raise LookupError()
    return dict(analysis,shop=key,label=label,mall=str(mid),supply=supply,
                offers=_quote(data['offer'],qty),archived=data['archived'],qty=qty,drafts=data['draft'],tasks=data['task'],
                budget=_budget(data,analysis['asOf']),feedback=data['feedback'],history=history,
                publishing=ops_publish.status(mid),version=1)


def _compose(body,mid,ai,workspace):
    try:
        product=ops_product.build(body['input'],ai=ai,workspace=workspace)
    except ValueError as exc:
        raise Invalid(str(exc)) from None
    if body.get('title'):
        require(body['title'] in product['titles'],'请重新生成商品标题')
        product['title']=body['title']
    for key in ('catId','templateId','specId'):
        value=body.get(key,'')
        require(isinstance(value,str) and re.fullmatch(r'(?:[1-9]\d{0,17})?',value),'请核实平台编号')
        product[key]=value
    single=body.get('singlePrice')
    product.update(groupPrice=product['input']['price'],singlePrice=None if single is None else _integer(single))
    image=_text(body.get('image',''),500,True)
    if image:
        url=urlsplit(image)
        require(url.scheme=='https' and not url.username and not url.password and not url.query and not url.fragment
                and re.fullmatch(r'(?:[a-z0-9-]+\.)+(?:pinduoduo\.com|pddpic\.com|yangkeduo\.com)',url.netloc)
                and '\\' not in image,'请使用拼多多官方图片空间的永久 HTTPS 地址，不含访问令牌或查询串')
    return dict(product=product,image=image,preview=ops_publish.preview(mid,product,image))


def _suggest(db,mid,data,folder,now):
    report=_analysis(folder,mid,data)
    made=0
    for trial in report['trials']:
        if not trial['stage'] or trial.get('elapsed',0)>30:
            continue
        ref=trial['id']
        latest=next((f for f in data['feedback'] if f['experimentId']==ref),None)
        if latest and latest['verdict']=='stop':
            continue
        token=hashlib.sha256(_dump([ref,trial['stage'],trial['status']]).encode()).hexdigest()[:32]
        if any(t['id']==token for t in data['task']):
            continue
        _put(db,mid,'task',dict(id=token,kind='review',state='pending',title=trial['title'],
             amount=0,experimentId=ref,checked=now,detail=f"第 {trial.get('elapsed',trial['stage'])} 天 · {trial['status']}。"
             +trial['evidence']+' '+trial['action']))
        made+=1
    return made


def _task(db,mid,data,folder,op,body,now,ref):
    budget=_budget(data,now[:10])
    if op=='budget':
        limit=_integer(body['limit'])
        require(type(body['auto']) is bool and limit>=budget['reserved'],'日限额不能低于今日已批准金额')
        return _put(db,mid,'settings',dict(id='budget',limit=limit,auto=body['auto'],checked=now))
    if op=='scan':
        return dict(id=ref,count=_suggest(db,mid,data,folder,now))
    if op in ('trial','task'):
        amount=_integer(body['amount'])
        obj=dict(id=ref,kind=op,checked=now,state='pending',amount=amount,title=_text(body['title']))
        if op=='trial':
            gid=_text(body['goodsId'],40)
            require(any(item['goodsId']==gid for item in _analysis(folder,mid,data)['opportunities']),
                    '请从当前店铺选择已采集商品')
            day=dt.date.fromisoformat(body['start'])
            require(-89<=(day-dt.date.fromisoformat(now[:10])).days<=30,'测试开始日须在近 90 天至未来 30 天内')
            obj.update(goodsId=gid,start=str(day),targetBps=_integer(body['targetBps'],10000),
                       detail='观察商品成交与推广，不操作广告账户')
        else:
            obj.update(detail=_text(body['detail'],500))
        return _put(db,mid,'task',obj)
    if op=='feedback':
        trial=_find(data,'trial',body['id'])
        require(now[:10]>trial['start'],'至少等首个测试日结束后再复盘')
        require(body['verdict'] in ('keep','stop','adjust'))
        return _put(db,mid,'feedback',dict(id=ref,experimentId=trial['id'],checked=now,
                    note=_text(body['note'],500),verdict=body['verdict']))
    if op in ('archive','restore'):
        src,dst=('offer','archived') if op=='archive' else ('archived','offer')
        item=_find(data,src,body['id'])
        if dst=='offer':
            _quote(data['offer']+[item],1)
        db.execute('update items set kind=? where kind=? and id=? and mid=?',(dst,src,item['id'],mid))
        return dict(id=item['id'],state='archived' if op=='archive' else 'saved')
    if op=='offer':
        require(isinstance(body['offer'],dict))
        raw=dict(body['offer'],id=ref)
        _quote(data['offer']+[raw],1)
        return _put(db,mid,'offer',raw)
    obj=_find(data,'task',body['id'])
    if op=='finish':
        require(obj['state']=='approved','该任务尚未批准或已完成')
        obj.update(state='done',finished=now,result=_text(body['result'],500))
    else:
        require(obj['state']=='pending' and op in ('approve','reject'),'任务已处理')
        if op=='approve':
            require(obj['amount']<=budget['available'],'超出今日可用额度，请调整日限额或驳回')
            if obj['kind']=='trial':
                if obj.get('launchId'):
                    import launch_ops
                    launch_ops.validate_trial(db,mid,data,obj)
                require(not any(t['start']==obj['start'] and t['goodsId']==obj['goodsId'] for t in data['trial']),
                        '该商品在同一天已有测试')
                _put(db,mid,'trial',dict(id=obj['id'],title=obj['title'],start=obj['start'],budget=obj['amount'],
                    goodsId=obj['goodsId'],targetBps=obj['targetBps']))
            obj.update(state='approved',approved=now)
        else:
            obj.update(state='rejected',reason=_text(body['reason'],220),rejected=now)
    return _put(db,mid,'task',obj)

def _track(mid,draft):
    submitted=draft.get('submission',{})
    require(draft['state'] in ('submitted','reviewing','editing','unknown','uncertain')
            and submitted.get('goodsId') and submitted.get('commitId'),'没有可查询的官方回执，请先在平台核对')
    result=ops_publish.review(mid,dict(mallId=mid,goodsId=submitted['goodsId'],commitId=submitted['commitId']))
    draft.update(report=result,state=result['state'],reviewed=stamp())
    return draft


def _approval_time(value):
    try:
        observed=dt.datetime.fromisoformat(value)
    except (TypeError,ValueError,OverflowError):
        raise Invalid('审批时间无效，请重新核验') from None
    require(observed.tzinfo is not None,'审批时间缺少时区，请重新核验')
    return observed


def _listing(db,mid,data,op,body,now,ref,workspace):
    if op=='draft':
        _require_draft_space(data)
        ai=body.get('ai') is True
        if ai:
            last=db.execute("""select checked from journal where mid=? and op='draft' and nonce<>? order by rowid desc limit 1""",
                            (mid,body['nonce'])).fetchone()
            require(not last or (dt.datetime.fromisoformat(now)-dt.datetime.fromisoformat(last[0])).total_seconds()>=5,
                    '请稍等 5 秒再生成 AI 草稿')
        d=dict(_compose(body,mid,ai,workspace),id=ref,checked=now,state='draft')
        return _put(db,mid,'draft',d)
    d=_find(data,'draft',body['id'])
    if d.get('launchId') and op in ('request','confirm'):
        require(not d.get('launchBlocks'), '。'.join(d.get('launchBlocks') or []))
        import launch_ops
        launch_ops.validate_draft(db,mid,d)
    product,image=d['product'],d['image']
    state=d['state']
    if state=='simulated' and op in ('check','request','rehearse'):
        _require_draft_space(data)
    if op=='review':
        _track(mid,d)
    elif op=='discard':
        require(state in ('draft','blocked','refused','simulated','pending'),'当前状态不能撤销')
        d.update(state='cancelled')
    elif op=='check':
        require(state in ('draft','blocked','refused','simulated'),'请先核对草稿状态')
        result=ops_publish.check(mid,product,image)
        d.update(report=result,preview=ops_publish.preview(mid,product,image),lastCheck=now,state='draft')
    elif op in ('request','rehearse'):
        require(state in ('draft','blocked','refused','simulated'),'请勿重复送审')
        preview=ops_publish.preview(mid,product,image)
        live=op=='request'
        if live:
            require(preview.get('ready') and d.get('report',{}).get('ready') and d.get('lastCheck')
                    and preview.get('fingerprint') and preview['fingerprint']==d['report'].get('fingerprint'),
                    '请先通过平台权限和类目在线核验')
            require(_approval_time(d['lastCheck'])<=_approval_time(now),'在线核验时间异常，请重新核验')
        d.update(preview=preview,mode='live' if live else 'simulation',requested=now,
                 state='pending',approval=uuid.uuid4().hex)
    else:
        require(state=='pending' and d.get('approval')==body.get('approval'),'审批已变化，请刷新')
        if op=='reject':
            d.update(state='refused',reason=_text(body['reason'],220))
        elif d['mode']=='simulation':
            require(op=='approve','演练不会发送到平台')
            d.update(state='simulated',approved=now)
        else:
            require(op=='confirm' and body.get('confirmation')=='确认发布'+str(mid)
                    and body.get('fingerprint')==d['preview']['fingerprint'],'请逐项确认上架资料和店铺编号')
            fp=d['preview']['fingerprint']
            requested=_approval_time(d.get('requested'))
            age=_approval_time(now)-requested
            require(_approval_time(d.get('lastCheck'))<=requested and dt.timedelta()<=age<dt.timedelta(hours=1),
                    '审批已超时或时间异常，请驳回后重新核验')
            require(not any(x.get('sent')==fp for x in data['draft']),'相同资料已经提交或回执待核，不能重复发送')
            # Make the tombstone durable BEFORE the one outbound mutation. Never replay an ambiguous call.
            d.update(state='uncertain',sent=fp,approved=now)
            _put(db,mid,'draft',d)
            db.execute("update journal set state='uncertain',ref=? where mid=? and nonce=?",(d['id'],mid,body['nonce']))
            db.commit()
            try:
                result=ops_publish.submit(mid,product,image,fp)
            except Exception:
                result=dict(state='uncertain',message='平台回执待核，请先在商家后台查询，禁止自动重发。')
            d.update(state=result['state'],submission=result)
            if result['state']=='blocked':
                d.pop('sent',None)
            db.execute('begin immediate')
    return _put(db,mid,'draft',d)


def _perform(folder,mid,role,op,body,workspace):
    now=stamp()
    if op=='estimate':
        return _compose(body,mid,False,workspace)
    nonce=body.get('nonce')
    require(isinstance(nonce,str) and re.fullmatch('[a-f0-9]{32}',nonce),'缺少有效的操作编号')
    signature=hashlib.sha256(_dump(body).encode()).hexdigest()
    with closing(sqlite3.connect(folder/FILE,timeout=6)) as db,db:
        db.executescript(SCHEMA)
        db.execute('begin immediate')
        old=db.execute('select signature,ref,state from journal where mid=? and nonce=?',(mid,nonce)).fetchone()
        if old:
            require(signature==old[0],'操作编号已被使用')
            return dict(id=old[1],state=old[2],duplicate=True)
        ref=uuid.uuid4().hex
        db.execute('insert into journal values(?,?,?,?,?,?,?,?)',(mid,nonce,signature,now,role,op,ref,'pending'))
        data=_items(db,mid)
        if op in LAUNCH:
            import launch_ops
            result=launch_ops.perform(db,mid,data,folder,op,body,now,ref,workspace)
        elif op in ('draft','check','request','rehearse','discard','confirm','review') or (
                op in ('approve','reject') and body.get('kind')=='draft'):
            result=_listing(db,mid,data,op,body,now,ref,workspace)
        else:
            result=_task(db,mid,data,folder,op,body,now,ref)
        db.execute('update journal set ref=?,state=? where mid=? and nonce=?',
                   (result['id'],result.get('state',result.get('verdict','saved')),mid,nonce))
        return result


def perform(base,workspace,role,body):
    op=body.get('op')
    if role not in ('owner','operator') or (role!='owner' and op in OWNER):
        raise PermissionError()
    require(op in WRITES)
    key=body.get('shop')
    folder,mid,label=_shop(base,workspace,key)
    require(body.get('mall')==str(mid),'绑定已变化，请刷新')
    try:
        with am.account_operation(folder):
            if _shop(base,workspace,key)!=(folder,mid,label):
                raise LookupError()
            return _perform(folder,mid,role,op,body,workspace)
    except ValueError as exc:
        if str(exc).startswith('店铺正在'):
            raise Invalid('店铺正在同步，请稍后重试') from None
        raise


def scheduled(base,workspace,key):
    """After scheduled sync only. Generate local review tasks or check status, never submit."""
    folder,mid,label=_shop(base,workspace,key)
    if not (folder/FILE).is_file():
        return 0
    with am.account_operation(folder):
        if _shop(base,workspace,key)!=(folder,mid,label):
            raise LookupError()
        with closing(sqlite3.connect(folder/FILE)) as db,db:
            now=stamp()
            db.execute('begin immediate')
            data=_items(db,mid)
            count=0
            if _budget(data,now[:10])['auto'] and data['trial']:
                count=_suggest(db,mid,data,folder,now)
            for item in sorted(data['draft'],key=lambda x:x.get('reviewed','')):
                if item['state'] in ('submitted','reviewing','editing','unknown') and item.get('reviewed','')[:10]!=now[:10]:
                    _put(db,mid,'draft',_track(mid,item))
                    count+=1
                    break
            if count:
                db.execute('insert into journal values(?,?,?,?,?,?,?,?)',
                           (mid,uuid.uuid4().hex,'',now,'system','scheduled','','saved'))
            return count
