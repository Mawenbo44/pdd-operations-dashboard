"""Optional buyer-side watch on an isolated, operator-provisioned Chromium profile.

One attempt per store/day. Only previously reviewed product identities and their
existing variant buttons qualify. No checkout, account login or merchant browser.
"""
from contextlib import closing, contextmanager
import datetime as dt
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import parse_qs, urlsplit

import account_manager as accounts
import business_ledger as ledger
import buyer_samples as samples

PROFILES=Path('/var/lib/pdd-dashboard/buyer-profiles')
SOURCE='buyer_monitor'
MESSAGES={
    'disabled':'尚无自动监测记录。',
    'blocked':'独立买家授权、店铺归属或专属浏览器资料待核，未自动采集。',
    'pending':'已占用今日监测次数，等待可核的规格报价。',
    'missing':'没有匹配的历史核验样本，请先逐项核实商品与规格。',
    'login':'登录或访问验证待处理，已停止买家端监测，请店主在专属浏览器中核实。',
    'skipped':'缺少独立选规格入口，或商品、选项、价格无法复核，保留原记录。',
    'error':'独立买家端暂不可用，保留已核记录，今日不重试。',
    'partial':'仅部分商品通过选项核验，缺项保留原记录。',
    'ok':'本轮买家端选项复核完成。已核商品当日不重复采集。',
}
UNSAFE=re.compile(r'登录|短信|验证码|滑块|身份验证|完成验证|安全验证|验证身份|访问受限|操作频繁|风险提示|网络异常')
DENY=re.compile(r'购买|发起|下单|拼单|参团|开团|支付|确认|确定|付款|立即|领券|加购|收藏|关注|提交|结算|登录|授权')
TAG=r'已拼(?:[1-9]\d{0,7}|0)(?:\.\d{1,3})?万?\+(?:斤|件)'


class Stop(Exception):
    """Abort the entire run. Do not log traces containing browser state."""


class Skip(Exception):
    """No safe, verifiable product or variant reading."""


def _result(state,count=0):
    return dict(state=state,count=count,message=MESSAGES[state])


def status(folder,mid):
    """Dashboard read, including on systems without browser monitoring installed."""
    last=_result('disabled')
    try:
        if (Path(folder)/'collection.db').is_file():
            with closing(ledger.connect(folder,True)) as db:
                row=db.execute('select status,stamp from source_state where mid=? and source=?',(mid,SOURCE)).fetchone()
                if row and row[0] in MESSAGES:
                    last=dict(_result(row[0]),checked=row[1])
    except sqlite3.Error:
        pass
    # Gateway and collector may receive different credential sets. A prior
    # successful collection is historical, never a current access grant.
    try:
        path=Path(os.environ.get('CREDENTIALS_DIRECTORY') or '.')/f'pdd-buyer-{mid}.json'
        if not path.is_absolute() or not path.is_file():
            state,note='unknown','当前服务未取得监测授权信息。'
        elif auth:=_authorization(Path(folder),mid):
            expiry=dt.datetime.fromtimestamp(auth[2],ledger.TZ)
            state,note='active',f'管理端授权至北京时间 {expiry:%Y-%m-%d %H:%M} 到期。'
        else:
            state,note='disabled','监测已停止，保留历史观察。'
    except (Stop,OSError,ValueError,OverflowError,sqlite3.Error,RecursionError):
        state,note='blocked','授权已到期或校验未通过，监测已停止。'
    history='上次结果：'+last['message'] if 'checked' in last else last['message']
    return dict(last,authorization=state,message=note+history+'已拼为页面展示值，不能作为已核销量。')


def _unique(items):
    data=dict(items)
    if len(items)!=len(data):
        raise ValueError()
    return data


def _authorization(folder,mid):
    directory=os.environ.get('CREDENTIALS_DIRECTORY')
    if not directory:
        return None
    config=Path(directory)/f'pdd-buyer-{mid}.json'
    if not config.is_absolute() or config.is_symlink():
        raise Stop('blocked')
    if not config.is_file():
        return None
    if config.stat().st_size>8192:
        raise Stop('blocked')
    cfg=json.loads(config.read_text(encoding='utf-8'),object_pairs_hook=_unique)
    if not isinstance(cfg,dict) or cfg.get('enabled') is not True:
        return None
    ids=cfg.get('goodsIds')
    key=cfg.get('shopId')
    if (cfg.get('approved') is not True or str(cfg.get('mallId'))!=str(mid)
            or type(cfg.get('expiresAt')) is not int or cfg['expiresAt']<=time.time()
            or not isinstance(key,str) or not re.fullmatch('[a-f0-9]{32}',key)
            or not isinstance(cfg.get('workspace'),str) or not cfg['workspace']
            or not isinstance(ids,list) or not 1<=len(ids)<=3
            or not all(isinstance(g,str) and re.fullmatch('[1-9][0-9]{0,19}',g) for g in ids)
            or len(set(ids))!=len(ids)):
        raise Stop('blocked')
    root=PROFILES/key/str(mid)
    if (not root.is_absolute() or not root.is_dir() or root!=root.resolve()
            or (os.name=='posix' and root.stat().st_mode&0o077)
            or not (root/'Default/Preferences').is_file()
            or (root/'Default').is_symlink() or (root/'Default/Preferences').is_symlink()):
        raise Stop('blocked')
    # The profile location is fixed and independent of the store collection and backup directory.
    if (folder.is_symlink() or folder.resolve()!=(accounts.BASE/key).resolve()
            or (folder/'collection.db').is_symlink() or (folder/'pdd.db').is_symlink()
            or root.is_relative_to(accounts.BASE.resolve())):
        raise Stop('blocked')
    registry=(accounts.BASE/'registry.db').resolve().as_uri()+'?mode=ro'
    with closing(sqlite3.connect(registry,uri=True,timeout=3)) as db:
        rows=db.execute("select id,workspace from accounts where mall=? and status='ready'",(str(mid),)).fetchall()
        if rows!=[(key,cfg['workspace'])]:
            raise Stop('blocked')
    return root,tuple(ids),cfg['expiresAt'],cfg['workspace']


