"""Prepare verified summaries in the existing gateway. No platform calls or database writes."""
from contextlib import contextmanager
import json
import logging
from pathlib import Path
import sqlite3
import threading
import time

import merchant_console as desk
import home_check

POLL_SECONDS = 10


def _shops(base):
    if not (base/'registry.db').is_file():return
    for row in home_check.registrations(base):
        bound=home_check.binding(base,row)
        if bound:yield bound


class Patrol:
    """One serial reader. Only file metadata is polled for unchanged books."""
    def __init__(self, base):
        self.base=Path(base).resolve()
        self.next_read={}
        self.issues={}

    def observe(self,key):
        folder,mid,label,workspace=key
        info=desk.cached_summary(folder,mid,label)
        if not info or not info.get('home'):return
        status=home_check.summarize(info)
        ref=home_check.reference(workspace,folder.name)
        if status['blocked'] and self.issues.get(key)!=info['home']['blocked']:
            self.issues[key]=info['home']['blocked']
            logging.warning('首页报表 %s 有 %d 天未发布，原因按天计可重叠 %s',
                            ref,status['blocked'],status['reasons'])
        elif not status['blocked'] and self.issues.pop(key,None):
            logging.info('首页报表 %s 当前窗口 %d 天全部通过',ref,status['ready'])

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
                if until is not None:
                    self.next_read[key]=(sig,until)
                    self.observe(key)
            except Exception:
                # A damaged book must neither expose its contents in logs nor
                # starve other stores. A new generation can be tried immediately.
                self.next_read[key]=(sig,time.monotonic()+60)
                logging.warning('店铺汇总 %s 准备未完成，将单独重试',home_check.reference(workspace,folder.name))
        for key in self.next_read.keys()-eligible:
            del self.next_read[key]
            self.issues.pop(key,None)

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
