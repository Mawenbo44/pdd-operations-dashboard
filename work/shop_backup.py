"""Private SQLite snapshots. Verify in a disposable directory, never over a live shop."""
from contextlib import closing, ExitStack
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import zipfile

import account_manager as am
import profit_store
from business_ledger import TZ

FILES=('pdd.db','collection.db','incremental-v1.json','incremental-status.json','sync-status.json','jobs.db','aftercare.db','decisions.db','operations.db')
ROOT=am.ROOT.parent/'shop-snapshots'
FORMAT='store-snapshot-v1'
STORE_ID=re.compile('[a-f0-9]{32}')


def check(condition,message):
    if not condition:raise ValueError(message)


def database(path):
    return sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=12)


def db_copy(src,dest):
    with closing(database(src)) as source,closing(sqlite3.connect(dest)) as target:
        source.backup(target,pages=512,sleep=.1)


def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda:f.read(1<<20),b''):h.update(block)
    return h.hexdigest()


def bound_shops(reg):
    """A failed login can leave a bound shop in retry with both ledgers intact."""
    shops={}
    for key,mid,status in reg.execute('select id,mall,status from accounts order by id'):
        check(status!='binding','绑定进行中，请稍后备份')
        if status=='retry' and mid in (None,''):
            continue  # An initial scan has not established a shop identity.
        check(status in ('ready','retry') and STORE_ID.fullmatch(key) and
              re.fullmatch('[1-9][0-9]*',str(mid)), '店铺登记状态或标识错误')
        shops[key]=mid
    return shops


def verify_store_rows(db, mid):
    """Check every persisted shop key, including optional and pre-migration tables."""
    from source_identity import verify_daily_owners
    expected = str(mid)
    check(re.fullmatch('[1-9][0-9]*', expected), '缺少已登记店铺编号')
    verify_daily_owners(db,mid)
    for table, in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        columns = {col.lower() for col, in db.execute('SELECT name FROM pragma_table_info(?)', (table,))}
        keys = columns.intersection(('mid', 'mall_id'))
        if table.lower() in ('profit_source', 'profit_scope'):
            check('shop' in columns, '原始凭据缺少店铺字段')
            keys.add('shop')
        if table.lower() in ('source_days', 'items', 'journal', 'review', 'service_review', 'bills'):
            check('mid' in keys, '业务表缺少店铺字段')
        name = '"' + table.replace('"', '""') + '"'
        for key in keys:
            # Early collectors used 0 for an unidentified catalog snapshot.
            # Never allow that placeholder in financial or manual adjustment rows.
            legacy = (key == 'mall_id' and table.lower() in
                      ('goods_snapshot', 'sku_snapshot', 'sync_snapshot', 'shop_daily', 'commit_events'))
            query = f'SELECT 1 FROM {name} WHERE CAST("{key}" AS TEXT) IS NOT ?'
            if legacy:
                query += f' AND "{key}" != 0 AND "{key}" IS NOT NULL'
            check(not db.execute(query + ' LIMIT 1', (expected,)).fetchone(), '账本记录与登记店铺不符')


def verify_books(folder, mid):
    """The primary identity must be independently provable, even for an empty shop."""
    for name in ('pdd.db', 'collection.db'):
        path = folder / name
        check(path.is_file() and not path.is_symlink(), '缺少已绑定店铺账簿')
        with closing(database(path)) as db:
            db.execute('BEGIN')
            if name == 'pdd.db':
                check(str(profit_store.shop(db)) == str(mid), '主账店铺数据不一致')
            else:
                check(profit_store.has_table(db, 'source_days'), '缺少采集覆盖表')
            verify_store_rows(db, mid)


def validate_dir(root,manifest):
    check(manifest.get('format')==FORMAT and 'registry.db' in manifest['files'],'备份格式错误')
    for name,checksum in manifest['files'].items():
        path=root/name
        check(digest(path)==checksum,'文件校验不一致')
        if name.endswith('.db'):
            with closing(database(path)) as conn:
                check(conn.execute('pragma integrity_check').fetchone()==('ok',),'恢复检查失败')
        else:
            data=json.loads(path.read_text(encoding='utf8'))
            if name.endswith(('/incremental-v1.json','/incremental-status.json')):
                check(isinstance(data,dict) and str(data.get('mid'))==str(manifest['shops'][name.split('/')[0]]),
                      '增量店铺不一致')
    with closing(database(root/'registry.db')) as reg:
        bound=bound_shops(reg)
    check(bound==manifest['shops'],'注册表与店铺清单不一致')
    for key,mid in bound.items():
        for name in ('pdd.db','collection.db'):
            check(key+'/'+name in manifest['files'],'缺少已绑定店铺账簿')
        verify_books(root/key, mid)
        for name in ('operations.db', 'aftercare.db', 'decisions.db', 'jobs.db'):
            if key+'/'+name in manifest['files']:
                with closing(database(root/key/name)) as db:
                    if name == 'operations.db':
                        check(all(profit_store.has_table(db, tab) for tab in ('items','journal')),
                              '缺少商品运营记录表')
                    verify_store_rows(db, mid)
    return len(bound)


