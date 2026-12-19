"""Versioned shop costs. Store money as fen and keep changes in the shop backup."""
import datetime as dt
import hashlib
import json
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal, ROUND_HALF_UP
from itertools import chain
from pathlib import Path

from profit_store import cash, has_table, shop

TZ = dt.timezone(dt.timedelta(hours=8))
PARTS = ('purchase','pack','freight','labor','other')
LIMIT = 2000


def require(value, message):
    if not value:
        raise ValueError(message)


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',',':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def valid_date(value):
    try:
        day = dt.date.fromisoformat(value)
        if 2000 <= day.year <= 2100 and day.isoformat()==value:
            return value
    except (TypeError,ValueError):
        pass
    raise ValueError('请填写有效日期，格式为 YYYY-MM-DD')


def version_day(value):
    """An unknown effective date cannot sort before or after another revision."""
    try:
        return valid_date(value)
    except ValueError:
        return None


def money(value):
    require(type(value) in (str,int) and re.fullmatch(r'[0-9]{1,8}(\.[0-9]{1,2})?',str(value)),
            '金额须为非负数，最多两位小数')
    return cash(value)


def schema(db):
    # DDL participates in the same transaction as the first confirmed change.
    db.execute("""CREATE TABLE IF NOT EXISTS p_cost_detail(
        mid INTEGER,sku TEXT,since TEXT,body TEXT NOT NULL,PRIMARY KEY(mid,sku,since))""")
    db.execute("""CREATE TABLE IF NOT EXISTS p_cost_order(
        mid INTEGER,sn TEXT,body TEXT NOT NULL,PRIMARY KEY(mid,sn))""")
    db.execute("""CREATE TABLE IF NOT EXISTS p_cost_policy(
        mid INTEGER,kind TEXT,subject TEXT,since TEXT,body TEXT NOT NULL,PRIMARY KEY(mid,kind,subject,since))""")
    db.execute("""CREATE TABLE IF NOT EXISTS p_cost_log(
        seq INTEGER PRIMARY KEY AUTOINCREMENT,mid INTEGER,stamp TEXT,kind TEXT,
        memo TEXT,changes TEXT,impact TEXT,undone INTEGER)""")


def adjustment_title(title):
    return bool(re.fullmatch(r'(?:【(?:购买前须联系客服确认|请先联系客服)】)?补(?:收|拍)?差价专用(?:商品|链接)?',
                             re.sub(r'\s+','',str(title))))


def link_rules(db,mid,schema='main'):
    require(schema in ('main','mainshop'),'未知店铺账本')
    if not db.execute(f"select 1 from {schema}.sqlite_master where type='table' and name='p_cost_policy'").fetchone():
        return {}
    rules={}
    for gid,body in db.execute(f"""select subject,body from {schema}.p_cost_policy
            where mid=? and kind='supplementLink' and since='all'""",(mid,)):
        rules[gid]=read_policy(('supplementLink',gid,'all'),body)
    return rules


def adjustment_sale(sn,sku,gid,title,qty,income,rule=None):
    return bool(sn and sku and gid and type(qty) is int and qty>0 and type(income) is int
                and (qty*rule['denomination']==income if rule else qty==income and adjustment_title(title)))


def read_version(body):
    """An unreadable version must shadow older prices, even in read-only views."""
    try:
        rate=json.loads(body)
    except (TypeError,ValueError,RecursionError):
        return None
    return rate if isinstance(rate,dict) else None


def read_policy(key,body):
    kind,subject,since=key
    rule=read_version(body)
    if kind=='bundleFees' and subject=='shop' and rule in ({'mode':'strict'},{'mode':'max'}):
        return rule
    if (kind=='supplementLink' and since=='all' and isinstance(subject,str)
            and re.fullmatch(r'[1-9][0-9]*',subject) and rule
            and type(rule.get('denomination')) is int and rule['denomination'] in (1,100)):
        return rule


def read_order_cost(body):
    """Missing and unreadable overrides must never have the same meaning."""
    rule=read_version(body)
    if (not rule or not isinstance(rule.get('sku'),str) or type(rule.get('qty')) is not int
            or rule['qty']<=0 or ('dispatch' in rule)==('total' in rule)):
        return None
    try:
        day=valid_date(rule.get('day'))
        if 'dispatch' in rule and valid_date(rule['dispatch'])<day:return None
    except ValueError:
        return None
    if 'total' in rule and (type(rule['total']) is not int or rule['total']<0):return None
    if 'charge' in rule and (rule['charge']!='once' or not rule.get('total')):return None
    return rule


def read_changes(body):
    """Reject an unscoped or partial change set as a whole, including undo rows."""
    try:
        changes=json.loads(body)
    except (TypeError,ValueError,RecursionError):
        return None
    if not isinstance(changes,list) or not changes:return None
    for entry in changes:
        if not isinstance(entry,list) or len(entry)!=3:return None
        key,old,new=entry
        if (not isinstance(key,list) or not 1<=len(key)<=3
                or not all(isinstance(k,str) and k for k in key)
                or not all(v is None or isinstance(v,dict) for v in (old,new))):return None
    return changes


