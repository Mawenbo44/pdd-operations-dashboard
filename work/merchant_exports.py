"""Validate merchant-generated reports before publishing a complete range."""
from collections import Counter, defaultdict
import csv
import datetime as dt
import hashlib
import json
import re
from pathlib import Path
import zipfile

from business_ledger import dates, TZ, stamp, record, check_bill_counts, bill_match_key
from profit_store import cash


class PromotionConflict(ValueError):
    """File totals are valid but an individual day conflicts with prior evidence."""


def require(condition,msg):
    if not condition:
        raise ValueError(msg)


def init(db):
    db.executescript("""
    create table if not exists verified_files(
        mid integer,kind text,lo text,hi text,digest text,checked text,n integer,
        primary key(mid,kind,lo,hi,digest));
    create table if not exists ad_performance(
        mid integer,day text,gmv integer,net integer,settled integer,orders integer,
        netorders integer,settledorders integer,views integer,clicks integer,checked text,
        digest text,primary key(mid,day));
    create table if not exists promotion_revisions(
        mid integer,day text,previous integer,incoming integer,prior_digest text,digest text,
        checked text,decision text,primary key(mid,day,prior_digest,digest,decision));
    create table if not exists promotion_components(
        mid integer not null,day text not null,digest text not null,checked text not null,
        total integer not null,spend integer not null,coupon integer not null,
        primary key(mid,day,digest),check(total=spend+coupon and spend>=0 and coupon>=0));
    create table if not exists promotion_report(
        mid integer,day text,amount integer,checked text,digest text,primary key(mid,day));
    """)


def provenance(db,mid,kind,start,end,file,n):
    digest=hashlib.sha256(Path(file).read_bytes()).hexdigest()
    require(mid and not db.execute('select 1 from verified_files where digest=? and mid!=?',(digest,mid)).fetchone(),
            '报表店铺身份错误')
    db.execute('insert or ignore into verified_files values(?,?,?,?,?,?,?)',
               (mid,kind,str(start),str(end),digest,stamp(),n))
    return digest


def parse_promotion(rows,start,end,*,components=None):
    require(len(rows)>2 and rows[0] and rows[0][0]=='日期' and rows[-1] and rows[-1][0]=='总计',
            '推广报表表头或总计不符')
    header=rows[0]
    # New reports include settlement coupons in total marketing cost.
    # Only the promotion component corresponds to the ad account.
    split=('总营销花费(元)','推广花费(元)','结算券花费(元)')
    if any(k in header for k in split):
        require('花费(元)' not in header and all(header.count(k)==1 for k in split),'营销花费拆分不完整')
        columns=[header.index(k) for k in split]
    else:
        require(header[1:2]==['花费(元)'] and header.count('花费(元)')==1,'推广报表花费列不明确')
        columns=[1]
    def amounts(row):
        require(len(row)>max(columns),'推广花费字段不全')
        values=[]
        for i in columns:
            text=str(row[i]).strip()
            require(re.fullmatch(r'(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:[.][0-9]{1,2})?',text),
                    '推广花费格式错误')
            values.append(cash(text.replace(',','')))
        require(len(values)==1 or values[0]==values[1]+values[2],'总营销花费与推广、结算券不符')
        return values
    parsed={}
    for row in rows[1:-1]:
        require(row and isinstance(row[0],str),'推广报表日期缺失')
        day=str(dt.date.fromisoformat(row[0]))
        require(day not in parsed,'推广报表日期重复')
        parsed[day]=amounts(row)
    require(set(parsed)==set(dates(start,end)),'推广分天报表不完整')
    require([sum(col) for col in zip(*parsed.values())]==amounts(rows[-1]),'推广分天合计与总额不符')
    if components is not None and len(columns)==3:
        components.update((d,tuple(v)) for d,v in parsed.items())
    return {d:v[1] if len(v)>1 else v[0] for d,v in parsed.items()}


def parse_performance(rows):
    fields=['交易额(元)','净交易额(元)','结算交易额(元)','成交笔数','净成交笔数','结算成交笔数','曝光量','点击量']
    if not all(rows[0].count(k)==1 for k in fields):return {}
    idx=[rows[0].index(k) for k in fields]
    def count(raw):
        # xlrd returns number cells as floats. Never truncate a fractional count.
        if type(raw) is float:
            require(raw.is_integer() and 0<=raw<2**53,'推广笔数或流量不是有效整数')
            return int(raw)
        text=str(raw).strip()
        require(re.fullmatch(r'(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)',text),'推广笔数或流量不完整')
        digits=text.replace(',','')
        require(len(digits)<=16,'推广笔数或流量超出范围')
        return int(digits)
    def metrics(row):
        return [cash(str(row[j]).strip().replace(',','')) for j in idx[:3]]+[count(row[j]) for j in idx[3:]]
    parsed={row[0]:metrics(row) for row in rows[1:-1]}
    require([sum(col) for col in zip(*parsed.values())]==metrics(rows[-1]),'推广效果分天合计不符')
    return parsed


