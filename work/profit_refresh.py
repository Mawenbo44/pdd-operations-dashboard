"""Refresh official order reports in the verified merchant browser."""
import datetime as dt
import sys
import tempfile,re
from pathlib import Path
from urllib.parse import urlsplit
from profit_collect import DATA,CM,connect_shop
from profit_import import read_order_report
from business_ledger import TZ,ORDER_EXPORT_INTERVAL,connect,next_request
from contextlib import closing
from order_page import (all_orders_response, whole_store, query_orders, open_order_list,
                        prepare_control, all_order_filters, READ_STEPS)


def check_window(start,end,now):
    """Reject short, stale or reversed periods before consuming an export slot."""
    if not 90<=(end.date()-start.date()).days<=93:
        raise ValueError('全店订单导出未覆盖近三个月')
    if not -60 <= (now-end).total_seconds() <= 1200:
        raise ValueError('官方报表已过期，未覆盖历史数据')


def full_form(form,requested,confirmed=False):
    # Some merchant variants omit blank filters. The downloaded report must
    # still show both filters explicitly as 全部, and match the list count.
    return (all(x.strftime('%Y-%m-%d %H:%M') in form for x in requested)
            and all_order_filters(form,dialog=True,compact=confirmed))


def report_range(text, now, requested=None):
    """Only use a recent whole-store report; exclude both partial boundary days."""
    stamp = r'(\d{4}-\d\d-\d\d \d\d:\d\d)'
    generated = re.search(r'生成报表时间[：:]\s*'+stamp, text)
    window = re.search(r'拼单成功时间\s*'+stamp+r'\s*到\s*'+stamp,text)
    if not generated or not window or text.count('生成报表时间')!=1 or text.count('拼单成功时间')!=1:
        raise ValueError('未确认本次订单报表的生成时间、日期或全店范围')
    if not all_order_filters(text):
        raise ValueError('订单导出存在额外筛选')
    created = dt.datetime.fromisoformat(generated[1]).replace(tzinfo=TZ)
    start,end = (dt.datetime.fromisoformat(x).replace(tzinfo=TZ) for x in window.groups())
    if requested is not None and (start,end)!=requested:
        raise ValueError('订单导出和查询范围不一致')
    check_window(start,end,now)
    if created<end or not -60 <= (now-created).total_seconds() <= 900:
        raise ValueError('官方报表已过期，未覆盖历史数据')
    lo,hi = start.date()+dt.timedelta(days=1),end.date()-dt.timedelta(days=1)
    if lo>hi:
        raise ValueError('缺少完整经营日')
    return str(lo),str(hi)


def refresh():
 from business_ledger import mark
 shop=CM.find_shop('新店铺')
 mid=int(shop['mall_id'])
 # Stage names are fixed. Never persist page text, order IDs or exception messages.
 step=['核对店铺身份']
 try:
  _refresh(shop,step)
 except Exception as exc:
  # Do not retry a failed browser import while recording the original error.
  timeout=getattr(sys.modules.get('playwright.sync_api'),'TimeoutError',())
  state='超时' if isinstance(exc,timeout) else '未通过'
  status='read_timeout' if state=='超时' and step[0] in READ_STEPS else 'error'
  mark(DATA,mid,'order_export',status,f"官方订单报表：{''.join(step[1:])}{step[0]}{state}。")
  raise
 mark(DATA,mid,'order_export','ok',''.join(step[1:]))