def _targets(folder,mid,ids,day):
    """Match the most recent reviewed observation, excluding own goods and repeated days."""
    sample=samples.read(folder,mid)
    if sample['state']=='unavailable':
        return [],0
    batches={}
    for row in sample['rows']:
        gid=row['key']
        if gid in ids:
            batch=batches.setdefault(gid,[])
            if not batch or batch[0]['checked']==row['checked']:
                batch.append(row)
    with closing(sqlite3.connect((folder/'pdd.db').resolve().as_uri()+'?mode=ro',uri=True)) as db:
        own={str(r[0]) for r in db.execute('select goods_id from detail_goods where mall_id=?',(mid,))}
        own.update(str(r[0]) for r in db.execute('select distinct goods_id from p_sale where mid=?',(mid,)))
    todo=[]
    current=0
    for gid in ids:
        batch=batches.get(gid,[])
        if gid in own or not 2<=len(batch)<=6:
            continue
        if batch[0]['checked'][:10]==day:
            current+=1
            continue
        todo.append(batch)
    return todo,current


def _same_product(url,gid):
    u=urlsplit(url)
    return (u.scheme=='https' and u.netloc=='mobile.yangkeduo.com' and u.path=='/goods.html'
            and parse_qs(u.query,keep_blank_values=True).get('goods_id')==[gid])


def _guard(page,gid):
    if not _same_product(page.url,gid):
        raise Stop('login')
    if any(x.is_visible() for x in page.get_by_text(UNSAFE).all()):
        raise Stop('login')


# Restrict extraction to the nearest visible one-quantity selector containing
# the selected label. No page text, delivery info or customer identifiers returned.
PANEL=r"""() => {
  const visible=e=>e.getClientRects().length && getComputedStyle(e).visibility==='visible';
  const steps=[...document.querySelectorAll('[role="spinbutton"],input[type="number"],[aria-label*="当前数量"]')]
    .filter(e=>visible(e));
  if(steps.length!==1)return null;
  for (const step of steps) {
    const values=[step.getAttribute('aria-valuenow'),step.value,
      (step.getAttribute('aria-label')||'').match(/当前数量为?(\d+)件/)?.[1]].filter(v=>v!=null);
    if(!values.length || values.some(v=>v!=='1'))return null;
    for (let parent=step.parentElement;parent && parent!==document.body;parent=parent.parentElement) {
      const lines=parent.innerText.split(/\n/).map(v=>v.trim()).filter(Boolean);
      const labels=lines.filter(s=>/已选[：:]/.test(s));
      if(labels.length!==1 || !parent.querySelectorAll('button,[role="button"]').length) continue;
      const amounts=lines.map(s=>s.replace(/\s/g,'')).filter(s=>/^[¥￥]\d{1,7}(?:\.\d{1,2})?$/.test(s));
      if(amounts.length!==1 || lines.some(s=>/提交订单|确认支付|立即支付/.test(s))) return null;
      const terms=lines.join(' ').match(/\d{1,2}件\d{1,2}(?:\.\d)?折/g)||[];
      return {selected:labels[0].split(/[：:]/).pop().trim(),quantity:1,
        amount:amounts[0],conditions:terms.slice(0,2).join(' · ')};
    }
  }
  return null;
}"""


def _button(page,sku):
    # Only prior reviewed, numerical package-option labels. Never a purchase action.
    label=sku.split()[-1]
    if DENY.search(sku) or not re.search(r'\d+(?:\.\d+)?(?:克|斤|公斤|千克|件|袋|包|kg|g)',label,re.I):
        raise Skip()
    pattern=re.compile(r'^\s*('+re.escape(sku)+'|'+re.escape(label)+r')\s*('+TAG+r')?\s*$')
    button=page.get_by_role('button',name=pattern)
    if button.count()!=1 or not button.is_visible() or not button.is_enabled():
        raise Skip()
    label=button.inner_text(timeout=1500)
    result=pattern.fullmatch(label)
    if not result or DENY.search(label):
        raise Skip()
    return button,result[2] or ''


