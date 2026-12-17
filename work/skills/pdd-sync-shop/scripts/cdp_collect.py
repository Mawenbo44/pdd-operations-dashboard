#!/usr/bin/env python3
"""
拼多多商品采集器（脚本化 CDP）。连已登录 Chrome，复用页面请求客户端 window.__mms.fetch
（自动带 anti-content 风控签名）拉数据。所有端点经 resilience 健壮层：失败分型 + 退避 +
熔断，接口改版/频率限制时少打慢打早停，绝不重试成风暴。

用法: python3 cdp_collect.py [--port 9222] [--out catalog.json]
输出: {collected, mall_id, collected_at, goods:[...], day_list:[...], commit_list:[...]}
退出码: 0 成功 / 2 没找到已登录 PDD 页 / 3 采集受阻（熔断/改版/频率/登录），stdout 带 action
"""
import sys, os, json, time, datetime
import urllib.request

# 零第三方依赖设计：HTTP 走标准库 urllib；websocket 优先用 websocket-client（装了就用），
# 没装自动落到随技能分发的纯标准库实现 _miniws——"什么都没有"的业务电脑也能跑。
try:
    from websocket import create_connection
except ImportError:
    from _miniws import create_connection  # 纯标准库兜底，接口兼容
try:
    import sqlite3  # noqa: F401
except ImportError:
    sqlite3 = None


def _http_json(url, timeout=5):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode())


def _dep_guard():
    """启动即检。零第三方依赖后唯一可能缺的是 sqlite3（Python 内置，但 pyenv 自编译
    版可能没带）——缺了按操作系统给对修复命令，而不是 ModuleNotFoundError 乱码裸崩。"""
    if sqlite3 is None:
        fix = ("请改用 python.org 官方安装包的 Python（自带 sqlite3）运行，如：py scripts\\run.py"
               if os.name == "nt" else
               "请改用系统自带 Python 运行：/usr/bin/python3 scripts/run.py ...")
        print(json.dumps({
            "ok": False, "reason": "missing_dependency", "missing": ["sqlite3(python内置)"],
            "action": {"type": "notify_user",
                       "message": "当前 Python 缺少内置模块 sqlite3（精简编译版）。" + fix +
                                  "。装好后重试本技能。"}}, ensure_ascii=False))
        sys.exit(2)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import resilience as R  # noqa: E402
import chrome_manager as CM  # noqa: E402

INTER_CALL_SLEEP = 0.6   # 端点间礼貌间隔（秒）——低频、不猛打


def resolve_mall_id(cdp, goods, expected=None):
    # Empty catalogs still have a shop identity in the logged-in page context.
    page_id = cdp.eval("""(() => {
      try {
        const u = JSON.parse(localStorage.getItem('new_userinfo') || 'null');
        const id = u?.mall_id ?? u?.mallId ?? window.__mms_info?.mall_id;
        if (id != null) return String(id);
      } catch (_) {}
      const m = document.cookie.match(/(?:^|;\\s*)mall_id=(\\d+)/);
      return m ? m[1] : new URL(location.href).searchParams.get('mall_id');
    })()""")
    identifiers = [page_id, *(g.get(k) for g in goods for k in ('mall_id','mallId'))]
    observed = {str(x) for x in identifiers if x is not None and x != ''}
    if len(observed) != 1 or not all(x.isdecimal() and int(x)>0 for x in observed):
        raise ValueError('missing_or_conflicting_mall_id')
    actual = observed.pop()
    if expected is not None and str(expected) != actual:
        raise ValueError('mall_id_mismatch')
    return int(actual)


