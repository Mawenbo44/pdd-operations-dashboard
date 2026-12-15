"""Store-scoped observations from a buyer's visible variant picker. No account/session data."""
from contextlib import closing
import datetime as dt
from decimal import Decimal
import json
from pathlib import Path
import re
import sqlite3

import business_ledger as ledger
import competition

URL = 'https://mobile.yangkeduo.com/goods.html?goods_id='
DAY = dt.timedelta(days=1)


def _require(ok):
    if not ok:
        raise ValueError('规格样本不完整或归属待核')


def _label(text, limit):
    _require(isinstance(text,str) and 0<len(text)<=limit and text.strip()==text and text.isprintable())
    _require(not re.search(r'https?://|[<>@]|\d{11}|收货地址|收货人|手机号',text,re.I))
    return text


def _price(cents):
    _require(type(cents) is int and 0<cents<=10**9)
    return cents


def _tag(raw):
    # Only accept an explicit lower bound from the same option, never shop/listing popularity.
    if raw=='':
        return None,''
    m=re.fullmatch(r'已拼([1-9]\d{0,7}(?:\.\d{1,3})?|0\.\d{1,3})(万?)\+(斤|件)',_label(raw,25))
    _require(m)
    count=Decimal(m[1])*(10000 if m[2] else 1)
    _require(0<count<=10**11 and count==int(count))
    return int(count),m[3]


def _parse(mid, record, now):
    _require(type(mid) is int and mid>0 and isinstance(record,dict))
    _require(type(record.get('mid')) is int and record['mid']==mid)
    goods=record.get('goodsId')
    _require(isinstance(goods,str) and re.fullmatch('[1-9][0-9]{0,19}',goods))
    checked=competition._local_stamp(record.get('checked'))
    _require(checked and checked<=now and checked[:10]>=str(dt.date.fromisoformat(now[:10])-89*DAY))
    title=_label(record.get('title'),180)
    store=_label(record.get('store'),65)
    # A direct link has no contemporaneous search-page price. Do not carry a previous quote forward.
    listed=None if record.get('listPrice') is None else _price(record['listPrice'])
    variants=record.get('variants')
    _require(isinstance(variants,list) and 0<len(variants)<=50)
    seen=set()
    out=[]
    for v in variants:
        _require(isinstance(v,dict))
        sku=_label(v.get('sku'),100)
        # Binding is established from the full selected text, not from the listing title.
        _require(sku not in seen and v.get('selected')==sku and type(v.get('quantity')) is int and v['quantity']==1)
        seen.add(sku)
        price=_price(v.get('price'))
        _require(_price(v.get('recheckedPrice'))==price)
        offer=_label(v.get('conditions'),100)
        tag=v.get('salesText','')
        sales,unit=_tag(tag)
        if tag:
            _require(v.get('tagOption')==sku and v.get('recheckedTag')==tag)
        out.append(dict(sku=sku,price=price,conditions=offer,salesText=tag,selected=v['selected'],
                        quantity=v['quantity'],recheckedPrice=v['recheckedPrice'],
                        tagOption=v['tagOption'] if tag else '',recheckedTag=v['recheckedTag'] if tag else ''))
    return dict(mid=mid,goodsId=goods,checked=checked,title=title,store=store,listPrice=listed,variants=out)


def _rows(sample):
    for item in sample['variants']:
        sales,unit=_tag(item['salesText'])
        yield dict(sku=item['sku'],price=item['price'],conditions=item['conditions'],salesText=item['salesText'],
                   channel='buyer',level='sku',key=sample['goodsId'],title=sample['title'],
                   url=URL+sample['goodsId'],checked=sample['checked'],listPrice=sample['listPrice'],
                   source='买家端选规格 · '+sample['store'],priceBasis='单件拼单价',conditionsVerified=False,
                   sales=sales,salesLower=sales is not None,salesUnit=unit,unitScope='sku',period='')


def save(db,mid,record):
    """Internal importer only. Accept a verified observation batch, never cookies, raw HTML or a client URL."""
    now=ledger.stamp()
    clean=_parse(mid,record,now)
    checked=clean['checked']
    key=(mid,checked[:10],clean['goodsId'])
    payload=json.dumps(clean,ensure_ascii=False)
    with db:
        db.execute("""create table if not exists buyer_quotes(
            mid integer, day text, goods text, checked text, report text, primary key(mid,day,goods))""")
        # Keep conflicting readings out of the daily history until checked.
        db.execute("insert or ignore into buyer_quotes values(?,?,?,?,?)",(*key,checked,payload))
        stored=db.execute('select report from buyer_quotes where mid=? and day=? and goods=?',key).fetchone()
        _require(stored and stored[0]==payload)
        db.execute("delete from buyer_quotes where mid=? and day<date(?,'-89 day')",(mid,now[:10]))


def read(folder,mid):
    result=dict(state='missing',checked=None,rows=[])
    if not (Path(folder)/'collection.db').is_file():
        return result
    now=ledger.stamp()
    try:
        with closing(ledger.connect(folder,True)) as db:
            if not db.execute("select 1 from sqlite_master where type='table' and name='buyer_quotes'").fetchone():
                return result
            history=db.execute("""select day,goods,checked,report from buyer_quotes where mid=?
                    and day between date(?,'-89 day') and ? order by checked desc""",
                    (mid,now[:10],now[:10]))
            for day,goods,checked,raw in history:
                try:
                    clean=_parse(mid,json.loads(raw),now)
                    _require(day==checked[:10] and checked==clean['checked'] and goods==clean['goodsId'])
                    result['rows'].extend(_rows(clean))
                    if not result['checked']:
                        result.update(state='ok' if day==now[:10] else 'stale',checked=checked)
                except (KeyError,TypeError,ValueError,RecursionError):
                    result['state']='unavailable'
    except sqlite3.Error:
        return dict(state='unavailable',checked=None,rows=[])
    return result
