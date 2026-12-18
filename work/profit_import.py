from pathlib import Path
from contextlib import closing
from zipfile import ZipFile
import xml.etree.ElementTree as ET,csv,io,re
import datetime as dt
import json
from profit_store import connect, cash, shop
from source_identity import verify_mall

TZ = dt.timezone(dt.timedelta(hours=8))
NO_DEAL_REFUND='未成交，退款成功'
UNDATED=('待付款','已取消','待成交',NO_DEAL_REFUND)


def beijing_time(value):
    text = str(value or '').strip()
    if text in ('', '-', '--'):
        return None
    moment = dt.datetime.fromisoformat(text)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=TZ)
    return moment.astimezone(TZ).isoformat(timespec='seconds')


def check_trade_date(row):
    when=row['订单成交时间'].strip()
    status=row['订单状态'].strip()
    if not when and status not in UNDATED:
        raise ValueError('缺少成交时间')
    if status==NO_DEAL_REFUND and (when or any(str(row.get(k) or '').strip() for k in ('发货时间','确认收货时间'))):
        raise ValueError('未成交退款与履约证据冲突')
    if when and status in UNDATED:
        raise ValueError('成交时间与订单状态冲突')
    if when:
        local = beijing_time(when)
        if not local:
            raise ValueError('成交时间格式无效')
        return local
    return ''


def check_scope(mid, rows, lo, hi):
    """CSV includes the two partial boundary days, but nothing beyond them."""
    first = str(dt.date.fromisoformat(lo) - dt.timedelta(days=1))
    last = str(dt.date.fromisoformat(hi) + dt.timedelta(days=1))
    for row in rows:
        verify_mall(row, mid)
        when = check_trade_date(row)
        if when and not first <= when[:10] <= last:
            raise ValueError('订单成交日超出官方报表区间')


def read_order_file(path):
    return read_order_report(path)[0]


def read_order_report(path):
    """Read one official CSV, optionally inside a ZIP. Never unpack to disk."""
    size_limit=128*1024*1024
    if path.stat().st_size>size_limit:raise ValueError('订单文件过大')
    if path.suffix.lower()=='.zip':
        with ZipFile(path) as z:
            files=z.infolist()
            if len(files)!=1:raise ValueError('订单压缩包应仅含一个报表')
            info=files[0]
            if (info.flag_bits&1 or not 0<info.file_size<=size_limit
                    or not re.fullmatch(r'[^/\\:]+\.csv',info.filename,re.I)):
                raise ValueError('订单压缩包格式待核')
            raw=z.read(info)
    elif path.suffix.lower()=='.csv':raw=path.read_bytes()
    else:raise ValueError('订单文件类型待核')
    try:text=raw.decode('utf-8-sig')
    except UnicodeError:text=raw.decode('gb18030')
    reader=csv.DictReader(io.StringIO(text),strict=True)
    header=reader.fieldnames or []
    required={'订单号','订单成交时间','订单状态','样式ID','商品id','商品规格','商品','商品数量(件)','商家实收金额(元)'}
    if not required.issubset(header) or len(set(header))!=len(header):raise ValueError('订单报表字段不符')
    result=[]
    for row in reader:
        if None in row or None in row.values():raise ValueError('订单报表行不完整')
        check_trade_date(row)
        result.append(row)
    # An authenticated zero-row file still has a real, independently
    # checkable header. A missing column is never evidence of zero.
    payment={'支付时间','用户实付金额(元)','平台优惠折扣(元)','商家实收金额(元)'}
    return result,payment.issubset(header)

def read(p):
 if p.suffix.lower()=='.csv':
  raw=p.read_bytes()
  try:text=raw.decode('utf-8-sig')
  except UnicodeError:text=raw.decode('gb18030')
  return list(csv.DictReader(io.StringIO(text)))
 ns='{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
 with ZipFile(p) as z:
  ss=[''.join(t.text or '' for t in si.iter(ns+'t')) for si in ET.fromstring(z.read('xl/sharedStrings.xml'))] if 'xl/sharedStrings.xml' in z.namelist() else []
  rows=[]
  for row in ET.fromstring(z.read('xl/worksheets/sheet1.xml')).iter(ns+'row'):
   vals={}
   for cell in row.findall(ns+'c'):
    k=re.match('[A-Z]+',cell.get('r'))[0];v=cell.findtext(ns+'v','')
    vals[k]=ss[int(v)] if cell.get('t')=='s' else ''.join(t.text or '' for t in cell.iter(ns+'t')) if cell.get('t')=='inlineStr' else v
   rows.append(vals)
  return [{name:r.get(k,'') for k,name in rows[0].items()} for r in rows[1:]]



def sale_rows(orders, expected_mid):
    full = {}
    for row in orders:
        verify_mall(row, expected_mid)
        sn = row['订单号'].strip()
        if not sn or sn in full:
            raise ValueError('订单号为空或重复，需核对多行金额分摊')
        when = check_trade_date(row)
        status = row['订单状态'].strip()
        day = dt.datetime.fromisoformat(when).date().isoformat() if when else None
        amount = row['商家实收金额(元)'].strip()
        qty = int(row['商品数量(件)'].strip())
        if when and (not amount or qty <= 0):
            raise ValueError('已成交订单缺少商家实收或有效件数')
        full[sn] = (expected_mid,sn,sn,row['样式ID'].strip(),row['商品'],row['商品规格'],
                    day,qty,cash(amount) if amount else None,when or None,row['商品id'].strip(),status)
    return full