def verified_mall_name(cdp, mall_id, goods=()):
    """Read only the platform's shop display name for the verified store."""
    try:
        pairs = cdp.eval("""(() => {
          if (location.hostname !== 'mms.pinduoduo.com') return [];
          const out = [];
          function add(shop, parentId, nested) {
            if (!shop) return;
            const id = shop.mall_id ?? shop.mallId ?? (nested ? shop.id : null) ?? parentId;
            const name = shop.mall_name ?? shop.mallName ?? (nested ? shop.name : null);
            if (id != null && typeof name === 'string') out.push([String(id), name]);
            if (!nested) {
              for (const info of [shop.mallInfo, shop.mall_info, shop.mall]) add(info, id, true);
            }
          }
          add(window.__mms_info);
          try { add(JSON.parse(localStorage.getItem('new_userinfo') || 'null')); } catch (_) {}
          return out;
        })()""")
    except Exception:
        pairs = []
    def names(records):
        return {name.strip() for mid, name in records if str(mid) == str(mall_id)
                and isinstance(name, str) and 0 < len(name.strip()) <= 128
                and name.strip().isprintable() and name.strip() not in ('-', '暂无', '未设置')}
    candidates = names(x for x in (pairs if isinstance(pairs, list) else [])
                       if isinstance(x, list) and len(x) == 2)
    if not candidates:
        candidates = names((g.get('mall_id') or g.get('mallId'), g.get('mall_name') or g.get('mallName'))
                           for g in goods if isinstance(g, dict))
    return next(iter(candidates)) if len(candidates) == 1 else None


def find_pdd_page(port):
    for t in _http_json(f"http://localhost:{port}/json", timeout=5):
        if t.get("type") == "page" and "mms.pinduoduo.com" in t.get("url", ""):
            return t
    return None


