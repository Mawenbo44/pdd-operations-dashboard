"""Per-store image library. Browser requests never cause a remote fetch."""
from contextlib import closing
import hashlib
import http.client
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit

import business_ledger as ledger

MAX_BYTES=3*1024*1024
HOST='img.pddpic.com'


def photo(product):
    for k in ('hd_thumb_url','thumb_url'):
        url=product.get(k)
        if isinstance(url,str) and len(url)<500 and re.fullmatch(
                r'https://img\.pddpic\.com/[a-zA-Z0-9_./~-]+\.(?:jpeg|jpg|png|webp)',url) and '..' not in url:
            return url


def kind(data):
    if not isinstance(data,bytes) or not 20<=len(data)<=MAX_BYTES:
        return None
    if data.startswith(b'\xff\xd8\xff') and data.endswith(b'\xff\xd9'):return 'image/jpeg'
    if data.startswith(b'\x89PNG\r\n\x1a\n'):return 'image/png'
    if data.startswith(b'RIFF') and data[8:12]==b'WEBP':return 'image/webp'


def _download(url):
    if not photo({'thumb_url':url}):return None
    with closing(http.client.HTTPSConnection(HOST,timeout=3)) as conn:
        conn.request('GET',urlsplit(url).path,headers={'Accept':'image/jpeg,image/png,image/webp'})
        r=conn.getresponse()
        if r.status!=200:return None
        data=r.read(MAX_BYTES+1)
        if kind(data) and kind(data)==r.getheader('Content-Type','').split(';')[0].strip():
            return data


def refresh(folder,mid,photos):
    """Called only after a full authorized catalog snapshot, once per store per day."""
    with closing(ledger.connect(folder)) as db:
        with db:
            db.execute("""create table if not exists launch_media(
              mid integer,gid text,title text,checked text,url text,digest text,photo blob,
              primary key(mid,gid))""")
        now=ledger.stamp()
        if db.execute('select 1 from launch_media where mid=? and substr(checked,1,10)=?',(mid,now[:10])).fetchone():
            return 0
        saved=[]
        keep=[]
        seen=set()
        grouped=sorted(photos,key=lambda p:(p['sold'],p['active']),reverse=True)
        for p in grouped:
            gid,url=p['gid'],p['url']
            if (not re.fullmatch(r'[1-9][0-9]{0,19}',gid) or not p['title'] or url in seen
                    or not photo({'thumb_url':url})):continue
            if len(seen)>=8:break
            seen.add(url)
            keep.append(gid)
            old=db.execute('select photo,digest from launch_media where mid=? and url=?',(mid,url)).fetchone()
            try:
                reuse=old and kind(old[0]) and hashlib.sha256(old[0]).hexdigest()==old[1]
                data=old[0] if reuse else _download(url)
            except (OSError,http.client.HTTPException,ValueError):
                continue
            if not kind(data):continue
            saved.append((mid,gid,p['title'][:180],now,url,hashlib.sha256(data).hexdigest(),data))
        if saved:
            with db:
                db.execute('delete from launch_media where mid=? and gid not in ('+
                           ','.join('?' for _ in keep)+')',(mid,*keep))
                db.executemany('insert or replace into launch_media values(?,?,?,?,?,?,?)',saved)
        return len(saved)


def library(folder,mid,digest=None):
    empty=[] if digest is None else None
    if not (Path(folder)/'collection.db').is_file():return empty
    with closing(ledger.connect(folder,True)) as db:
        if not db.execute("select 1 from sqlite_master where type='table' and name='launch_media'").fetchone():
            return empty
        if digest is not None:
            row=db.execute('select photo from launch_media where mid=? and digest=?',(mid,digest)).fetchone()
            if row and kind(row[0]) and hashlib.sha256(row[0]).hexdigest()==digest:return row[0]
            return None
        return [dict(goodsId=g,title=t,checked=c,key=k,url=url) for g,t,c,k,url in db.execute(
                'select gid,title,checked,digest,url from launch_media where mid=? order by checked desc,rowid limit 8',(mid,))
                if photo({'thumb_url':url}) and re.fullmatch('[a-f0-9]{64}',k)]


def upload(base,workspace,key,mall,ref,jpeg):
    """One explicit upload, never retried after an ambiguous platform result."""
    import account_manager as am
    import ops_center as center
    import launch_ops
    import ops_publish
    scope=center._shop(base,workspace,key)
    folder,mid,_=scope
    if (str(mid)!=mall or not ops_publish._canvas_jpeg(jpeg) or
            not re.fullmatch('[a-f0-9]{32}',ref) or not (folder/center.FILE).is_file()):
        raise ValueError()
    digest=hashlib.sha256(jpeg).hexdigest()
    with am.account_operation(folder),closing(sqlite3.connect(folder/center.FILE)) as db:
        if (center._shop(base,workspace,key)!=scope or
                ops_publish.status(mid).get('uploadEnabled') is not True):raise ValueError()
        records=launch_ops.load(db,mid,ref)
        if not records or records[0]['demo'] or records[0]['state']!='selected':raise ValueError()
        with db:
            db.execute('begin immediate')
            db.execute("""create table if not exists launch_upload(
                mid integer,digest text,ref text,checked text,url text,primary key(mid,digest))""")
            old=db.execute('select url from launch_upload where mid=? and digest=?',(mid,digest)).fetchone()
            if old:
                if ops_publish._image(old[0]):return old[0]
                raise ValueError()
            if db.execute('select count(*) from launch_upload where mid=? and ref=?',(mid,ref)).fetchone()[0]>=30:
                raise ValueError()
            db.execute("insert into launch_upload values(?,?,?,?,'')",(mid,digest,ref,ledger.stamp()))
        try:
            url=ops_publish.upload_image(mid,jpeg)
        except ops_publish.ImageNotSent:
            # Keep reservations for every ambiguous result, including interrupted calls.
            # Only release the new slot when the upload was provably never attempted.
            with db:
                db.execute("delete from launch_upload where mid=? and digest=? and ref=? and url=''",
                           (mid,digest,ref))
            raise
        if not ops_publish._image(url):raise ValueError()
        with db:
            db.execute('update launch_upload set url=? where mid=? and digest=?',(url,mid,digest))
        return url