def settings(db,mid):
    import order_bundles
    result={'details':{},'orders':{}}
    if has_table(db,'p_cost_policy'):
        for kind,subject,day,raw in db.execute('SELECT kind,subject,since,body FROM p_cost_policy WHERE mid=?',(mid,)):
            if kind=='bundleFees' and subject=='shop':
                if version_day(day) is None:
                    result['invalidBundleDate']=True
                else:
                    result.setdefault('bundleFees',{})[day]=read_policy((kind,subject,day),raw)
    bundles=order_bundles.load(db,mid)
    if bundles:result['bundles']=bundles
    if has_table(db,'p_cost_detail'):
        for sku,day,raw in db.execute('SELECT sku,since,body FROM p_cost_detail WHERE mid=?',(mid,)):
            result['details'].setdefault(str(sku),{})[day]=read_version(raw)
    if has_table(db,'p_cost_order'):
        result['orders']={str(sn):read_order_cost(raw) for sn,raw in db.execute(
            'SELECT sn,body FROM p_cost_order WHERE mid=?',(mid,))}
    # A dedicated one-fen price adjustment is sold in units of money.
    # Neither a large quantity nor a title substring establishes that on its own.
    columns={r[1] for r in db.execute('pragma table_info(p_sale)')}
    if {'mid','sn','sku','day','qty','income','goods','goods_id'}<=columns:
        links=link_rules(db,mid)
        if links:result['supplementLinks']=links
        clock='trade_time' if 'trade_time' in columns else "''"
        for sn,sku,day,qty,title,gid,when,income in db.execute(f"""select sn,sku,day,qty,goods,goods_id,{clock},income
                from p_sale where mid=? and day is not null and (? or (qty=income and qty>0 and goods like '%差价%'))""",
                (mid,bool(links))):
            rule=links.get(str(gid))
            if str(gid) in links and rule is None:
                result.setdefault('invalidLinkOrders',[]).append(sn)
            elif adjustment_sale(sn,sku,gid,title,qty,income,rule):
                result.setdefault('supplements',{})[sn]=[str(sku),day,qty,str(gid),str(when or '')]
            elif rule and sku:
                result.setdefault('linkConflicts',{})[sn]=str(sku)
    return result


def consistent_price(rate,base):
    if not isinstance(rate,dict) or type(base) is not int or type(rate.get('unit')) is not int:
        return False
    if base<0 or rate['unit']!=base or type(rate.get('fixed')) is not int or rate['fixed']<0:
        return False
    if rate.get('charge')!='once' and ('anchor' in rate or 'total' in rate):return False
    if 'charge' in rate:
        if base or 'parts' in rate or 'once' in rate:return False
        if rate['charge']=='once':
            return (isinstance(rate.get('anchor'),str) and bool(rate['anchor']) and rate['fixed']==0
                    and type(rate.get('total')) is int and rate['total']>0)
        return rate['charge']==('order' if rate['fixed'] else 'none')
    if 'parts' not in rate:return 'once' not in rate and rate['fixed']==0
    parts,once=rate['parts'],rate.get('once')
    return (isinstance(parts,dict) and set(parts)==set(PARTS)
            and isinstance(once,list) and all(k in ('freight','pack') for k in once)
            and len(once)==len(set(once)) and all(type(v) is int and v>=0 for v in parts.values())
            and rate['fixed']==sum(parts[k] for k in once) and sum(parts.values())==base+rate['fixed'])


