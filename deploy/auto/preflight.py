"""Read-only deployment checks and a verified, private pre-deployment snapshot."""

import argparse
import datetime as dt
import fcntl
import hashlib
import http.client
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
import zipfile
from contextlib import closing, contextmanager
from pathlib import Path

FORMAT = 'pdd-predeploy-v1'
RETAIN = 5
ARCHIVE = re.compile(r'predeploy-\d{8}T\d{12}Z\.zip')
# A full job has six stages, each bounded by 15 minutes. A held lock always wins.
STALE_SECONDS = 2 * 60 * 60


class Blocked(Exception):
    """Safe for deployment logs. Do not include shop identifiers or business data."""


def check_main():
    # Unlike per-shop servers, the original launcher only keeps busy in memory.
    # Never use the public gateway, which can start an idle store process.
    for route in ('/account-id', '/status'):
        with closing(http.client.HTTPConnection('127.0.0.1', 18764, timeout=3)) as client:
            try:
                client.connect()
            except ConnectionRefusedError:
                if route == '/account-id':
                    return  # Expected during the second, post-stop check.
                raise Blocked('主看板服务状态已变化，请重试') from None
            client.request('GET', route)
            response = client.getresponse()
            body = response.read(65537)
            if response.status != 200 or len(body) > 65536:
                raise Blocked('主看板响应异常')
            if route == '/account-id':
                if body.strip() != b'main':
                    raise Blocked('主看板身份不匹配')
            elif json.loads(body).get('busy') is not False:
                raise Blocked('主看板正在同步或状态未知')


def regular(path, *, directory=False):
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(mode):
        raise Blocked('数据路径存在符号链接')
    if not (stat.S_ISDIR(mode) if directory else stat.S_ISREG(mode)):
        raise Blocked('数据路径类型不符')
    return True


def check_idle(folder):
    if not regular(folder, directory=True):
        return
    lock = folder / 'operation.lock'
    if regular(lock):
        # Never create a lock or initialize a shop during a check.
        with lock.open('rb') as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Blocked('有店铺正在采集、绑定或写入') from None
    status = folder / 'sync-status.json'
    if regular(status):
        state = json.loads(status.read_text(encoding='utf-8'))
        if not isinstance(state, dict) or type(state.get('busy')) is not bool:
            raise Blocked('同步状态格式无效')
        if state['busy'] and time.time() - status.stat().st_mtime < STALE_SECONDS:
            raise Blocked('有同步任务尚未结束')


@contextmanager
def read_registry(path):
    # Even mode=ro can create -wal/-shm files beside a WAL-mode database.
    # Read that case from a private copy, including uncheckpointed commits.
    wal = path.with_name(path.name + '-wal')
    regular(path.with_name(path.name + '-shm'))
    with path.open('rb') as f:
        is_wal = f.read(20)[18:20] == b'\x02\x02'
    if not regular(wal) and not is_wal:
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=3)) as db:
            yield db
        return

    def version(file):
        if regular(file):
            info = file.stat()
            return info.st_ino, info.st_size, info.st_mtime_ns

    with tempfile.TemporaryDirectory() as tmp:
        before = {file: version(file) for file in (path, wal)}
        for file, stamp in before.items():
            if stamp is not None:
                shutil.copyfile(file, Path(tmp) / file.name)
        if any(version(file) != stamp for file, stamp in before.items()):
            raise Blocked('店铺登记库正在变化，请重试')
        with closing(sqlite3.connect(Path(tmp) / path.name)) as db:
            yield db


def check(app, backup):
    check_main()
    work = app / 'work'
    accounts = work / 'accounts'
    registry = accounts / 'registry.db'
    if not (regular(work, directory=True) and regular(accounts, directory=True) and regular(registry)):
        raise Blocked('缺少线上店铺登记库，请先核实部署目录')
    check_idle(work / 'live-data')
    check_idle(app / 'outputs')
    # Reading via account_manager.db() would migrate older registries.
    with read_registry(registry) as db:
        db.execute('begin')
        columns = {row[1] for row in db.execute('pragma table_info(accounts)')}
        if not {'id', 'mall', 'status'} <= columns:
            raise Blocked('店铺登记库不具备必要的身份及状态字段')
        keys = [key for (key,) in db.execute('select id from accounts')]
        if any(not isinstance(k, str) or not backup.STORE_ID.fullmatch(k) for k in keys) or len(
            set(keys)
        ) != len(keys):
            raise Blocked('店铺登记编号异常')
        if db.execute("select 1 from accounts where status='binding'").fetchone():
            raise Blocked('有店铺处于绑定状态')
        bound = backup.bound_shops(db)
    for key in keys:
        folder = accounts / key
        check_idle(folder)
        if key in bound and not all(regular(folder / name) for name in ('pdd.db', 'collection.db')):
            raise Blocked('已绑定店铺缺少必要账本')
    check_space(app, backup, bound)
    return bound