def save_promotion(db,mid,file,start,end,*,target_day=None):
    try:
        import xlrd
    except ModuleNotFoundError:
        from vendor import xlrd
    with xlrd.open_workbook(str(file),on_demand=True) as book:
        require(book.nsheets==1,'报表工作表数量不符')
        sh=book.sheet_by_index(0)
        rows=[sh.row_values(i) for i in range(sh.nrows)]
    breakdown={}
    parsed=parse_promotion(rows,start,end,components=breakdown)
    try:performance=parse_performance(rows)
    except (ValueError,IndexError):performance={}
    require(end<dt.datetime.now(TZ).date(),'当日推广尚未结算')
    # Keep the digest, row count and validation of the entire download.
    # The extra date of a single-day repair is not an import request.
    scope=set(parsed) if target_day is None else {str(target_day)}
    require(scope<=parsed.keys(),'补采日期不在推广分天报表范围内')
    from business_ledger import ad_days,promotion_conflicts,promotions
    rejected=set()
    with db:
        db.execute('begin immediate')
        digest=provenance(db,mid,'promotion',start,end,file,len(parsed))
        previous={d:(v,k) for d,v,k in db.execute("""select day,amount,digest from promotion_report
            where mid=? and day between ? and ?""",(mid,min(scope),max(scope)))}
        pending=promotion_conflicts(db,mid)
        usable=promotions(db,mid)
        changed={d for d,(v,_) in previous.items() if parsed[d]!=v}
        review=changed|(pending & scope)
        known=review and db.execute("select 1 from sqlite_master where name='ad_flow'").fetchone()
        accounts=ad_days(db,mid) if known else {}
        now=stamp()
        # A companion day is not an authorized replacement. Queue its own
        # read on disagreement without changing coverage or admitting a fee.
        for day in parsed.keys()-scope:
            if day in usable and parsed[day]!=usable[day]:
                db.execute("""insert or ignore into source_days
                    values(?,'ad_spend_recheck',?,'pending',null,null,?)""",(mid,day,now))
        db.executemany("delete from source_days where mid=? and source='ad_spend_recheck' and day=?",
                       [(mid,day) for day in sorted(scope)])
        for day in sorted(review):
            account=accounts.get(day)
            accepted=(account and account['settled'] and not account['unknown'] and account['spend']==parsed[day])
            before,proof=previous.get(day,(None,''))
            decision='accepted' if accepted else 'disputed'
            db.execute("insert or ignore into promotion_revisions values(?,?,?,?,?,?,?,?)",
                (mid,day,before,parsed[day],proof,digest,now,decision))
            if accepted:
                db.execute("delete from source_days where mid=? and day=? and source='ad_spend_conflict'",(mid,day))
            else:
                rejected.add(day)
                db.execute("""insert or replace into source_days
                    values(?,'ad_spend_conflict',?,'conflict',null,null,?)""",(mid,day,now))
        # Accept the other days only after verifying the whole file and its totals.
        # Optional traffic metrics can neither veto nor replace verified spend.
        allowed=scope-rejected
        if breakdown:
            db.executemany("""insert into promotion_components values(?,?,?,?,?,?,?)
                on conflict(mid,day,digest) do update set checked=excluded.checked""",
                [(mid,d,digest,now,*breakdown[d]) for d in sorted(allowed)])
        if performance:
            db.executemany('insert or replace into ad_performance values(?,?,?,?,?,?,?,?,?,?,?,?)',
                           [(mid,d,*performance[d],now,digest) for d in sorted(allowed)])
            record(db,mid,'ad_performance',dict.fromkeys(allowed,1))
        else:
            db.executemany('''insert into source_days values(?,'ad_performance',?,'partial',null,null,?)
                on conflict(mid,source,day) do update set status='partial',attempt=excluded.attempt''',
                [(mid,d,now) for d in sorted(allowed)])
        db.executemany('''insert into promotion_report values(?,?,?,?,?)
            on conflict(mid,day) do update set amount=excluded.amount,checked=excluded.checked,
            digest=excluded.digest where ? or amount<>excluded.amount''',
            [(mid,d,parsed[d],now,digest,bool(performance) or d not in usable) for d in sorted(allowed)])
    if rejected:raise PromotionConflict('推广报表修订，与已结推广账户核对后再采用')
    return len(scope)


