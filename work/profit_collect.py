"""Collect merchant list snapshots. Retain only operational fields."""
import os,datetime as dt
from contextlib import closing
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
DATA=Path(os.environ.get('PDD_ACCOUNT_DIR',ROOT/'work/live-data'))
os.environ.update(PDD_DATA_DIR=str(DATA),PDD_DB_PATH=str(DATA/'pdd.db'),PDD_HEALTH_PATH=str(DATA/'health.json'),PDD_BUG_REPORT='0')
from collect_details import CM,DS,connect_shop,post,resolve_mall_id
TZ=dt.timezone(dt.timedelta(hours=8))


def _pages(c, shop, mid, start, end):
    from profit_import import verify_mall
    from order_evidence import REFUND_FIELDS
    items = {}
    for page in range(1, 1001):
        data = post(c, shop['name'], '/mercury/mms/afterSales/queryList',
                    dict(orderByCreatedAtDesc=True, startCreatedTime=start, endCreatedTime=end,
                         pageNumber=page, pageSize=50),
                    lambda x: isinstance(x, dict) and isinstance(x.get('list'), list)
                    and type(x.get('total')) is int, mid=mid)
        verify_mall(data, mid)
        if page == 1:
            total = data['total']
        if data['total'] != total:
            raise ValueError('售后分页总数变化')
        for row in data['list']:
            verify_mall(row, mid)
            key = str(row.get('id') or '').strip()
            if not key or key in items:
                raise ValueError('售后分页重复或缺少编号')
            items[key] = {k: row[k] for k in REFUND_FIELDS if k in row}
        if len(items) == total:
            resolve_mall_id(c, [], mid)
            return items
        if not data['list'] or len(items) > total:
            raise ValueError('售后分页不完整')
    raise ValueError('售后列表超出本次采集上限')


def run():
    """Collect the platform's after-sales list with a stable total, including open cases."""
    from business_ledger import connect
    from incremental_profit import midnight
    from ledger_import import refund_snapshot
    from order_evidence import init
    shop = CM.find_shop('新店铺')
    c, mid = connect_shop(shop)
    with closing(c):
        now = dt.datetime.now(TZ)
        today = now.date()
        since = today - dt.timedelta(days=89)
        start, end = midnight(since), int(now.timestamp())
        with closing(connect(DATA)) as evidence:
            init(evidence)
            pending = [dt.date.fromisoformat(day) for day, in evidence.execute(
                """select distinct opened from cases where mid=? and opened<? and day is null
                   and status not in ('退款关闭','确认完成补寄','已关闭','已完成') order by opened""", (mid, str(since)))]
        items = _pages(c, shop, mid, start, end)
        refund_snapshot(DATA, mid, items, since, today, window=(start, end))
        print('售后列表行数', len(items), flush=True)
        for day in pending:
            follow = _pages(c, shop, mid, midnight(day), midnight(day+dt.timedelta(days=1))-1)
            refund_snapshot(DATA, mid, follow, day, day)


if __name__ == '__main__':
    run()