def check_space(app, backup, bound):
    # Peak usage includes the SQLite copies, archive and verification extraction.
    # Count only known files, never walk browser profiles or unrelated shop data.
    root = app.parent / 'predeploy-backups'
    if not regular(root, directory=True):
        root = app.parent
    accounts = app / 'work/accounts'
    paths = [accounts/'registry.db', accounts/'sugar-casde.json',
             app/'outputs/live-cockpit.html', app/'outputs/sync-status.json']
    paths.extend(app/'work/live-data'/name for name in backup.FILES)
    for key in bound:
        paths.extend(accounts/key/name for name in (*backup.FILES, 'dashboard.html'))
    paths.extend(p.with_name(p.name + '-wal') for p in tuple(paths) if p.suffix == '.db')
    size = sum(p.stat().st_size for p in paths if regular(p))
    if shutil.disk_usage(root).free <= 256 * 1024**2 + 3 * size:
        raise Blocked('部署备份可用空间不足，请核实快照和磁盘容量')


def checksum(stream):
    return hashlib.file_digest(stream, 'sha256').hexdigest()


def rotate(root):
    # Leave regular shop snapshots, foreign files and unrecognized archives alone.
    names = sorted(
        (p for p in root.iterdir() if ARCHIVE.fullmatch(p.name) and not p.is_symlink() and p.is_file()),
        reverse=True,
    )
    kept = 0
    for old in names:
        try:
            with zipfile.ZipFile(old) as z:
                if json.loads(z.read('manifest.json')).get('format') != FORMAT:
                    continue
            kept += 1
            if kept > RETAIN:
                old.unlink()
        except (OSError, ValueError, AttributeError, KeyError, zipfile.BadZipFile):
            continue


def snapshot(app, backup, bound):
    root = app.parent / 'predeploy-backups'
    if not regular(root, directory=True):
        root.mkdir(mode=0o700)
    if root.stat().st_uid != os.geteuid() or root.stat().st_mode & 0o077:
        raise Blocked('部署备份目录需由运行账户独占')
    stamp = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    with tempfile.TemporaryDirectory(dir=root, prefix='.building-') as tmp:
        stage = Path(tmp)
        accounts = app / 'work/accounts'
        stores = stage / 'shops'
        status = backup.create(stores, base=accounts)
        if not status['verified'] or status['stores'] != len(bound):
            raise Blocked('店铺备份校验未通过')
        (archive,) = stores.glob('stores-*.zip')
        with zipfile.ZipFile(archive) as z:
            if json.loads(z.read('manifest.json'))['shops'] != bound:
                raise Blocked('店铺清单在备份过程中发生变化')

        # Whitelist data files. Never walk browser profiles, cookies or shop settings.
        sources = [app / 'work/live-data' / name for name in backup.FILES]
        sources.extend(
            [
                app / 'outputs/live-cockpit.html',
                app / 'outputs/sync-status.json',
                accounts / 'sugar-casde.json',
            ]
        )
        sources.extend(accounts / key / 'dashboard.html' for key in bound)
        package = stage / 'bundle.zip'
        hashes = {}
        with zipfile.ZipFile(package, 'x', compression=zipfile.ZIP_DEFLATED) as z:
            name = 'shops/' + archive.name
            z.write(archive, name, compress_type=zipfile.ZIP_STORED)
            hashes[name] = backup.digest(archive)
            for src in sources:
                if not regular(src):
                    continue
                name = 'local/' + src.relative_to(app).as_posix()
                if src.suffix == '.db':
                    # A raw copy could omit the WAL or include an uncommitted page.
                    dest = stage / src.name
                    backup.db_copy(src, dest)
                    src = dest
                hashes[name] = backup.digest(src)
                z.write(src, name)
            manifest = dict(format=FORMAT, stamp=stamp, stores=len(bound), files=hashes)
            z.writestr('manifest.json', json.dumps(manifest, sort_keys=True))
        with zipfile.ZipFile(package) as z:
            if json.loads(z.read('manifest.json')) != manifest:
                raise Blocked('归档清单校验失败')
            for name, digest in hashes.items():
                with z.open(name) as stream:
                    if checksum(stream) != digest:
                        raise Blocked('部署备份内容校验失败')
        out = root / f'predeploy-{stamp}.zip'
        package.chmod(0o600)
        with package.open('rb') as handle:
            os.fsync(handle.fileno())
        package.rename(out)
        fd = os.open(root, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    rotate(root)
    return out.name


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('app', type=Path)
    parser.add_argument('action', choices=('check', 'backup'))
    parser.add_argument('candidate', nargs='?', type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args()
    os.umask(0o077)
    try:
        work = args.candidate.resolve(strict=True) / 'work'
        if not regular(work, directory=True) or not regular(work / 'shop_backup.py'):
            raise Blocked('缺少候选版本的备份模块')
        sys.path.insert(0, str(work))
        import shop_backup

        if Path(shop_backup.__file__).resolve() != work / 'shop_backup.py':
            raise Blocked('加载的备份模块版本不符')
        app = args.app.resolve(strict=True)
        bound = check(app, shop_backup)
        if args.action == 'backup':
            print('已校验部署备份', snapshot(app, shop_backup, bound))
        else:
            print('部署前检查通过')
    except Blocked as error:
        print(str(error), file=sys.stderr)
        return 1
    except Exception as error:
        print('部署检查或备份失败，请核对账本、权限和服务状态', type(error).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