class Rates:
    def __init__(self,prices,options=None,*,isolate_conflicts=False):
        options=options or {}
        self.prices=defaultdict(dict)
        self.invalid=set()
        self.invalid_skus=set()
        self.invalid_orders={sn for sn,row in options.get('orders',{}).items() if row is None}
        self.invalid_orders.update(options.get('invalidLinkOrders',()))
        self.orders={sn:row for sn,row in options.get('orders',{}).items() if row is not None}
        self.bundle_fees=dict(options.get('bundleFees',{}))
        self.invalid_bundle_date=options.get('invalidBundleDate',False)
        self.bundles=options.get('bundles',{})
        self.supplements=dict(options.get('supplements',{}))
        self.links=dict(options.get('supplementLinks',{}))
        require(isolate_conflicts or not (self.invalid_orders or self.invalid_bundle_date or None in self.bundle_fees.values()
                or None in self.links.values()),'订单成本或计费规则损坏，请先恢复有效版本')
        self.link_conflicts=dict(options.get('linkConflicts',{}))
        self.link_rows=defaultdict(dict)
        self.money_skus={x[0] for x in self.supplements.values()}|set(self.link_conflicts.values())
        details=options.get('details',{})
        for row in prices:
            sku,day=str(row['sku']),row['since']
            if version_day(day) is None:
                self.invalid_skus.add(sku)
                continue
            rate=details.get(sku,{}).get(day,{'unit':row['cents'],'fixed':0})
            if not consistent_price(rate,row['cents']):
                # Never fall through to a cheaper, older version. Cost edits remain strict.
                require(isolate_conflicts,'单件成本与明细不一致，请核对')
                self.invalid.add((sku,day))
                rate=None
            self.prices[sku][day]=rate
        for sku,versions in details.items():
            for day in versions:
                if version_day(day) is None:
                    self.invalid_skus.add(sku)
                elif day not in self.prices[sku]:
                    self.invalid.add((sku,day))
                    self.prices[sku][day]=None
        require(isolate_conflicts or not (self.invalid_skus or self.invalid),'成本生效日或单件成本记录不完整')

    @classmethod
    def from_db(cls,db,mid,*,isolate_conflicts=False):
        rows=[dict(sku=s,since=d,cents=c) for s,d,c in db.execute(
            'SELECT sku,since,cents FROM p_cost WHERE mid=?',(mid,))]
        return cls(rows,settings(db,mid),isolate_conflicts=isolate_conflicts)

    def price_conflict(self,sn,sku,day,qty):
        if sn in self.invalid_orders:return True
        if not day:return False
        override=self.orders.get(str(sn),{})
        effective=override.get('dispatch',day)
        bundle=self.bundle(sn,sku,day,qty)
        if bundle and any(self.links.get(i['goods_id'],{}) is None for i in bundle['items']):return True
        if 'total' in override and not override.get('charge'):return False
        if bundle and self.fee_rule(effective) is None:return True
        if self.invalid_orders and (self.version(sku,effective)[1] or {}).get('anchor') in self.invalid_orders:return True
        if not (self.invalid or self.invalid_skus):return False
        skus=[item['sku'] for item in bundle['items']] if bundle else [str(sku)]
        return any(s in self.invalid_skus or (s,self.version(s,effective)[0]) in self.invalid for s in skus)

    def version(self,sku,day):
        if str(sku) in self.invalid_skus:return None,None
        versions=self.prices.get(str(sku),{})
        key=max((d for d in versions if d<=day),default=None)
        return key,versions.get(key)

    def bundle(self,sn,sku,day,qty):
        b=self.bundles.get(sn)
        if b and sku=='' and (day,qty)==(b['day'],b['qty']):
            return b

    def missing_items(self,sn,day):
        override=self.orders.get(str(sn),{})
        if 'total' in override:return []
        effective=override.get('dispatch',day)
        return [i for i in self.bundles[sn]['items'] if not self.version(i['sku'],effective)[1]]

    def fee_rule(self,day):
        if self.invalid_bundle_date:return None
        since=max((d for d in self.bundle_fees if d<=day),default=None)
        return self.bundle_fees.get(since,{'mode':'strict'})

    def _mixed_cost(self,items,day):
        units=0
        once={}
        rule=self.fee_rule(day)
        if rule is None:return None
        maximum=rule['mode']=='max'
        for i in items:
            _,rate=self.version(i['sku'],day)
            if i['sku'] in self.money_skus or not rate or rate.get('charge') or type(rate['unit'])!=int or rate['unit']<0:return None
            units+=rate['unit']*i['qty']
            for k in rate.get('once',()):
                charge=rate['parts'][k]
                if k not in ('freight','pack') or type(charge) is not int or charge<0:return None
                if maximum:once[k]=max(once.get(k,0),charge)
                elif once.setdefault(k,charge)!=charge:return None
        return units+sum(once.values())

    def anchor_gap(self,sku,day,exempt):
        if not exempt or str(sku) not in self.money_skus:return False
        rate=self.version(sku,day)[1] or {}
        return rate.get('charge')=='once' and rate.get('anchor') in exempt

    def sale_cost(self,sn,sku,day,qty,income,exempt,*,official=True):
        """A waived fulfilment cannot silently cancel a recorded SKU-wide charge."""
        from aftercare import no_fulfilment
        waived=official and no_fulfilment(exempt,sn,day,income,qty)
        if self.anchor_gap(sku,day,exempt):return None,waived
        if self.price_conflict(sn,sku,day,qty) and (not waived or sn in self.invalid_orders or str(sku) in self.money_skus):
            return None,waived
        if waived:return 0,True
        return self.resolve(sn,sku,day,qty),False

    def resolve(self,sn,sku,day,qty):
        """An override must still describe this same order. A missing rate remains unknown."""
        if sn in self.link_conflicts or sn in self.invalid_orders:return None
        bundle=self.bundle(sn,sku,day,qty)
        if (not sku and not bundle) or not day or type(qty)!=int or qty<=0:
            return None
        override=self.orders.get(str(sn))
        line=self.supplements.get(sn)
        special=line and line[:3]==[str(sku),day,qty]
        if line and not special:return None
        if override:
            if (str(sku),day,qty)!=(override['sku'],override['day'],override['qty']):
                return None
            import order_bundles
            if override.get('composition')!=(order_bundles.identity(bundle) if bundle else None):
                return None
            if 'total' in override:
                if override.get('charge')=='once':
                    rate=self.version(sku,day)[1]
                    if (not special or not rate or rate.get('charge')!='once'
                            or rate.get('anchor')!=sn or rate.get('total')!=override['total']):return None
                return override['total']
            day=override['dispatch']
        if bundle:return self._mixed_cost(bundle['items'],day)
        if str(sku) in self.money_skus and not special:return None
        _,rate=self.version(sku,day)
        if not rate or type(rate['unit'])!=int or rate['unit']<0:
            return None
        if rate.get('charge'):
            if not special or rate['unit'] or rate['charge'] not in ('none','once','order'):return None
            if rate['charge']=='once':
                anchor=rate.get('anchor')
                first=self.orders.get(anchor,{})
                original=self.supplements.get(anchor)
                if (sn==anchor or not original or first.get('charge')!='once' or first.get('sku')!=str(sku)
                        or original[:4]!=[str(sku),first.get('day'),first.get('qty'),line[3]]
                        or self.version(sku,original[1])[1]!=rate
                        or first.get('total')!=rate.get('total')):return None
            return rate['fixed'] if rate['charge']=='order' else 0
        if special and (rate['unit'] or line[3] in self.links):return None
        return rate['unit']*qty+rate['fixed']

    def get(self,key):
        if len(key)==3 and key[0]=='supplementLink':return self.links.get(key[1])
        if len(key)==3 and tuple(key[:2])==('bundleFees','shop'):return self.bundle_fees.get(key[2])
        return self.orders.get(key[0]) if len(key)==1 else self.prices.get(key[0],{}).get(key[1])

    def put(self,key,val):
        if len(key)==3 and key[0]=='supplementLink':
            gid=key[1]
            if val:
                self.links[gid]=val
                self.supplements.update(self.link_rows[gid])
            else:
                self.links.pop(gid,None)
                self.supplements={sn:row for sn,row in self.supplements.items() if row[3]!=gid}
                self.link_conflicts={sn:sku for sn,sku in self.link_conflicts.items() if sn not in self.link_rows[gid]}
            self.money_skus={x[0] for x in self.supplements.values()}|set(self.link_conflicts.values())
            return
        if len(key)==3:
            require(tuple(key[:2])==('bundleFees','shop'),'未知成本规则')
            target=self.bundle_fees
        else:target=self.orders if len(key)==1 else self.prices[key[0]]
        if val is None:
            target.pop(key[-1],None)
        else:
            target[key[-1]]=val