def _refresh(shop,step):
 step[0]='加载浏览器组件'
 from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout
 step[0]='核对店铺身份'
 mid=shop['mall_id']
 port=shop['cdp_port']
 def identity():
  c,actual=connect_shop(shop)
  try:
   if int(actual)!=int(mid):raise ValueError('订单报表店铺不符')
  finally:c.close()
 identity()
 with tempfile.TemporaryDirectory(dir=DATA) as name,sync_playwright() as pw:
  folder=Path(name)
  ctx=pw.chromium.connect_over_cdp(f'http://127.0.0.1:{port}',timeout=25000).contexts[0]
  pages=[]
  def new(path):
   p=ctx.new_page();pages.append(p);p.goto('https://mms.pinduoduo.com'+path,wait_until='domcontentloaded');return p
  def click(p,text):p.get_by_text(text,exact=True).last.click(timeout=12000)
  def download(p,locator):
   c=ctx.new_cdp_session(p)
   c.send('Browser.setDownloadBehavior',{'behavior':'allow','downloadPath':str(folder)})
   try:
    locator.wait_for(state='visible',timeout=12000)
    locator.evaluate('(button)=>button.click()')
    for _ in range(60):
     results=[f for f in folder.iterdir() if f.suffix.lower() in ('.csv','.zip')]
     if len(results)==1 and not list(folder.glob('*.crdownload')):return results[0]
     p.wait_for_timeout(1000)
    raise ValueError('官方报表未完成下载')
   finally:
    c.send('Browser.setDownloadBehavior',{'behavior':'default'})
    c.detach()
  try:
   o,expected,requested,whole=open_order_list(ctx,identity,step)
   pages.append(o)
   step[0]='核验全店查询范围'
   if not whole:raise ValueError('全店订单列表筛选条件未确认')
   check_window(*requested,dt.datetime.now(TZ))
   step[0]='打开批量导出并核验全店范围'
   export=o.get_by_text('批量导出',exact=True).filter(visible=True)
   prepare_control(o,export,step)
   export.click(timeout=12000)
   o.get_by_text('批量导出订单',exact=True).wait_for()
   o.wait_for_timeout(750)
   form=o.locator('body').inner_text().split('批量导出订单')[-1]
   if not full_form(form,requested,whole):
    raise ValueError('请核对订单报表是否为全部状态')
   tip=o.get_by_text('我知道了',exact=True).last
   if tip.is_visible():tip.click()
   step[0]='检查订单导出间隔'
   identity()
   with closing(connect(DATA)) as db:
    prev=db.execute("select stamp from source_state where mid=? and source='order_request'",(mid,)).fetchone()
    if prev and dt.datetime.now(TZ)<next_request(prev[0],ORDER_EXPORT_INTERVAL):
     raise ValueError('等待订单报表导出间隔')
   from business_ledger import mark
   step[0]='核对支付与成交报表字段'
   from payment_export import select
   include_payments=select(o)
   if not include_payments:click(o,'对账报表')
   identity()
   mark(DATA,int(mid),'order_request','ok','')
   step[0]='等待平台生成报表'
   try:
    with ctx.expect_page(timeout=15000) as child:click(o,'生成报表')
    report=child.value;pages.append(report)
   except PlaywrightTimeout:
    # A recently completed export can be reused only after range and total checks.
    report=new('/orders/exportExcel')
   report.wait_for_url('**/orders/exportExcel**')
   report.get_by_text('下载报表',exact=True).first.wait_for(timeout=180000)
   report.wait_for_function("()=>!document.body.innerText.includes('报表生成中')",timeout=180000)
   button=report.get_by_text('下载报表',exact=True).first
   step[0]='核验报表所属日期及筛选条件'
   card=button.locator('xpath=ancestor::*[contains(., "拼单成功时间") and contains(., "生成报表时间")][1]')
   if urlsplit(report.url).hostname!='mms.pinduoduo.com':raise ValueError('订单报表页面已跳转')
   lo,hi=report_range(card.inner_text(),dt.datetime.now(TZ),requested)
   step[0]='下载订单文件'
   file=download(report,button)
   step[0]='读取订单文件'
   orders,payments=read_order_report(file)
   step[0]='复核店铺身份'
   identity()
   step[0]='核对订单总量与历史覆盖'
   from order_windows import outside_count,missing_coverage
   def verify_import():
    step[0]='回读近三个月订单、支付与销售记录'
    if missing_coverage(DATA,int(mid),dt.datetime.now(TZ).date()):
     raise ValueError('完整自然日覆盖或逐单记录不全，下轮补采')
   if outside_count(DATA,int(mid),orders,lo,hi,expected):
    verify_import()
    return
   from ledger_import import order_snapshot
   step[0]='核对并保存订单商品行、实收和支付证据'
   try:
    order_snapshot(DATA,int(mid),orders,lo,hi,payments=payments)
   except (ValueError,KeyError,ArithmeticError):
    mark(DATA,int(mid),'order_window','error','订单商品行、实收或支付凭据待核。')
    if payments:mark(DATA,int(mid),'payment_export','error','支付证据未完整核实，已保留原凭据。')
    raise
   mark(DATA,int(mid),'order_window','ok','')
   if payments:
    mark(DATA,int(mid),'payment_export','ok','')
   else:
    mark(DATA,int(mid),'payment_export','unavailable','未取得完整支付字段，下轮补采支付与成交证据。')
   verify_import()
  finally:
   for p in reversed(pages):
    try:p.close()
    except Exception:pass

if __name__=='__main__':refresh()
