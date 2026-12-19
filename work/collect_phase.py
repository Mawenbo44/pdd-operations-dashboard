"""Collect supplementary sources for one bound shop under the gateway operation lock."""
import datetime as dt
import os
import sys
from contextlib import closing
from pathlib import Path

import account_manager
import ad_ledger
import business_ledger as ledger
import order_evidence
import archived_orders
import traffic
import fund_view
import merchant_exports
import statement_sync
import promotion_goods
import trade_display
import discount_evidence
import receivable_check
import competition
import ops_sourcing
import ops_reviews
import retail_feed
import refund_backfill
import refund_recovery


def initialize(folder):
    with closing(ledger.connect(folder)) as db:
        for module in (order_evidence,archived_orders,ad_ledger,traffic,fund_view,merchant_exports,promotion_goods,trade_display,receivable_check):
            module.init(db)


def collect_research(folder,cdp,mid,port):
    # Optional pricing evidence must never invalidate an accounting job.
    try:
        competition.collect(folder,cdp,mid,port)
    except Exception:
        ledger.mark(folder,mid,'competition','error','平台机会商品暂不可用，保留上次快照。')
    try:
        ops_sourcing.collect(folder,cdp,mid,port)
    except Exception:
        ledger.mark(folder,mid,'wholesale','error','批发采购暂不可用，保留上次有效快照。')
    try:
        ops_reviews.collect(folder,cdp,mid,port)
    except Exception:
        ledger.mark(folder,mid,'review_mix','error','本次评价样本未能核验，保留上次结果。')
    try:
        retail_feed.collect(folder,cdp,mid,port)
    except Exception:
        ledger.mark(folder,mid,'retail_feed','error','零售线索暂不可用。')
    try:
        import launch_monitor
        launch_monitor.collect(folder,mid)
    except Exception:
        ledger.mark(folder,mid,'buyer_monitor','error','买家端未核验成功，保留上次结果。')


