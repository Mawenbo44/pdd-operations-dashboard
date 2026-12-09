"""Refresh official order and after-sale reports in the verified merchant browser."""
import datetime as dt
import os,sys,time,tempfile,json,re
from pathlib import Path
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright
from profit_collect import ROOT,DATA,TZ,CM,run as collect_refund_dates
from cdp_collect import CDP,find_pdd_page,resolve_mall_id
from profit_import import import_reports,read

def refresh(reuse_orders=False):
 shop=CM.find_shop('新店铺')
 CM.ensure_chrome(shop)
 mid=shop['mall_id']
 port=shop['cdp_port']
 def identity():
  c=CDP(find_pdd_page(port)['webSocketDebuggerUrl'])
  try:resolve_mall_id(c,[],mid)
  finally:c.close()
 identity()
 today=dt.datetime.now(TZ).date()
 with tempfile.TemporaryDirectory(dir=DATA) as name,sync_playwright() as pw:
  folder=Path(name)
  ctx=pw.chromium.connect_over_cdp(f'http://127.0.0.1:{port}',timeout=25000).contexts[0]
  pages=[]
  def new(path):
   p=ctx.new_page();pages.append(p);p.goto('https://mms.pinduoduo.com'+path,wait_until='domcontentloaded');return p
  def click(p,text):p.get_by_text(text,exact=True).last.click(timeout=12000)
  def download(p,locator,ext):
   c=ctx.new_cdp_session(p)
   c.send('Browser.setDownloadBehavior',{'behavior':'allow','downloadPath':str(folder)})
   try:
    locator.wait_for(state='visible',timeout=12000)
    locator.evaluate('(button)=>button.click()')
    for _ in range(60):
     results=list(folder.glob('*'+ext))
     if len(results)==1 and not list(folder.glob('*.crdownload')):return
     p.wait_for_timeout(1000)
    raise ValueError('官方报表未完成下载')
   finally:
    c.send('Browser.setDownloadBehavior',{'behavior':'default'})
    c.detach()
  try:
   o=new('/orders/list')
   o.locator('table tbody tr').first.wait_for(timeout=20000)
   o.wait_for_timeout(1800)
   with o.expect_response(lambda r:urlsplit(r.url).path.endswith('/recentOrderList') and (r.request.post_data_json or {}).get('orderType')==0) as request:
    click(o,'全部订单(近3个月)')
   expected=request.value.json()['result']['totalItemNum']
   click(o,'批量导出')
   o.get_by_text('批量导出订单',exact=True).wait_for()
   if not re.search(r'订单状态\s*全部\s*售后状态\s*全部',o.locator('body').inner_text().split('批量导出订单')[-1]):raise ValueError('请核对订单报表是否为全部状态')
   tip=o.get_by_text('我知道了',exact=True).last
   o.wait_for_timeout(750)
   if tip.is_visible():tip.click()
   click(o,'对账报表')
   if reuse_orders:
    report=new('/orders/exportExcel')
   else:
    with ctx.expect_page(timeout=30000) as child:click(o,'生成报表')
    report=child.value;pages.append(report)
   report.wait_for_url('**/orders/exportExcel**')
   report.get_by_text('下载报表',exact=True).first.wait_for(timeout=180000)
   report.wait_for_function("()=>!document.body.innerText.includes('报表生成中')",timeout=180000)
   download(report,report.get_by_text('下载报表',exact=True).first,'.csv')
   if len(read(next(folder.glob('*.csv'))))!=expected:
    raise ValueError('官方报表行数与全部订单查询不一致，保留上一份完整快照')
   f=new('/aftersales/aftersale_list');click(f,'查询');f.wait_for_timeout(1200);click(f,'批量导出');click(f,'确认生成')
   f.wait_for_timeout(1500);click(f,'查看已生成报表')
   first=f.locator('tr').filter(has_text='生成成功').first
   first.wait_for(timeout=120000)
   if str(today) not in first.inner_text():raise ValueError('未找到今天生成的售后报表')
   download(f,first.get_by_text('导出',exact=True).last,'.xlsx')
   identity()
  finally:
   for p in reversed(pages):
    try:p.close()
    except Exception:pass
  collect_refund_dates()
  lo=(today-dt.timedelta(days=89)).isoformat();hi=(today-dt.timedelta(days=1)).isoformat()
  import_reports(folder,lo,hi,lo,hi)

if __name__=='__main__':refresh('--existing-orders' in sys.argv)