def classify(kind,note,desc,amount):
    if kind=='优惠券结算':
        if desc=='交易退款-优惠券结算' and amount<0:return '退款退优惠券'
        if desc=='交易收入-优惠券结算' and amount>0:return '优惠券补贴'
    if (kind=='技术服务费' and amount>0 and
            re.fullmatch(r'(?:(?:交易退款|订单退款)[- ]?)?(?:(?:基础)?技术服务费返还|返还(?:基础)?技术服务费|返还)',note)):
        return '技术服务费返还'
    if kind=='转账':return '转账支出' if amount<0 else '转账收入'
    if kind=='其他' and desc.startswith('其他收入-'):return '其他收入'
    return kind


def read_statement(file,start,end):
    with zipfile.ZipFile(file) as z:
        infos=z.infolist()
        require(len(infos)==1 and infos[0].filename.lower().endswith('.csv') and
                infos[0].file_size<50000000,'货款账单文件无效')
        b=z.read(infos[0])
    try:text=b.decode('utf-8-sig')
    except UnicodeError:text=b.decode('gb18030')
    lines=text.strip().splitlines()
    require(lines[0].strip()=='拼多多店铺账务明细查询','账单类型有误')
    require(lines[2].split()==[f'起始时间：{start}','00:00:00',f'终止时间：{end}','23:59:59'],'账单日期不一致')
    require(lines[4]=='商户订单号,发生时间,收入金额（+元）,支出金额（-元）,账务类型,备注,业务描述','账单字段变化')
    require(lines[-1].startswith('#导出时间：') and not lines[-5].strip(),'账单末尾缺失')
    require(dt.datetime.fromisoformat(lines[-1].split('：',1)[1]).date()>end,'只导入已结束的自然日')
    grouped={d:[] for d in dates(start,end)}
    amounts=[]
    for row in csv.reader(lines[5:-5],strict=True):
        require(len(row)==7,'账单列数异常')
        sn,when,incoming,outgoing,kind,note,description=[v.strip() for v in row]
        if sn=='-':sn=''
        at=dt.datetime.strptime(when,'%Y-%m-%d %H:%M:%S').replace(tzinfo=TZ)
        day=when[:10]
        a,b=cash(incoming),cash(outgoing,True)
        require(day in grouped and b<=0 and bool(a)!=bool(b) and kind,'账单行异常')
        code,sep,desc=description.partition('|')
        require(sep and code.isdigit() and desc,'缺少账务类型')
        amount=a+b
        detail=classify(kind,note,desc,amount)
        grouped[day].append((int(at.timestamp()),sn,amount,kind,detail,desc,code))
        amounts.append(amount)
    for sign,line,name in ((-1,lines[-4],'支出'),(1,lines[-3],'收入')):
        m=re.fullmatch('#'+name+'合计：([0-9]+)笔(-?[0-9.]+)元',line)
        vals=[v for v in amounts if sign*v>0]
        require(m and int(m[1])==len(vals) and cash(m[2],True)==sum(vals),'收支合计不符')
    total=re.fullmatch('#总计：(-?[0-9.]+)元',lines[-2])
    require(total and cash(total[1],True)==sum(amounts),'账单总额不符')
    return grouped


def save_statement(db,mid,file,start,end):
    grouped=read_statement(file,start,end)
    counts={d:len(v) for d,v in grouped.items()}
    existing=defaultdict(list)
    with db:
        db.execute('begin immediate')
        check_bill_counts(db,mid,start,end,counts)
        digest=provenance(db,mid,'bills',start,end,file,sum(counts.values()))
        for r in db.execute('select day,bid,sn,amount,kind,detail,description,meta from bills where mid=? and day between ? and ?',
                            (mid,str(start),str(end))):
            day,bid,sn,amount,kind,detail,desc,meta=r
            when=json.loads(meta)['createdAt']
            existing[day].append((when//1000 if when>10**12 else when,sn,amount,kind,detail,desc))
        added=0
        for day,rows in grouped.items():
            observed=Counter(bill_match_key(*x) for x in existing[day])
            require(not (observed-Counter(bill_match_key(*x[:6]) for x in rows)),'导出与已入库流水不一致')
            for idx,row in enumerate(rows):
                key=bill_match_key(*row[:6])
                if observed[key]:
                    observed[key]-=1
                    continue
                at,sn,amount,kind,detail,desc,code=row
                # Export lacks a platform bill ID. Store a local reference, never claim it is an official ID.
                ref=f'导出-{day}-{digest[:10]}-{idx+1}'
                db.execute('insert into bills values(?,?,?,?,?,?,?,?,?)',
                    (mid,ref,day,sn,amount,kind,detail,desc,json.dumps(dict(createdAt=at,source='export',code=code))))
                added+=1
        record(db,mid,'bills',counts)
    return added,sum(map(len,existing.values()))
