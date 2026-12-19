"""Workspace launcher: python pdd-local.py list|add NAME|sync|details|report."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get('PDD_ACCOUNT_DIR',ROOT / 'work/live-data'))
DATA.mkdir(parents=True, exist_ok=True)
os.environ.update(PDD_DATA_DIR=str(DATA), PDD_DB_PATH=str(DATA / 'pdd.db'),
                  PDD_HEALTH_PATH=str(DATA / 'health.json'), PDD_BUG_REPORT='0',
                  PDD_CH_URL='', PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
sync = ROOT / 'work/skills/pdd-sync-shop/scripts'
report = ROOT / 'work/dashboard_details.py'
args = sys.argv[1:]
if not args or args[0] not in ('list', 'add', 'sync', 'details', 'import', 'profit-refresh', 'refund-refresh', 'quick-sync', 'phase-data', 'today-sync', 'report'):
    raise SystemExit('Usage: python pdd-local.py list|add NAME|sync|details|report')
if args[0] in ('list', 'add'):
    command = [str(sync / 'chrome_manager.py'), *args]
elif args[0] == 'sync':
    command = [str(sync / 'run.py'), '--shop', args[1]] if len(args) == 2 else [str(sync / 'run.py'), '--all']
elif args[0] == 'today-sync':
    command = [str(ROOT / 'work/quick_sync.py'),'--today']
elif args[0] == 'phase-data':
    command = [str(ROOT / 'work/collect_phase.py')]
    if args[1:] in (['--repair'],['--daily']):
        command.append(args[1])
elif args[0] == 'quick-sync':
    command = [str(ROOT / 'work/quick_sync.py')]
    if args[1:]==['--daily']:
        command.append('--daily')
elif args[0] == 'refund-refresh':
    command = [str(ROOT / 'work/profit_collect.py')]
elif args[0] == 'profit-refresh':
    command = [str(ROOT / 'work/profit_refresh.py')]
elif args[0] == 'import':
    import argparse
    sys.path[:0] = [str(ROOT / 'work'), str(sync)]
    import chrome_manager as cm
    import detail_store
    parser = argparse.ArgumentParser()
    parser.add_argument('shop')
    parser.add_argument('kind', choices=detail_store.KINDS)
    parser.add_argument('csv_file', type=Path)
    parsed = parser.parse_args(args[1:])
    shop = cm.find_shop(parsed.shop)
    if not shop or not shop.get('mall_id'):
        parser.error('Registered shop required')
    with detail_store.connect() as db:
        print(detail_store.import_csv(db, parsed.kind, shop['mall_id'], parsed.csv_file))
    command = [str(report)]
elif args[0] == 'details':
    command = [str(ROOT / 'work/collect_details.py'), *args[1:]]
else:
    command = [str(report)]
if os.name=='posix':
    os.execv(sys.executable,[sys.executable,'-X','utf8',*command])
raise SystemExit(subprocess.call([sys.executable, '-X', 'utf8', *command]))