def make_rate(row):
    if 'parts' not in row:
        return {'unit':money(row.get('price')),'fixed':0}
    parts=row['parts']
    require(type(parts)==dict and set(parts)==set(PARTS),'请填写完整的分项成本')
    details={p:money(parts[p]) for p in PARTS}
    once=row.get('once',[])
    require(isinstance(once,list) and all(x in ('freight','pack') for x in once),'费用计量单位无效')
    fixed=sum(details[k] for k in set(once))
    return dict(unit=sum(details.values())-fixed,fixed=fixed,parts=details,once=sorted(set(once)))


def adjusted(old,percent,target):
    require(old,'调价日尚无成本，请先填写金额')
    require(type(percent)==str and re.fullmatch(r'-?[0-9]{1,3}(\.[0-9]{1,2})?',percent)
            and Decimal(percent)>=-100,'比例范围为 -100 至 999.99，最多两位小数')
    factor=1+Decimal(percent)/100
    def change(n):
        return int((n*factor).quantize(Decimal(1),rounding=ROUND_HALF_UP))
    if 'parts' not in old:
        require(target=='all','仅分项成本可单独调整采购价')
        r=dict(unit=change(old['unit']),fixed=0)
    else:
        parts={k:change(v) if target=='all' or k=='purchase' else v for k,v in old['parts'].items()}
        once=old['once']
        fixed=sum(parts[k] for k in once)
        r=dict(unit=sum(parts.values())-fixed,fixed=fixed,parts=parts,once=once)
    return r


def journal(db,mid):
    if not has_table(db,'p_cost_log'):
        return []
    rows=db.execute("""SELECT seq,stamp,kind,memo,changes,impact,undone FROM p_cost_log
                       WHERE mid=? ORDER BY seq DESC""",(mid,))
    result=[]
    for i,t,k,m,c,a,u in rows:
        changes,impact=read_changes(c),read_version(a)
        require(changes is not None and impact is not None,'成本变更记录损坏，暂停变更及撤销')
        result.append(dict(id=i,stamp=t,kind=k,memo=m,changes=changes,impact=impact,undo=u))
    return result