def run(*, discounts_only=False, repair=False, daily=False):
    from collect_details import CM,connect_shop,resolve_mall_id
    folder=Path(os.environ['PDD_ACCOUNT_DIR']).resolve()
    account=account_manager.get(folder.name)
    shop=CM.find_shop('新店铺')
    mid,port=int(account['mall']),int(account['chrome'])
    if (account['status']!='ready' or (account_manager.BASE/account['id']).resolve()!=folder
            or not mid or mid!=int(shop['mall_id']) or port!=int(shop['cdp_port'])):
        raise ValueError('绑定店铺身份不符')
    if not discounts_only:initialize(folder)
    last=dt.datetime.now(ledger.TZ).date()
    first=last-dt.timedelta(days=89)
    try:
        cdp,actual=connect_shop(shop)
    except Exception:
        ledger.mark(folder,mid,'login','error','无法连接商家后台，请检查这家店的登录状态，失效后请重新登录。')
        return 1
    failed=False
    denied=False
    waiting=False
    try:
        if mid!=int(actual):
            ledger.mark(folder,mid,'login','error','登录店铺与绑定信息不一致，请在店铺管理中重新登录。')
            return 1
        ledger.mark(folder,mid,'login','ok','')
        if discounts_only:
            try:
                discount_evidence.collect(folder,cdp,mid,port,limit=120,budget=540)
            except Exception:
                ledger.mark(folder,mid,'order_discounts','error','优惠查询中断，保留已核实记录。')
                return 1
            return 0
        archive_due=None
        recovery=[]
        if repair or daily:
            import morning_review
            recovery=[
                ('refund_days','售后申请日补采',lambda:refund_recovery.collect(folder,cdp,shop,mid,last)),
                ('trade_days','历史交易日报补采',lambda:morning_review.repair_prior(folder,cdp,mid,last)),
            ]
        yesterday=last-dt.timedelta(days=1)
        balances=[] if daily else [('fund_view','资金概览与保证金',lambda:fund_view.collect(folder,cdp,mid,port,first))]
        for source,label,collect in (
            ('bills','在线资金明细',lambda:ledger.collect_cash(folder,cdp,mid,port,first,last,closed_only=daily)),
            ('bill_export','已结日货款账单',lambda:statement_sync.repair_closed_days(folder,cdp,mid,port,first,yesterday)),
            *recovery,
            ('refund_backfill','跨期售后',lambda:refund_backfill.collect(folder,cdp,mid,first,yesterday,bound_shop=shop)),
            *balances,
            ('ad_account','推广账户',lambda:ad_ledger.collect(folder,cdp,mid,port,first,yesterday if daily else last)),
            ('traffic','商品或店铺流量',lambda:traffic.collect(folder,cdp,mid,retry=True,gaps_only=daily)),
            ('trade_display','交易日报空值复核',lambda:trade_display.collect(folder,cdp,mid,port,first,yesterday)),
            ('archive_sku','历史订单规格及跨期回款',lambda:archived_orders.collect(folder,cdp,mid,port,first)),
            ('receivables','待核回款订单',lambda:receivable_check.collect(folder,cdp,mid,first)),
            ('ad_report','推广分天报表',lambda:statement_sync.collect_reports(folder,cdp,mid,port,first,yesterday)),
            ('ad_products','推广商品分天报表',lambda:promotion_goods.collect(folder,cdp,mid,port,first,yesterday))):
            try:
                resolve_mall_id(cdp,[],mid)
                status=collect()
                if source=='bills' and status=='deferred':continue
                if status=='waiting' and source in ('trade_display','traffic'):
                    waiting=True
                    ledger.mark(folder,mid,source,'waiting','昨日'+label+'待发布，保留已有数据。')
                elif isinstance(status,dict) and source in ('ad_report','traffic','refund_backfill') and status.get('remaining'):
                    left=status['remaining']
                    if source=='ad_report':
                        note=f"推广报表尚有 {left} 天待补，消耗或修订 {status['spend']} 天，仅效果 {status['performance']} 天。"
                    elif source=='traffic':note=f'店铺流量尚有 {left} 天待补。'
                    else:note=f'跨期售后尚有 {left} 笔待查。'
                    ledger.mark(folder,mid,source,'partial',note+'保留已采结果，下轮继续。')
                    failed=True
                else:
                    if source=='traffic' and isinstance(status,dict) and status.get('productPending'):
                        waiting=True  # product_traffic has its own marker, independent of shop UV.
                    ledger.mark(folder,mid,source,'ok','')
            except ledger.IncompleteCoverage as gap:
                failed=True
                ledger.mark(folder,mid,source,'partial',str(gap))
            except ledger.CashDenied:
                denied=True  # Preserve initial timestamp for the cooldown.
            except archived_orders.ExportCooling as wait:
                archive_due=wait.until
                ledger.mark(folder,mid,source,'waiting',str(wait))
            except Exception:
                failed=True
                ledger.mark(folder,mid,source,'error',label+'未采全，保留已有记录，下轮补采。')
        # Partial discount checks do not unlock a day. Retry only missing rows.
        try:
            discount_evidence.collect(folder,cdp,mid,port)
        except Exception:
            ledger.mark(folder,mid,'order_discounts','error','订单优惠明细待补，未核对的金额保留待核。')
        if not daily:collect_research(folder,cdp,mid,port)
        # Use time already spent on other business sources. Never sleep on the
        # shop lock or generate another file after an uncertain submission.
        if archive_due and dt.datetime.now(ledger.TZ)>=archive_due:
            try:
                resolve_mall_id(cdp,[],mid)
                archived_orders.collect(folder,cdp,mid,port,first)
                ledger.mark(folder,mid,'archive_sku','ok','')
            except archived_orders.ExportCooling as wait:
                ledger.mark(folder,mid,'archive_sku','waiting',str(wait))
            except Exception:
                failed=True
                ledger.mark(folder,mid,'archive_sku','error','历史订单规格未采全，保留已有记录，下轮补采。')
    finally:
        cdp.close()
    if failed:return 1
    if denied:return ledger.CASH_ONLY_EXIT
    return 3 if waiting else 0


if __name__=='__main__':
    raise SystemExit(run(discounts_only=sys.argv[1:]==['--discounts-only'], repair=sys.argv[1:]==['--repair'],
                         daily=sys.argv[1:]==['--daily']))
