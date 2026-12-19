"""Prepare verified summaries in the existing gateway. No platform calls or database writes."""
from contextlib import closing, contextmanager
import json
import logging
from pathlib import Path
import re
import sqlite3
import threading
import time

import merchant_console as desk

POLL_SECONDS = 10


def _shops(base):
    registry = base/'registry.db'
    if not registry.is_file() or registry.is_symlink():
        return
    with closing(sqlite3.connect(registry.resolve().as_uri()+'?mode=ro', uri=True, timeout=2)) as db:
        rows = db.execute("""select id,workspace,mall,label from accounts
            where status='ready' order by rowid""").fetchall()
    for key, workspace, mall, label in rows:
        if (not re.fullmatch('[a-f0-9]{32}',key or '') or not re.fullmatch('primary|[a-f0-9]{32}',workspace or '')
                or not re.fullmatch('[1-9][0-9]{0,18}',str(mall)) or not isinstance(label,str)):
            continue
        folder=base/key
        if folder.is_symlink() or not folder.is_dir():
            continue
        if any((folder/name).is_symlink() for name in ('pdd.db','collection.db','aftercare.db',
                'sync-status.json','incremental-v1.json','incremental-status.json','health.json')):
            continue
        if all((folder/name).is_file() for name in ('pdd.db','collection.db')):
            yield folder,int(mall),label,workspace


class Patrol:
    """One serial reader. Only file metadata is polled for unchanged books."""
    def __init__(self, base):
        self.base=Path(base).resolve()
        self.next_read={}

    def scan(self, stop):
        eligible=set()
        for folder,mid,label,workspace in _shops(self.base):
            if stop.is_set():return
            key=(folder,mid,label,workspace)
            eligible.add(key)
            sig=None
            try:
                sig=desk.fingerprint(folder)
                previous,until=self.next_read.get(key,(None,0))
                if previous==sig and time.monotonic()<until:continue
                status=folder/'sync-status.json'
                if status.is_file() and json.loads(status.read_text(encoding='utf8')).get('busy'):
                    continue
                started=time.monotonic()
                until=desk.prepare_summary(folder,mid,label,sig)
                elapsed=time.monotonic()-started
                if elapsed>=POLL_SECONDS:
                    logging.warning('店铺汇总预热用时 %.2f 秒，%s',elapsed,'已就绪' if until is not None else '未采用')
                if until is not None:self.next_read[key]=(sig,until)
            except Exception:
                # A damaged book must neither expose its contents in logs nor
                # starve other stores. A new generation can be tried immediately.
                self.next_read[key]=(sig,time.monotonic()+60)
                logging.warning('店铺汇总准备未完成，将单独重试')
        for key in self.next_read.keys()-eligible:
            del self.next_read[key]

    def run(self, stop):
        while not stop.is_set():
            try:self.scan(stop)
            except (OSError,sqlite3.Error,ValueError,TypeError):
                logging.warning('店铺登记暂不可读，将在下次检查时重试')
            stop.wait(POLL_SECONDS)


@contextmanager
def running(base):
    stop=threading.Event()
    worker=threading.Thread(name='desk-preload',target=Patrol(base).run,args=(stop,),daemon=True)
    worker.start()
    try:yield
    finally:
        stop.set()
        worker.join(timeout=2)