def persist(db,mid,changes,kind,memo,impact,undo=None):
    schema(db)
    for key,_,new in changes:
        if len(key)==3:
            db.execute('DELETE FROM p_cost_policy WHERE mid=? AND kind=? AND subject=? AND since=?',(mid,*key))
            if new is not None:
                db.execute('INSERT INTO p_cost_policy VALUES(?,?,?,?,?)',(mid,*key,encode(new)))
        elif len(key)==1:
            db.execute('DELETE FROM p_cost_order WHERE mid=? AND sn=?',(mid,*key))
            if new is not None:
                db.execute('INSERT INTO p_cost_order VALUES(?,?,?)',(mid,*key,encode(new)))
        else:
            db.execute('DELETE FROM p_cost_detail WHERE mid=? AND sku=? AND since=?',(mid,*key))
            if new is None:
                db.execute('DELETE FROM p_cost WHERE mid=? AND sku=? AND since=?',(mid,*key))
            else:
                db.execute("""INSERT INTO p_cost(mid,sku,since,cents) VALUES(?,?,?,?)
                  ON CONFLICT(mid,sku,since) DO UPDATE SET cents=excluded.cents""",(mid,*key,new['unit']))
                if 'parts' in new or 'charge' in new:
                    db.execute('INSERT INTO p_cost_detail VALUES(?,?,?,?)',(mid,*key,encode(new)))
    db.execute('INSERT INTO p_cost_log(mid,stamp,kind,memo,changes,impact,undone) VALUES(?,?,?,?,?,?,?)',
               (mid,dt.datetime.now(TZ).isoformat(timespec='seconds'),kind,memo,encode(changes),encode(impact),undo))


def cost_orders(data,rates):
    care=data.get('incremental',{}).get('care',{})
    exempt=care.get('exempt',{})
    pending_cost=set(care.get('pendingCostOrders',()))
    conflicts=data.get('incremental',{}).get('saleConflicts',{})
    disputed={sn for keys in conflicts.values() for sn in keys}
    sold=[r for r in data['sales'] if r.get('day') and r.get('sn')]
    counts=Counter(r['sn'] for r in sold)
    for x in sold:
        sn,sku,qty,d=x['sn'],str(x.get('sku') or ''),x.get('qty'),x['day']
        bundle=rates.bundle(sn,sku,d,qty)
        total,waived=rates.sale_cost(sn,sku,d,qty,x.get('income'),exempt,
                                    official=counts[sn]==1 and x.get('status')!='成交估算')
        conflict=sn in disputed or (d in conflicts and not conflicts[d])
        locked=('成交凭据冲突，待核' if conflict else
                '商品成本与版本明细复算不符' if total is None and rates.price_conflict(sn,sku,d,qty) else
                '发货前退款履约凭据待核' if sn in pending_cost else
                '发货前全额退款' if waived else '多行订单待分摊' if counts[sn]>1 else
                'SKU 或件数待核' if (not sku and not bundle) or type(qty)!=int or qty<=0 else
                '待官方报表' if x.get('status')=='成交估算' else '')
        override=rates.orders.get(sn)
        if counts[sn]>1 or conflict or sn in pending_cost:total=None
        order=dict(sn=sn,sku=sku,day=d,qty=qty,cost=total,locked=locked,override=override)
        if sn in rates.link_conflicts:
            order['locked']='补差价面额与订单实收不一致'
        if sn in rates.supplements:
            order['supplement']=True
            order['denomination']=rates.links.get(rates.supplements[sn][3],{}).get('denomination',1)
            if waived:order['waived']=True
            if rates.anchor_gap(sku,d,exempt):
                order['costReason']='原计费单已发货前全退，请重新确认补差价的一次性成本归属'
            elif total is None:order['costReason']='补差价件数是计价单位，请单独选择成本计法'
        if bundle:
            order['items']=[{k:i[k] for k in ('goods_id','goods','spec','sku','qty')} for i in bundle['items']]
            order['missingSkus']=[i['sku'] for i in rates.missing_items(sn,d)]
            if total is None and not locked and not order['missingSkus']:
                order['costReason']='整单运费或包装费不一致，请填写实际整单成本'
        yield x,order


def _natural(text):
    """Sort pack sizes like 2 and 10 naturally without converting identifiers to floats."""
    return [int(part) if i%2 else part for i,part in enumerate(re.split(r'([0-9]{1,32})',text.casefold()))]


def product_group(row):
    if row.get('group'):return row['group']
    if row.get('goods_id'):return 'id:'+str(row['goods_id'])
    if row.get('name') and row['name']!='历史商品':return 'name:'+row['name']
    return 'sku:'+str(row['sku'])


