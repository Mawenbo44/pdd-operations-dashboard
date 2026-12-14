"""Refresh official order reports in the verified merchant browser."""
import datetime as dt
import tempfile,re
from pathlib import Path
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout
from profit_collect import DATA,TZ,CM
from cdp_collect import CDP,find_pdd_page,resolve_mall_id
from profit_import import save_orders,read

def report_range(text, now):
    """Only use a recent whole-store report; exclude both partial boundary days."""
    stamp = r'(\d{4}-\d\d-\d\d \d\d:\d\d)'
    generated = re.search(r'生成报表时间[：:]\s*'+stamp, text)
    window = re.search(r'拼单成功时间\s*'+stamp+r'\s*到\s*'+stamp,text)
    if not generated or not window or not re.search(r'订单状态\s*全部\s*售后状态\s*全部',text):
        raise ValueError('未确认本次订单报表的生成时间、日期或全店范围')
    if any(not re.search(label+r'\s*全部',text) for label in ('商品ID','订单编号')):
        raise ValueError('订单导出存在额外筛选')
    created = dt.datetime.fromisoformat(generated[1]).replace(tzinfo=TZ)
    start,end = (dt.datetime.fromisoformat(x).replace(tzinfo=TZ) for x in window.groups())
    if not -60 <= (now-created).total_seconds() <= 900 or not -60 <= (now-end).total_seconds() <= 1200:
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
  state='超时' if isinstance(exc,PlaywrightTimeout) else '未通过'
  mark(DATA,mid,'order_export','error',f'官方订单报表：{step[0]}{state}。')
  raise
 mark(DATA,mid,'order_export','ok','')


def _refresh(shop,step):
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
   step[0]='加载近三个月订单列表'
   o=new('/orders/list')
   o.get_by_text('全部订单(近3个月)',exact=True).last.wait_for(timeout=20000)
   o.wait_for_timeout(1800)
   notice=o.locator('[data-testid="beast-core-modal"]:visible [data-testid*="close"]:visible')
   if notice.count()==1: notice.first.click(timeout=3000)
   with o.expect_response(lambda r:urlsplit(r.url).path.endswith('/recentOrderList') and (r.request.post_data_json or {}).get('orderType')==0) as request:
    click(o,'全部订单(近3个月)')
   expected=request.value.json()['result']['totalItemNum']
   step[0]='打开批量导出并核验全店范围'
   click(o,'批量导出')
   o.get_by_text('批量导出订单',exact=True).wait_for()
   if not re.search(r'订单状态\s*全部\s*售后状态\s*全部',o.locator('body').inner_text().split('批量导出订单')[-1]):raise ValueError('请核对订单报表是否为全部状态')
   tip=o.get_by_text('我知道了',exact=True).last
   o.wait_for_timeout(750)
   if tip.is_visible():tip.click()
   step[0]='选择对账报表'
   click(o,'对账报表')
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
   lo,hi=report_range(card.inner_text(),dt.datetime.now(TZ))
   step[0]='下载订单文件'
   download(report,button,'.csv')
   step[0]='读取订单文件'
   orders=read(next(folder.glob('*.csv')))
   step[0]='复核店铺身份'
   identity()
   step[0]='核对订单总量与历史覆盖'
   from order_windows import outside_count
   if outside_count(DATA,int(mid),orders,lo,hi,expected):return
   from order_evidence import persist,parts
   step[0]='核对并保存订单商品行'
   multi=persist(DATA,parts,int(mid),orders,lo,hi)
   if multi:
    # Do not count a repeated order-level amount once per SKU in legacy profit tables.
    raise ValueError('已保留所有商品行。多行订单金额分摊待核，暂停覆盖正式实收')
   step[0]='核对并保存订单实收'
   save_orders(orders,lo,hi,int(mid))
   from business_ledger import mark
   mark(DATA,int(mid),'order_window','ok','')
  finally:
   for p in reversed(pages):
    try:p.close()
    except Exception:pass

if __name__=='__main__':refresh()
