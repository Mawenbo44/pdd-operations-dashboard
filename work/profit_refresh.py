"""Refresh official order reports in the verified merchant browser."""
import datetime as dt
import tempfile,re
from pathlib import Path
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout
from profit_collect import DATA,CM,connect_shop
from profit_import import save_orders,read_order_file
from business_ledger import TZ,ORDER_EXPORT_INTERVAL,connect,next_request
from contextlib import closing

def all_orders_response(response):
    address=urlsplit(response.url)
    if address.scheme!='https' or address.hostname!='mms.pinduoduo.com' or not address.path.endswith('/recentOrderList'):
        return False
    try:
        query=response.request.post_data_json
    except (TypeError,ValueError):
        return False
    return (isinstance(query,dict) and str(query.get('orderType'))=='0'
            and str(query.get('afterSaleType',0))=='0')


def whole_store(query):
    """Only the default all-order search can back a compact export dialog."""
    fixed={'orderType':0,'afterSaleType':0,'remarkStatus':-1,'urgeShippingStatus':-1,
           'hideRegionBlackDelayShipping':False,'pageNumber':1}
    if any(query.get(k)!=v for k,v in fixed.items()):return False
    metadata={'groupStartTime','groupEndTime','pageSize','anti_content','antiContent'}
    return all(k in fixed or k in metadata or v in ('',None,[]) for k,v in query.items())


def full_form(form,requested,confirmed=False):
    if not (re.search(r'订单状态\s*全部\s*售后状态\s*全部',form) and
            all(x.strftime('%Y-%m-%d %H:%M') in form for x in requested)):return False
    labels=('订单编号','商品ID')
    # Some merchant variants omit blank filters. The downloaded report must
    # still show both filters explicitly as 全部, and match the list count.
    if confirmed and not any(k in form for k in labels):return True
    return all(re.search(k+r'\s*(?:--|全部)(?=\s|$)',form) for k in labels)


def query_orders(page,scope=None):
    # Some stores open with this tab active. Selecting it again emits no request.
    # Initial page load can also return several different counts for the same period.
    page.get_by_text('全部订单(近3个月)',exact=True).last.click(timeout=12000)
    page.wait_for_timeout(1200)
    with page.expect_response(all_orders_response,timeout=25000) as pending:
        page.get_by_role('button',name='查询',exact=True).click(timeout=7000)
    response=pending.value
    if not response.ok:raise ValueError('全店订单列表请求未成功')
    query=response.request.post_data_json
    if scope is not None:scope['whole']=whole_store(query)
    expected=response.json()['result']['totalItemNum']
    if type(expected) is not int or expected<0:raise ValueError('全店笔数不符')
    def when(value):
        if type(value) is not int or value<=0:raise ValueError('缺少订单查询日期')
        return dt.datetime.fromtimestamp(value/1000 if value>10**12 else value,TZ).replace(second=0,microsecond=0)
    return expected,(when(query['groupStartTime']),when(query['groupEndTime']))


def report_range(text, now, requested=None):
    """Only use a recent whole-store report; exclude both partial boundary days."""
    stamp = r'(\d{4}-\d\d-\d\d \d\d:\d\d)'
    generated = re.search(r'生成报表时间[：:]\s*'+stamp, text)
    window = re.search(r'拼单成功时间\s*'+stamp+r'\s*到\s*'+stamp,text)
    if (not generated or not window or text.count('生成报表时间')!=1 or text.count('拼单成功时间')!=1
            or not re.search(r'订单状态\s*全部\s*售后状态\s*全部',text)):
        raise ValueError('未确认本次订单报表的生成时间、日期或全店范围')
    if any(not re.search(label+r'\s*全部',text) for label in ('商品ID','订单编号')):
        raise ValueError('订单导出存在额外筛选')
    created = dt.datetime.fromisoformat(generated[1]).replace(tzinfo=TZ)
    start,end = (dt.datetime.fromisoformat(x).replace(tzinfo=TZ) for x in window.groups())
    if requested is not None and (start,end)!=requested:
        raise ValueError('订单导出和查询范围不一致')
    if not 90<=(end.date()-start.date()).days<=93:
        raise ValueError('全店订单导出未覆盖近三个月')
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
   step[0]='加载近三个月订单列表'
   o=new('/orders/list')
   o.get_by_text('全部订单(近3个月)',exact=True).last.wait_for(timeout=20000)
   o.wait_for_timeout(1800)
   notice=o.locator('[data-testid="beast-core-modal"]:visible [data-testid*="close"]:visible')
   if notice.count()==1: notice.first.click(timeout=3000)
   step[0]='核对全店订单列表笔数'
   scope={}
   expected,requested=query_orders(o,scope)
   step[0]='打开批量导出并核验全店范围'
   click(o,'批量导出')
   o.get_by_text('批量导出订单',exact=True).wait_for()
   o.wait_for_timeout(750)
   form=o.locator('body').inner_text().split('批量导出订单')[-1]
   if not full_form(form,requested,scope.get('whole',False)):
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
   orders=read_order_file(file)
   step[0]='复核店铺身份'
   identity()
   step[0]='核对订单总量与历史覆盖'
   from order_windows import outside_count
   if outside_count(DATA,int(mid),orders,lo,hi,expected):return
   from order_evidence import persist,parts
   step[0]='核对并保存订单商品行'
   if len({r['订单号'].strip() for r in orders})!=len(orders):
    persist(DATA,parts,int(mid),orders,lo,hi)
    # Do not count a repeated order-level amount once per SKU in legacy profit tables.
    raise ValueError('已保留所有商品行。多行订单金额分摊待核，暂停覆盖正式实收')
   step[0]='核对并保存订单实收'
   save_orders(orders,lo,hi,int(mid),folder=DATA)
   mark(DATA,int(mid),'order_window','ok','')
   if include_payments and orders and all('支付时间' in r for r in orders):
    try:
     from payment_evidence import save
     save(DATA,int(mid),orders,lo,hi)
     mark(DATA,int(mid),'payment_export','ok','')
    except (ValueError,KeyError,ArithmeticError):
     mark(DATA,int(mid),'payment_export','error','支付证据不完整，已保留原凭据。')
   else:
    mark(DATA,int(mid),'payment_export','unavailable','未取得支付时间列，支付与成团差异继续待核。')
  finally:
   for p in reversed(pages):
    try:p.close()
    except Exception:pass

if __name__=='__main__':refresh()