def product_catalog(data,orders,history=()):
    """One display order for the editor and downloads. Only shop + SKU identifies a rate."""
    catalog={}
    ids=defaultdict(set)
    names={}
    extra=(i for o in orders for i in o.get('items',()))
    for x in chain(data.get('catalog',()),data['sales'],extra):
        if not x.get('sku'):continue
        sku=str(x['sku'])
        entry=catalog.setdefault(sku,dict(sku=sku,name='',spec=''))
        name=str(x.get('name') or x.get('goods') or '').strip()
        gid=str(x.get('goods_id') or '').strip()
        if gid:
            ids[sku].add(gid)
            if name:names.setdefault(gid,name)
        entry['name']=entry['name'] or name
        entry['spec']=entry['spec'] or str(x.get('spec') or '').strip()
    for sku in history:
        catalog.setdefault(sku,dict(sku=sku,name='历史商品',spec=''))
    groups=defaultdict(list)
    for sku,r in catalog.items():
        candidates=ids[sku]
        gid=next(iter(candidates)) if len(candidates)==1 else ''
        r.update(goods_id=gid,name=names.get(gid,r['name']),missing=0,qty=0,first=None)
        # A conflicting identifier cannot be resolved by a matching title.
        r['group']='sku:'+sku if len(candidates)>1 else product_group(r)
        groups[r['group']].append(r)
    for o in orders:
        if o['cost'] is not None:continue
        if not o.get('supplement') and (o['locked'] not in ('','待官方报表') or o['override']):continue
        for item in o.get('items',[o]):
            r=catalog.get(item['sku'])
            if not r or ('items' in o and item['sku'] not in o['missingSkus']):continue
            r['missing']+=1
            r['qty']+=item['qty']
            r['first']=min(r['first'] or o['day'],o['day'])
    def priority(rows):
        return (-sum(r['missing'] for r in rows),_natural(rows[0]['name']),rows[0]['group'])
    return [r for rows in sorted(groups.values(),key=priority)
            for r in sorted(rows,key=lambda r:(_natural(r['spec']),r['sku']))]


