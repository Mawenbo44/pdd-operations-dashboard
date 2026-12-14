"""Monthly public sugar reference. No shop identifiers or cookies leave the service."""
from datetime import date, timedelta
from html import unescape
from http.client import HTTPSConnection, HTTPException
import json
import os
from pathlib import Path
import re
import tempfile

HOST='scs.moa.gov.cn'
ROOT='/jcyj/'
FILE=Path(__file__).resolve().parent/'accounts'/'sugar-casde.json'
BASE=dict(day='2026-12-10',period='2026/27',low=5500,high=6000,
          previous=[5500,6000],path='202612/t20261210_6490149.htm')
PATH=r'(\d{6}/t(\d{8})_\d+\.htm)'


def valid(row,today):
    if not isinstance(row,dict) or set(row)!=set(BASE):return False
    try:
        published=date.fromisoformat(row['day'])
        m=re.fullmatch(PATH,row['path'])
        return (date.fromisoformat(BASE['day'])<=published<=today and m and m[2]==published.strftime('%Y%m%d')
                and re.fullmatch(r'20\d\d/\d\d',row['period']) and type(row['previous']) is list
                and len(row['previous'])==2 and all(type(v) is int and 0<v<100000 for v in
                [row['low'],row['high'],*row['previous']]) and row['low']<=row['high'])
    except (ValueError,TypeError,KeyError):
        return False


def latest(today,path=FILE):
    try:
        record=json.loads(path.read_text(encoding='utf8'))
        if valid(record,today):return record
    except (OSError,TypeError,ValueError):
        pass
    return BASE if valid(BASE,today) else None


def parse(body,path,today):
    m=re.fullmatch(PATH,path)
    if not m:raise ValueError()
    day=date.fromisoformat(m[2][:4]+'-'+m[2][4:6]+'-'+m[2][6:])
    text=' '.join(unescape(re.sub(r'<[^>]+>',' ',body)).split())
    if '中国农产品供需形势分析' not in text:raise ValueError()
    table=text.split('中国食糖供需平衡表')[-1]
    if table==text:raise ValueError()
    header=table.split('万吨')[0]
    years=re.findall(r'20\d\d/\d\d',header)
    if len(years)<4 or years[-2]!=years[-1] or '预测' not in header:raise ValueError()
    pattern=r'国内食糖价格\s+\d+\s+\d+\s+(\d+)\s*[-—至]\s*(\d+)\s+(\d+)\s*[-—至]\s*(\d+)'
    prices=re.findall(pattern,table)
    if len(prices)!=1 or not re.search('元\\s*/\\s*吨',table.split('国内食糖价格')[0]):raise ValueError()
    a,b,low,high=map(int,prices[0])
    record=dict(day=str(day),period=years[-1],low=low,high=high,previous=[a,b],path=path)
    if not valid(record,today) or a>b:raise ValueError()
    return record


def download(path):
    if path and not re.fullmatch(PATH,path):raise ValueError()
    conn=HTTPSConnection(HOST,timeout=6)
    try:
        conn.request('GET',ROOT+path)
        response=conn.getresponse()
        if response.status!=200:raise ValueError()
        raw=response.read(3000001)
        if len(raw)>3000000:raise ValueError()
        return raw.decode('utf8')
    finally:
        conn.close()


def refresh(today,path=FILE):
    """Run after shop collection. Invalid/denied data cannot displace the last verified release."""
    old=latest(today,path)
    if old and today-date.fromisoformat(old['day'])<timedelta(days=25):
        return '沿用本期'
    try:
        listing=download('')
        candidates=re.findall(r'href=["\'](?:\./)?'+PATH+r'["\'][^>]*>[^<]*中国农产品供需形势分析[^<]*CASDE',listing,re.I)
        if not candidates:return '暂无可验证的新报告'
        target,stamp=max(candidates,key=lambda row:row[1])
        if old and stamp<=old['day'].replace('-',''):return '未发布下一期'
        result=parse(download(target),target,today)
        with tempfile.NamedTemporaryFile('w',dir=path.parent,delete=False,encoding='utf8') as tmp:
            json.dump(result,tmp)
        os.replace(tmp.name,path)
        return '已更新'
    except (OSError,HTTPException,ValueError,OverflowError):
        return '来源受限或格式待核，保留原记录'