def _quote(page,gid,sku):
    _guard(page,gid)
    button,_=_button(page,sku)
    button.click(timeout=2200)
    page.wait_for_timeout(550)
    _guard(page,gid)
    observed=page.evaluate(PANEL)
    if (not observed or observed.get('selected')!=sku or observed.get('quantity')!=1
            or not re.fullmatch(r'[¥￥]\d{1,7}(?:\.\d{1,2})?',observed.get('amount',''))):
        raise Skip()
    _,tag=_button(page,sku)
    cents=int(Decimal(observed['amount'][1:])*100)
    terms=observed['conditions'] or '优惠待核'
    return cents,tag,'单件拼单展示 · '+terms


def _observe(page,batch,mid,allow):
    first=batch[0]
    gid=first['key']
    title=first['title']
    store=first['source'].removeprefix('买家端选规格 · ')
    labels=[s['sku'] for s in batch]
    if len(set(label.split()[-1] for label in labels))!=len(labels):
        raise Skip()
    allow()
    response=page.goto(samples.URL+gid,wait_until='domcontentloaded',timeout=12000)
    if not response or response.status in (401,403,429):
        raise Stop('login')
    if response.status!=200:
        raise Skip()
    page.wait_for_timeout(850)
    _guard(page,gid)
    if not all(page.get_by_text(v,exact=True).first.is_visible() for v in (title,store)):
        raise Skip()
    if not page.evaluate(PANEL):
        entry=page.get_by_role('button',name='选择规格',exact=True)
        if entry.count()!=1 or not entry.is_visible() or entry.inner_text(timeout=1500).strip()!='选择规格':
            raise Skip()
        allow()
        _guard(page,gid)
        entry.click(timeout=2200)
        page.wait_for_timeout(550)
        _guard(page,gid)
    panel=page.evaluate(PANEL)
    if not panel or panel.get('quantity')!=1 or panel['selected'] not in labels:
        raise Skip()
    # Start on a different variant. Each price and badge must survive a full alternate selection.
    labels.remove(panel['selected'])
    labels.append(panel['selected'])
    recorded={}
    for _ in range(2):
        for sku in labels:
            allow()
            reading=_quote(page,gid,sku)
            if recorded.setdefault(sku,reading)!=reading:
                raise Skip()
    variants=[]
    for sku,(price,tag,terms) in recorded.items():
        variants.append(dict(sku=sku,selected=sku,quantity=1,price=price,recheckedPrice=price,
                             conditions=terms,salesText=tag,tagOption=sku,recheckedTag=tag))
    return dict(mid=mid,goodsId=gid,checked=ledger.stamp(),title=title,store=store,listPrice=None,
                variants=variants)


@contextmanager
def _session(profile):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        context=pw.chromium.launch_persistent_context(str(profile),headless=True,accept_downloads=False,
                                                       service_workers='block',timeout=15000)
        try:
            yield context
        finally:
            context.close()


def collect(folder,mid):
    """Called from the locked store sync. Disabled by default and never part of financial reconciliation."""
    if type(mid) is not int or mid<=0:
        return _result('blocked')
    folder=Path(folder)
    try:
        auth=_authorization(folder,mid)
    except (Stop,OSError,ValueError,sqlite3.Error,RecursionError):
        return _result('blocked')
    if not auth:
        return _result('disabled')
    profile,ids,expiry,_=auth
    start=ledger.stamp()
    day=start[:10]
    until=time.monotonic()+85
    def allow():
        if (time.monotonic()>until or time.time()>=expiry or ledger.stamp()[:10]!=day
                or _authorization(folder,mid)!=auth):
            raise Stop('blocked')
    count=0
    with closing(ledger.connect(folder)) as db:
        with db:
            cursor=db.execute("""insert into source_state values(?,?,?,?,?)
                   on conflict(mid,source) do update set status=excluded.status,
                   stamp=excluded.stamp,msg=excluded.msg
                   where substr(source_state.stamp,1,10)<?""",(mid,SOURCE,'pending',start,MESSAGES['pending'],day))
            if not cursor.rowcount:
                return status(folder,mid)
        try:
            batches,done=_targets(folder,mid,ids,day)
            if batches:
                allow()
                with _session(profile) as ctx:
                    for batch in batches:
                        allow()
                        page=ctx.new_page()
                        try:
                            page.set_default_timeout(3000)
                            result=_observe(page,batch,mid,allow)
                            allow()
                            samples.save(db,mid,result)
                            count+=len(result['variants'])
                            done+=1
                        except Skip:
                            continue
                        finally:
                            page.close()
            outcome='ok' if done==len(ids) else 'partial' if done else 'skipped' if batches else 'missing'
        except Stop as exc:
            outcome=str(exc)
        except Exception:
            outcome='error'
        with db:
            db.execute('update source_state set status=?,msg=? where mid=? and source=? and stamp=?',
                       (outcome,MESSAGES[outcome],mid,SOURCE,start))
    return _result(outcome,count)