def build_book(data,rates,log):
    sales=list(cost_orders(data,rates))
    rows=sorted((row for _,row in sales),key=lambda r:(r['day'],r['sn']),reverse=True)
    catalog=product_catalog(data,rows,rates.prices)
    # A denomination match is only an option in the owner editor, never an
    # automatic classification. Reject shared SKUs, mixed carts and partial data.
    owners={r['sku']:r['goods_id'] for r in catalog}
    candidates={}
    blocked=set(rates.links)
    for sale,r in sales:
        gid=str(sale.get('goods_id') or '')
        blocked.update(str(item['goods_id']) for item in r.get('items',()))
        if not re.fullmatch(r'[1-9][0-9]*',gid):continue
        sku,sn,qty,day=r['sku'],r['sn'],r['qty'],r['day']
        rates.link_rows[gid][sn]=[sku,day,qty,gid,str(sale.get('trade_time') or '')]
        amount=sale.get('income')
        if (owners.get(sku)!=gid or r.get('supplement') or r['locked'] or r['override']
                or not sku or type(qty) is not int or qty<=0 or type(amount) is not int
                or amount not in (qty,100*qty)):
            blocked.add(gid)
            continue
        item=candidates.setdefault(gid,dict(denomination=amount//qty,orders=0,income=0,first=day))
        if item['denomination']*qty!=amount:blocked.add(gid)
        item['income']+=amount
        item['orders']+=1
        item['first']=min(day,item['first'])
    for gid in set(candidates)-blocked:
        starts={}
        for sku,day,*_ in rates.link_rows[gid].values():starts[sku]=min(starts.get(sku,day),day)
        if any(set(rates.prices.get(sku,{}))-{day} for sku,day in starts.items()):blocked.add(gid)
    supplements=defaultdict(list)
    for r in rows:
        if r.get('supplement'):supplements[r['sku']].append(r)
    for item in catalog:
        matches=supplements.get(item['sku'])
        if not matches:continue
        matches.sort(key=lambda r:(r['day'],rates.supplements[r['sn']][4],r['sn']))
        first=matches[0]
        next_order=next((r for r in matches if not r.get('waived')),None)
        item['supplement']=dict(orders=len(matches),income=sum(r['qty']*r['denomination'] for r in matches),
                                denomination=first['denomination'],
                                day=first['day'],anchor=next_order and next_order['sn'],
                                anchorDay=next_order and next_order['day'])
    touched=set()
    undone={x['undo'] for x in log if x['undo']}
    for event in log:
        keys={tuple(c[0]) for c in event['changes']}
        event['canUndo']=not event['undo'] and event['id'] not in undone and not keys.intersection(touched) and all(
            rates.get(key)==new for key,_,new in event['changes'])
        for key in keys:
            if len(key)==3 and key[0]=='supplementLink' and any(rate.get('charge') for sku,*_ in
                    rates.link_rows[key[1]].values() for rate in rates.prices.get(sku,{}).values()):
                event['canUndo']=False
        if not event['undo'] and event['id'] not in undone:touched.update(keys)
    return dict(today=data['today'],catalog=catalog,orders=rows,versions=dict(rates.prices),log=log,
                bundleFees=dict(rates.bundle_fees),supplementLinks=dict(rates.links),
                linkCandidates={gid:v for gid,v in candidates.items() if gid not in blocked})


def supplement_changes(book,rates,row,sku,day):
    """An explicitly chosen one-time expense is one linked, reversible version and order."""
    mode=row.get('charge')
    require(mode in ('once','none','order'),'补差价商品请单独选择成本计法，不能填每件单价')
    fee=money(row.get('price'))
    require((mode=='none')==(fee==0),'无新增成本请选零成本，有成本请填写实际金额')
    item=next(x for x in book['catalog'] if x['sku']==sku)
    source=item['supplement']
    require(day==source['day'],'请按该补差价 SKU 首次成交日登记')
    require(not (set(rates.prices.get(sku,{}))-{day}),'存在其他生效版本，请先核实补差价历史成本')
    orders=[r for r in book['orders'] if r['sku']==sku or any(p['sku']==sku for p in r.get('items',()))]
    require(item['goods_id'] and orders and all(r.get('supplement')
            and (not r['locked'] or (r.get('waived') and r['locked']=='发货前全额退款'))
            and rates.supplements[r['sn']][:4]==[sku,r['day'],r['qty'],item['goods_id']] for r in orders),
            '补差价商品仍有未匹配或不同计价的订单')
    existing=rates.get([sku,day])
    anchor=source['anchor']
    previous=(existing or {}).get('anchor')
    prior=next((r for r in orders if r['sn']==previous),None)
    require(not previous or (prior and (previous==anchor or prior.get('waived'))),
            '首笔补差价订单已变化，不能重复登记')
    require(all(not r['override'] or (r['sn']==previous and r['override']==dict(
        sku=sku,qty=r['qty'],day=r['day'],total=existing.get('total'),charge='once')) for r in orders),
        '已有整单成本，不能重复计入补差价')
    require(not previous or prior['override'],'原一次性成本记录不完整')
    new=dict(unit=0,fixed=fee if mode=='order' else 0,charge=mode)
    changes=[]
    if previous and (mode!='once' or previous!=anchor):changes.append([[previous],prior['override'],None])
    if mode=='once':
        require(anchor,'补差价订单均已发货前全退，没有可归属的一次性成本订单')
        first=next(r for r in orders if r['sn']==anchor)
        new.update(anchor=anchor,total=fee)
        override=dict(sku=sku,qty=first['qty'],day=first['day'],total=fee,charge='once')
        if first['override']!=override:changes.append([[anchor],first['override'],override])
    if existing!=new:changes.insert(0,[[sku,day],existing,new])
    return changes


def changes_for(payload,book,rates):
    action=payload.get('op')
    require(action in ('set','import','adjust','order','undo','bundleFees','supplementLink'),'未知成本操作')
    known={r['sku']:r.get('goods_id','') for r in book['catalog']}
    supplements={r['sku'] for r in book['catalog'] if r.get('supplement')}
    changes=[]
    if action=='supplementLink':
        gid,unit=payload.get('goods_id'),payload.get('denomination')
        require(type(gid) is str and type(unit) is int and unit in (1,100) and gid not in rates.links
                and book['linkCandidates'].get(gid,{}).get('denomination')==unit,
                '仅可标记当前店铺已核实、所有成交均符合所选面额的商品')
        return [[['supplementLink',gid,'all'],None,{'denomination':unit}]]
    if action=='bundleFees':
        key=['bundleFees','shop',valid_date(payload.get('day'))]
        require(payload.get('mode') in ('strict','max'),'请选择同单多规格费用规则')
        new={'mode':payload['mode']}
        old=rates.get(key)
        require(old!=new,'该日规则未变化')
        return [[key,old,new]]
    if action=='undo':
        event=next((e for e in book['log'] if e['id']==payload.get('event') and e['canUndo']),None)
        require(event,'记录已撤销或有更新的变更，请刷新历史记录')
        return [[key,new,old] for key,old,new in event['changes']]
    if action=='order':
        sn=payload.get('sn')
        order=next((r for r in book['orders'] if r['sn']==sn),None)
        require(order and not order['locked'],'仅可核算已匹配且有正式报表的订单')
        require((order.get('override') or {}).get('charge')!='once','此单已记一次性成本，请在补差价 SKU 中调整')
        new=dict(sku=order['sku'],qty=order['qty'],day=order['day'])
        if order.get('items'):
            import order_bundles
            new['composition']=order_bundles.identity(rates.bundles[sn])
        if payload.get('mode')=='actual':
            new['total']=money(payload.get('total'))
        elif payload.get('mode')=='ship':
            dispatch=valid_date(payload.get('dispatch'))
            require(order['day']<=dispatch<=book['today'],'发货日须在成交日和今天之间')
            if order.get('items'):
                require(rates._mixed_cost(order['items'],dispatch) is not None,
                        '发货日缺少规格成本或整单费用冲突，请补成本或填写整单金额')
            else:
                require(rates.version(order['sku'],dispatch)[1],'发货日没有可用成本，请先补录')
            new['dispatch']=dispatch
        else:
            require(payload.get('mode')=='default','请选择核算依据')
            new=None
        require(new!=rates.get([sn]),'此订单的核算依据未改变')
        return [[[sn],rates.get([sn]),new]]
    rows=payload.get('rows')
    require(type(rows)==list and 0<len(rows)<=LIMIT,'每次请选择或导入 1 至 2000 行')
    seen=set()
    for i,row in enumerate(rows,1):
        try:
            require(type(row)==dict,'成本行格式错误')
            sku=row.get('sku')
            require(type(sku)==str and sku in known,'本店未找到该 SKU，请检查是否被 Excel 改为科学计数法')
            if action=='import' and 'goods_id' in row:
                require(row['goods_id']==known[sku],'商品 ID 与本店 SKU 不符，请重新导出核对')
            day=valid_date(row.get('day'))
            require((sku,day) not in seen,'同一 SKU 和生效日重复')
            seen.add((sku,day))
            if sku in supplements:
                require(action=='set' and 'charge' in row,
                        '补差价的件数是计价单位。请在对应 SKU 单独选择成本计法，表格留空')
                changes.extend(supplement_changes(book,rates,row,sku,day))
                continue
            require('charge' not in row,'仅限已核实的补差价商品')
            key=[sku,day]
            old=rates.get(key)
            if action=='adjust':
                require(payload.get('target') in ('purchase','all'),'请选择要调整的金额')
                new=adjusted(rates.version(sku,day)[1],payload.get('percent'),payload['target'])
            else:
                new=make_rate(row)
            require(new['unit']+new['fixed']<=10000000000,'金额超出范围')
            if old!=new:changes.append([key,old,new])
        except ValueError as e:
            line=row.get('sheet_row') if action=='import' and isinstance(row,dict) else None
            location=f'第 {line} 行' if type(line)==int else f'第 {i} 条成本记录'
            raise ValueError(f'{location}，{e}') from e
    require(changes,'没有需要保存的变化')
    return changes

def preview(book,rates,changes):
    affected=[]
    for key,old,new in changes:
        rates.put(key,new)
    waived={o['sn'] for o in book['orders'] if o.get('waived')}
    for order in book['orders']:
        if order['locked'] not in ('','待官方报表','发货前全额退款'):continue
        if order['locked']=='发货前全额退款' and not order.get('supplement'):continue
        if rates.anchor_gap(order['sku'],order['day'],waived):cost=None
        elif order.get('waived'):cost=0
        else:cost=rates.resolve(order['sn'],order['sku'],order['day'],order['qty'])
        if cost!=order['cost']:
            affected.append([order['day'],order['sn'],order['cost'],cost])
    paired=[(old,new) for _,_,old,new in affected if old is not None and new is not None]
    added=[v for _,_,old,v in affected if old is None]
    return dict(orders=len(affected),first=affected[-1][0] if affected else None,
                last=affected[0][0] if affected else None,delta=sum(y-x for x,y in paired),
                compared=len(paired),filled=len(added),filledCost=sum(added),
                removed=sum(1 for r in affected if r[-1] is None),examples=affected[:10],
                replaced=sum(len(key)==2 and old is not None and new is not None for key,old,new in changes))


def handle(folder,mid,payload=None):
    """Validate a preview again while holding the same shop lock and an SQLite writer lock."""
    import profit_store
    folder=Path(folder)
    commit=payload is not None and payload.get('action')=='commit'
    uri=(folder/'pdd.db').resolve().as_uri()+('?mode=rw' if commit else '?mode=ro')
    with closing(sqlite3.connect(uri,uri=True,timeout=5)) as db, db:
        db.execute('BEGIN IMMEDIATE' if commit else 'BEGIN')
        require(shop(db)==mid,'店铺信息已变化，请重新打开')
        data=profit_store.data(folder,mid)
        rates=Rates.from_db(db,mid)
        log=journal(db,mid)
        book=build_book(data,rates,log)
        book['revision']=digest([mid,book['today'],book['catalog'],book['orders'],book['versions'],book['bundleFees'],
                                 book['supplementLinks'],book['linkCandidates'],
                                 log[0]['id'] if log else 0])
        if payload is None:return book
        require(payload.get('revision')==book['revision'],'成本或订单已更新，请刷新后重新预览')
        require(payload.get('action') in ('preview','commit'),'需要先预览再确认')
        memo=payload.get('memo','')
        require(type(memo)==str and len(memo)<=100,'备注最多 100 字')
        changes=changes_for(payload,book,rates)
        impact=preview(book,rates,changes)
        op=payload['op']
        undo=payload.get('event') if op=='undo' else None
        ticket=digest([mid,book['revision'],op,memo,changes,impact,undo])
        if not commit:
            return dict(impact=impact,ticket=ticket,changes=changes)
        require(payload.get('ticket')==ticket,'预览结果已失效，请重新核对')
        persist(db,mid,changes,op,memo,impact,undo)
        return dict(saved=len(changes),impact=impact)
