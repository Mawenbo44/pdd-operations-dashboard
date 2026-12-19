"""An ephemeral display for one merchant login, isolated from the dashboard display."""
import os
import secrets
import subprocess
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path
from http.client import HTTPConnection
from contextlib import closing
from urllib.parse import urlsplit
from gateway_identity import worker_headers
import account_manager as accounts

SOCKET_DIR=Path('/run/pdd-bind-web')

def allowed_origin(value):
    expected = os.environ.get('PDD_WEB_ORIGIN','https://pdd.aitianhui.cn')
    return bool(expected and value == expected and expected.startswith('https://'))


def login(row,env):
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        directory=Path(tmp)
        def child(argv,child_env):
            proc=subprocess.Popen(argv,env=child_env,stdin=subprocess.DEVNULL)
            def stop():
                if proc.poll() is None:
                    proc.terminate()
                    try: proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
            stack.callback(stop)
            return proc
        # The server assigns a unique browser port to each registration.
        # Reuse that number for the private X display (TCP is disabled).
        number=row['chrome']
        if type(number) is not int or not 1024<=number<=65535:
            raise ValueError('专用登录窗口配置无效')
        display=f':{number}'
        auth=directory/'Xauthority'
        auth.touch(mode=0o600)
        login_env=dict(env,DISPLAY=display,XAUTHORITY=str(auth),PDD_CHROME_PATH=str(directory/'browser'))
        subprocess.run(['xauth','-f',str(auth),'add',display,'.',secrets.token_hex(16)],check=True)
        wrapper=directory/'browser'
        wrapper.write_text('#!/bin/sh\nexec /usr/bin/google-chrome --start-maximized --window-size=1280,880 "$@"\n')
        wrapper.chmod(0o700)
        rfb=directory/'rfb'
        # Merchant workspaces only receive a QR display.
        mode=[] if row.get('workspace')=='primary' else [
            '-AcceptKeyEvents=0','-AcceptPointerEvents=0','-AcceptCutText=0','-SendCutText=0']
        login_env['PDD_WEB_SCAN_ONLY']='1' if mode else '0'
        x=child(['Xtigervnc',display,*mode,'-geometry','1280x880','-depth','24','-nolisten','tcp','-auth',str(auth),'-rfbport','-1','-rfbunixpath',str(rfb),'-rfbunixmode','0600','-SecurityTypes','None'],login_env)
        for _ in range(60):
            if x.poll() is not None: raise ValueError('登录窗口启动失败，请重试')
            if rfb.exists(): break
            time.sleep(.2)
        else: raise ValueError('登录窗口启动超时')
        sock=SOCKET_DIR/(row['id']+'.sock')
        sock.unlink(missing_ok=True)
        stack.callback(sock.unlink,missing_ok=True)
        child(['/usr/bin/python3',str(Path(__file__).with_name('bind_stream.py')),str(sock),str(rfb)],login_env)
        return accounts.cli(login_env,['add','新店铺','--port',str(row['chrome']),'--label',row['label']],720)

def first_sync(row,*,resume=False):
    base=accounts.open_account(row['id']).rstrip('/')
    headers={'Origin':base,'X-Dashboard':'sync',**worker_headers(row['id'])}
    with closing(HTTPConnection('127.0.0.1',urlsplit(base).port,timeout=15)) as client:
        client.request('POST','/sync/daily' if resume else '/sync/full',headers=headers)
        if client.getresponse().status!=202: raise ValueError('采集启动失败')
    message='已恢复登录，正在补采缺失数据。' if resume else '已启动首次全量采集，可在看板查看进度。'
    accounts.update(row['id'],'ready',message)

def worker(row):
    # The ready callback always has a mall. Decide from the pre-login record.
    resume=bool(row.get('mall'))
    accounts.bind(row,login=login,after_ready=lambda ready:first_sync(ready,resume=resume))
