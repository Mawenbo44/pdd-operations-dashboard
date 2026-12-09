from pathlib import Path
from zipfile import ZipFile
import xml.etree.ElementTree as ET,csv,io,re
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
if __name__=='__main__':
 for p in Path('work/live-data/profit-reports').iterdir():
  r=read(p);print(p.suffix,len(r),list(r[0]))
  print({k:v for k,v in r[0].items() if any(x in k for x in ('时间','金额','数量','规格','状态','SKU','货款','费用'))})
def import_reports(directory,order_lo,order_hi,ref_lo,ref_hi):
 from profit_store import connect,cash,shop
 import json,datetime as dt
 from collections import Counter
 folder=Path(directory)
 orders=read(max(folder.glob('*.csv'),key=lambda p:p.stat().st_mtime))
 refunds=read(max(folder.glob('*.xlsx'),key=lambda p:p.stat().st_mtime))
 with connect() as c:
  mid=shop(c)
  full=[]
  seen=Counter()
  for r in orders:
   sn=r['订单号'].strip()
   sku=r['样式ID'].strip()
   seen[sn]+=1
   if seen[sn]>1:raise ValueError('报表出现重复订单，需核对多行金额分摊后再导入')
   when=r['订单成交时间'].strip()
   if not when and r['订单状态'] not in ('待付款','已取消'):raise ValueError('缺少成交时间')
   if when:dt.datetime.fromisoformat(when)
   full.append((mid,sn,sn,sku,r['商品'],r['商品规格'],when[:10] or None,int(r['商品数量(件)'].strip()),cash(r['商家实收金额(元)'].strip() or '0'),when or None,r['商品id'].strip(),r['订单状态']))
  c.executemany('insert or replace into p_sale values(?,?,?,?,?,?,?,?,?,?,?,?)',full)
  c.execute('insert or replace into p_loaded values(?,?,?,?,?)',(mid,'orders',order_lo,order_hi,len(full)))
  online={}
  if c.execute("select 1 from sqlite_master where name='profit_source'").fetchone():
   online={k:json.loads(v) for k,v in c.execute("select id,data from profit_source where shop=? and kind='refunds'",(mid,))}
  unique={}
  for r in refunds:
   key=r['售后编号'].strip()
   if key in unique:raise ValueError('重复售后编号')
   amount=cash(r['退款金额']); status=r['售后状态'].strip()
   x=online.get(key,{})
   stamp=x.get('closeTime')
   when=None
   if status=='退款成功' and stamp and '退款成功' in x.get('afterSalesTitle','') and str(x['orderSn'])==r['订单编号'].strip() and x['refundAmount']==amount:
    when=dt.datetime.fromtimestamp(stamp/(1000 if stamp>10**12 else 1),dt.timezone(dt.timedelta(hours=8))).date().isoformat()
   unique[key]=(mid,key,r['订单编号'].strip(),status,when,amount,r['退款类型'])
  c.executemany('insert or replace into p_ref values(?,?,?,?,?,?,?)',unique.values())
  c.execute('insert or replace into p_loaded values(?,?,?,?,?)',(mid,'refunds',ref_lo,ref_hi,len(unique)))
  print('orders, paid, refunds, confirmed success dates:',len(full),sum(bool(x[6]) for x in full),len(unique),sum(bool(x[4]) for x in unique.values()))