class CDP:
    def __init__(self, ws_url):
        self.ws = create_connection(ws_url, max_size=None, timeout=60, suppress_origin=True)
        self.i = 0
    def raw(self, method, params=None):
        """任意 CDP 命令（如 Network.getCookies，可读 httpOnly）。"""
        self.i += 1
        self.ws.send(json.dumps({"id": self.i, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == self.i:
                if "error" in msg:
                    raise RuntimeError(msg["error"])
                return msg.get("result", {})
    def eval(self, expr):
        self.i += 1
        self.ws.send(json.dumps({"id": self.i, "method": "Runtime.evaluate", "params": {
            "expression": expr, "awaitPromise": True, "returnByValue": True, "userGesture": True}}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == self.i:
                if "error" in msg:
                    raise RuntimeError(msg["error"])
                r = msg["result"]
                if r.get("exceptionDetails"):
                    raise RuntimeError(json.dumps(r["exceptionDetails"])[:300])
                return r["result"].get("value")
    def close(self):
        try: self.ws.close()
        except Exception: pass


def _mms_call(cdp, path, body):
    """在页面内用 __mms.fetch.post 调一个端点，返回原始 mms 响应（dict）。"""
    js = """(async () => {
      if (!(window.__mms && window.__mms.fetch && window.__mms.fetch.post))
        return {__no_client: true};
      try { return await window.__mms.fetch.post(%s, %s); }
      catch(e) {
        // __mms 在业务失败时 reject 的是响应体本身；原样回传给 Python 分型
        if (e && (e.error_code || e.errorCode || e.error_msg)) return e;
        return {__exc: String(e).slice(0,160)};
      }
    })()""" % (json.dumps(path), json.dumps(body))
    resp = cdp.eval(js)
    if isinstance(resp, dict) and resp.get("__no_client"):
        raise RuntimeError("no_mms_client")
    if isinstance(resp, dict) and resp.get("__exc"):
        raise RuntimeError(resp["__exc"])
    return resp


def collect_goods(cdp, shop=None, *, expected=None):
    """分页拉全量在售商品，逐页过熔断器（店维度独立）+ 页间礼貌间隔。"""
    from store import explicit_mall_ids
    all_goods, page, total = [], 1, None
    observed = set()
    seen = set()
    incomplete = {"reason":"incomplete_catalog","action":{"type":"notify_user",
                  "message":"商品页数、总数或商品编号不一致，保留上次完整快照"}}
    while page <= 60:
        body = {"page": page, "size": 50, "is_onsale": 1, "sold_out": 0,
                "pre_sale_type": 4, "shipment_time_type": 3, "out_goods_sn_gray_flag": True}
        ok, resp, err = R.run("goodsList", lambda body=body: _mms_call(cdp, "/vodka/v2/mms/query/display/mall/goodsList", body),
                              validate=R.v_nonempty_list("goods_list"), shop=shop)
        if not ok:
            return None, err
        r = resp.get("result") if isinstance(resp.get("result"), dict) else resp
        lst = r.get("goods_list")
        if not isinstance(lst,list) or len(lst)>50:
            return None, incomplete
        try:
            observed.update(explicit_mall_ids([resp,r,*lst]))
            if observed:
                if len(observed)!=1 or (expected is not None and str(expected) not in observed):
                    raise ValueError("mall_id_mismatch")
                resolve_mall_id(cdp,lst,next(iter(observed)))
        except ValueError:
            return None, {"reason":"mall_id_mismatch","action":{"type":"notify_user",
                          "message":"商品响应店铺不符，已停止入库"}}
        count = r.get("total")
        if isinstance(count,str) and count.isdecimal() and len(count)<=10:
            count=int(count)
        if type(count) is not int or count < 0 or (total is not None and total != count):
            return None, incomplete
        total = count
        for g in lst:
            gid = str(g.get("id", "")) if isinstance(g, dict) else ""
            if not gid.isdecimal() or int(gid) <= 0 or int(gid) in seen:
                return None, incomplete
            seen.add(int(gid))
        all_goods.extend(lst)
        if len(all_goods) == total:
            return all_goods, None
        if len(lst) < 50 or len(all_goods) > total:
            return None, incomplete
        page += 1
        time.sleep(INTER_CALL_SLEEP)
    return None, incomplete


def checked_items(cdp, mall_id, goods, response, key):
    from store import explicit_mall_ids
    data = response.get("result") if isinstance(response.get("result"), dict) else response
    rows = data.get(key) if isinstance(data.get(key), list) else []
    if explicit_mall_ids([response,data,*rows]) - {str(mall_id)}:
        raise ValueError("mall_id_mismatch")
    resolve_mall_id(cdp,goods,mall_id)
    return rows


def pass_id_hours_left(cdp):
    """PASS_ID 剩余寿命（小时）。PDD 登录短票实测 3 天固定到期——提前预警重登。
    PASS_ID 是 httpOnly，页面 JS 读不到，走 CDP Network.getCookies。"""
    try:
        r = cdp.raw("Network.getCookies", {"urls": ["https://mms.pinduoduo.com"]})
        for c in r.get("cookies", []):
            if c.get("name") == "PASS_ID" and c.get("expires", -1) > 0:
                return round((c["expires"] - time.time()) / 3600, 1)
    except Exception:
        pass
    return None


def main():
    _dep_guard()
    port, out, shop_name = 9222, "catalog.json", None
    shutdown_after = "--shutdown" in sys.argv
    a = sys.argv
    if "--port" in a: port = int(a[a.index("--port") + 1])
    if "--out" in a: out = a[a.index("--out") + 1]
    if "--shop" in a: shop_name = a[a.index("--shop") + 1]

    launched = False
    shop = None
    if shop_name:
        shop = CM.find_shop(shop_name)
        if not shop:
            print(json.dumps({"ok": False, "reason": "unknown_shop", "shop": shop_name,
                              "action": {"type": "notify_user",
                                         "message": f"店铺 {shop_name} 未登记。让用户运行登记流程：python3 chrome_manager.py add {shop_name}"}},
                             ensure_ascii=False)); sys.exit(2)
        port = shop["cdp_port"]
        if not CM._has_mms_logged_in(port):
            # 按需拉起该店专属 Chrome（登录态在独立 profile 磁盘里，拉起即恢复）
            try:
                CM.ensure_chrome(shop)
                launched = True
                time.sleep(2)
            except RuntimeError as e:
                print(json.dumps({"ok": False, "reason": str(e), "shop": shop["name"],
                                  "action": {"type": "notify_user",
                                             "message": f"店铺 {shop['name']} 的浏览器启动失败或登录过期，请先登录一次该店铺。"}},
                                 ensure_ascii=False)); sys.exit(2)

    pg = find_pdd_page(port)
    if not pg:
        print(json.dumps({"ok": False, "reason": "no_pdd_page",
                          "action": {"type": "notify_user",
                                     "message": "在已登录的 Chrome 打开 mms.pinduoduo.com 商家后台再重试"}},
                         ensure_ascii=False)); sys.exit(2)

    cdp = CDP(pg["webSocketDebuggerUrl"])
    try:
        cdp.eval("1")  # Runtime 预热
        pid_hours = pass_id_hours_left(cdp)  # 登录保鲜：短票剩多久
        # 1) 商品（主数据，必需）
        goods, err = collect_goods(cdp, shop=shop_name, expected=(shop or {}).get('mall_id'))
        if err:
            print(json.dumps({"ok": False, "stage": "goods", **err}, ensure_ascii=False))
            sys.exit(3)

        try:
            mall_id = resolve_mall_id(cdp, goods, (shop or {}).get('mall_id'))
        except ValueError as exc:
            print(json.dumps({'ok': False, 'shop': shop_name, 'stage': 'identity',
                              'reason': str(exc), 'action': {'type': 'notify_user',
                              'message': '无法确认当前店铺身份，已停止入库；请确认浏览器已进入正确店铺后台。'}}, ensure_ascii=False))
            sys.exit(3)

        mall_name = verified_mall_name(cdp, mall_id, goods)

        # 2) 平台日交易历史（增强，失败不阻塞主采集）
        day_list = []
        time.sleep(INTER_CALL_SLEEP)
        ok, resp, derr = R.run("mallTradeList",
                               lambda: _mms_call(cdp, "/sydney/api/mallTrade/queryMallTradeList",
                                                 {"queryType": 2, "queryDate": datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).date().isoformat()}),
                               validate=R.v_has_keys("dayList"), shop=shop_name)
        if ok:
            day_list = checked_items(cdp,mall_id,goods,resp,"dayList")

        # 3) 商品改动事件（增强，1 次调用，失败不阻塞）
        commit_list = []
        time.sleep(INTER_CALL_SLEEP)
        ok, resp, cerr = R.run("commitList",
                               lambda: _mms_call(cdp, "/glide/v2/mms/query/commit/list",
                                                 {"check_status": 2, "start": 0, "length": 50}),
                               validate=R.v_has_keys("list"), shop=shop_name)
        if ok:
            commit_list = checked_items(cdp,mall_id,goods,resp,"list")
    except ValueError as exc:
        if str(exc) not in ("mall_id_mismatch","missing_or_conflicting_mall_id"):
            raise
        print(json.dumps({"ok":False,"shop":shop_name,"stage":"identity","reason":str(exc),
                          "action":{"type":"notify_user","message":"采集响应店铺不符，已停止入库"}}, ensure_ascii=False))
        sys.exit(3)
    finally:
        cdp.close()
        if launched and shutdown_after:
            CM.shutdown_chrome(port)  # 优雅关闭（cookie 落盘）；复用的存量实例不动

    res = {"ok": True, "collected": len(goods),
           "mall_id": mall_id,
           "collected_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
           "goods": goods, "day_list": day_list, "commit_list": commit_list}
    json.dump(res, open(out, "w"), ensure_ascii=False)
    out_line = {"ok": True, "collected": res["collected"], "mall_id": res["mall_id"], "mall_name": mall_name,
                "collected_at": res["collected_at"], "out": out,
                "daily_days": len(day_list), "commit_events": len(commit_list),
                "pass_id_hours": pid_hours,
                "health": R.health_summary()}
    if pid_hours is not None and pid_hours < 24:
        shop_disp = f"店铺 {shop_name or '当前'} 的"
        out_line["action"] = {
            "type": "notify_user",
            "message": (f"{shop_disp}登录凭证还剩约 {pid_hours:.0f} 小时过期（拼多多登录票固定 3 天）。"
                        "如不确认自动续期，请在到期前重新登录一次该店铺，避免采集中断。")}
    print(json.dumps(out_line, ensure_ascii=False))


if __name__ == "__main__":
    main()