def sale_conflicts(db, mid, full, scope, excluded=()):
    from import_conflicts import Conflict, SALE_REVISION
    issues = []
    for sn, line, day, sku, qty, income, gid in db.execute(
            'select sn,line,day,sku,qty,income,goods_id from p_sale where mid=? and day is not null', (mid,)):
        if sn in excluded or (day not in scope and sn not in full):
            continue
        new = full.get(sn)
        if (not new or line != sn or (day, sku, qty, income) != (new[6], new[3], new[7], new[8])
                or (gid and gid != new[10])):
            issues.append(Conflict(sn, sn, {day, new[6] if new else None}, SALE_REVISION,
                                   (day, qty, income), (new[6], new[7], new[8]) if new else None))
    return issues


def write_sales(db, full):
    db.executemany("""insert or replace into p_sale
        (mid,line,sn,sku,goods,spec,day,qty,income,trade_time,goods_id,status)
        values (?,?,?,?,?,?,?,?,?,?,?,?)""", full.values())


def save_orders(orders, lo, hi, expected_mid):
    """Legacy single-file import. The browser flow commits both ledgers together."""
    from business_ledger import dates
    scope = set(dates(dt.date.fromisoformat(lo), dt.date.fromisoformat(hi)))
    full = sale_rows(orders, expected_mid)
    with closing(connect()) as db, db:
        db.execute('begin immediate')
        if shop(db) != expected_mid:
            raise ValueError('订单报表店铺不符')
        if sale_conflicts(db, expected_mid, full, scope):
            raise ValueError('订单报表缺少历史成交单或金额变化，保留上次快照')
        write_sales(db, full)
        db.execute('insert or replace into p_loaded values(?,?,?,?,?)',
                   (expected_mid,'orders',lo,hi,len(full)))
    print('官方订单行数',len(full),'已成交',sum(bool(x[6]) for x in full.values()),flush=True)


def refund_row(mid, key, row):
    from incremental_profit import day_of
    verify_mall(row, mid)
    sn = str(row.get('orderSn') or '').strip()
    status = str(row.get('afterSalesTitle') or '').split('，')[-1].strip()
    amount = row.get('refundAmount')
    if not key or not sn or not status or type(amount) is not int or amount < 0:
        raise ValueError('售后编号、状态或退款金额无效')
    day = day_of(row['closeTime']) if status == '退款成功' else None
    return (mid,key,sn,status,day,amount,row.get('afterSalesTypeName') or '')


def upsert_refunds(db, mid, rows):
    """Check individual cases without claiming coverage of other applications that day."""
    if shop(db) != mid:
        raise ValueError('售后报表店铺不符')
    values = [refund_row(mid,k,v) for k,v in rows.items()]
    for _,key,sn,status,day,amount,_ in values:
        old = db.execute('select sn,status,day,cents from p_ref where mid=? and ref=?',(mid,key)).fetchone()
        if old and (sn != old[0] or old[2] and (day,amount) != (old[2],old[3])):
            raise ValueError('已确认退款发生变化，保留上次快照并等待复核')
    db.executemany('insert or replace into p_ref values(?,?,?,?,?,?,?)', values)
    return len(values)


def save_refunds(db, mid, rows, lo, hi):
    """Called inside the same transaction as the verified paginated source."""
    count = upsert_refunds(db, mid, rows)
    db.execute('insert or replace into p_loaded values(?,?,?,?,?)',(mid,'refunds',lo,hi,count))


def import_reports(directory,order_lo,order_hi,ref_lo,ref_hi):
    """Legacy offline imports. Unmatched dates are never guessed from creation time."""
    folder = Path(directory)
    with closing(connect()) as db:
        mid = shop(db)
    save_orders(read(max(folder.glob('*.csv'),key=lambda p:p.stat().st_mtime)), order_lo,order_hi,mid)
    refunds = read(max(folder.glob('*.xlsx'),key=lambda p:p.stat().st_mtime))
    with closing(connect()) as db, db:
        seen = set()
        has_source = db.execute("select 1 from sqlite_master where name='profit_source'").fetchone()
        for r in refunds:
            key, sn = r['售后编号'].strip(), r['订单编号'].strip()
            if not key or not sn or key in seen:
                raise ValueError('售后编号缺失或重复')
            seen.add(key)
            amount, status = cash(r['退款金额']),r['售后状态'].strip()
            day = None
            if status == '退款成功' and has_source:
                src = db.execute("select data from profit_source where shop=? and kind='refunds' and id=?",(mid,key)).fetchone()
                if src:
                    x = json.loads(src[0])
                    if x.get('closeTime') and str(x.get('orderSn')) == sn and x.get('refundAmount') == amount:
                        day = refund_row(mid,key,x)[4]
            old = db.execute('select sn,day,cents from p_ref where mid=? and ref=?',(mid,key)).fetchone()
            if old and old[1]:
                if (sn,amount,status) != (old[0],old[2],'退款成功') or (day and day != old[1]):
                    raise ValueError('售后数据冲突，请复核')
                day = old[1]
            db.execute('insert or replace into p_ref values(?,?,?,?,?,?,?)',(mid,key,sn,status,day,amount,r['退款类型']))
        # An offline file alone does not prove which days were fully exported.