def restore_copy(archive,target):
    """Only extract validated allowlisted data to a brand new, private directory."""
    target=Path(target)
    check(not target.exists(),'恢复目录须为全新目录')
    with zipfile.ZipFile(archive) as z:
        names=z.namelist()
        check(len(set(names))==len(names),'文件清单重复')
        manifest=json.loads(z.read('manifest.json'))
        check(set(names)==set(manifest['files'])|{'manifest.json'},'文件清单不匹配')
        allowed={'registry.db'}|{key+'/'+f for key in manifest['shops'] if STORE_ID.fullmatch(key) for f in FILES}
        check(set(manifest['files'])<=allowed,'备份内容超出允许范围')
        target.mkdir(mode=0o700)
        for name in manifest['files']:
            out=target/name
            out.parent.mkdir(mode=0o700,exist_ok=True)
            with z.open(name) as src,out.open('xb') as dest:shutil.copyfileobj(src,dest)
            out.chmod(0o600)
    return validate_dir(target,manifest)


def create(destination=None,*,base=None,now=None):
    base=Path(base or am.BASE)
    root=Path(destination or ROOT)
    now=now or dt.datetime.now(TZ)
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    check(not root.is_symlink() and not base.is_symlink(),'备份路径异常')
    check(shutil.disk_usage(root).free>256*1024**2,'备份空间不足')
    with tempfile.TemporaryDirectory(dir=root,prefix='.snapshot-') as tmp:
        staging=Path(tmp)/'source';staging.mkdir(mode=0o700)
        with closing(database(base/'registry.db')) as db:
            bound=bound_shops(db)
        with ExitStack() as locks:
            for key in bound:
                check(not (base/key).is_symlink(),'店铺路径异常')
                locks.enter_context(am.account_operation(base/key))
            db_copy(base/'registry.db',staging/'registry.db')
            for key in bound:
                (staging/key).mkdir(mode=0o700)
                for name in FILES:
                    src=base/key/name
                    if not src.is_file():continue
                    check(not src.is_symlink(),'数据文件路径异常')
                    if name.endswith('.db'):db_copy(src,staging/key/name)
                    else:shutil.copyfile(src,staging/key/name)
        # The staging directory is private and immutable from this point.
        # Validate each copy before compression and the restored archive again
        # afterwards, with no shop locks held during either full scan.
        for path in staging.rglob('*.db'):
            with closing(database(path)) as db:
                check(db.execute('pragma integrity_check').fetchone()==('ok',),'数据库检查失败')
        files={x.relative_to(staging).as_posix():digest(x) for x in staging.rglob('*') if x.is_file()}
        manifest=dict(format=FORMAT,stamp=now.isoformat(timespec='seconds'),shops=bound,files=files)
        archive=Path(tmp)/'backup.zip'
        with zipfile.ZipFile(archive,'x',zipfile.ZIP_DEFLATED,compresslevel=6) as z:
            for name in files:z.write(staging/name,name)
            z.writestr('manifest.json',json.dumps(manifest))
        restored=restore_copy(archive,Path(tmp)/'verify')
        archive.chmod(0o600)
        dest=root/('stores-'+now.strftime('%Y%m%d-%H%M%S-%f')+'.zip')
        check(not dest.exists(),'该时间的备份已存在')
        os.replace(archive,dest)
        status=dict(stamp=manifest['stamp'],stores=restored,size=dest.stat().st_size,verified=True)
        latest=Path(tmp)/'latest.json'
        latest.write_text(json.dumps(status),encoding='utf8')
        latest.chmod(0o600);os.replace(latest,root/'latest.json')
        # Only rotate archives created by this writer. Keep at least 14 verified snapshots.
        candidates=sorted((x for x in root.glob('stores-*.zip') if not x.is_symlink() and
                           re.fullmatch(r'stores-\d{8}-\d{6}-\d{6}\.zip',x.name)),reverse=True)
        for old in candidates[14:]:
            if old.stat().st_mtime>now.timestamp()-14*86400:continue
            try:
                with zipfile.ZipFile(old) as z:
                    if json.loads(z.read('manifest.json')).get('format')!=FORMAT:continue
                old.unlink()
            except (OSError,KeyError,ValueError,zipfile.BadZipFile):continue
        return status


if __name__=='__main__':
    os.umask(0o077)
    print(json.dumps(create()))
