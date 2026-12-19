"""Exercise the Dart client against the Web handlers with temporary, synthetic data."""
import datetime as dt
import json
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / p) for p in ("work", "deploy/login", "tests")]

import account_manager
import auth
import cost_book
import decisions
import marketing_subsidies
import members
import native_web
import operator_analysis
import order_checks
import profit_calc
import refund_analysis
import shop_assistant
import test_decisions


class FixtureSite(auth.Handler, native_web.Gateway):
    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/team/api":
            return super().do_GET()
        if path in ("/shop/" + "d" * 32 + "/desk/" + name for name in ("marketing", "orderchecks")):
            return self.reply(404)  # The legacy merchant lacks the optional table.
        if not re.fullmatch(r"/shop/[a-f0-9]{32}/desk/(summary|refundstages|marketing|orderchecks)", path) and path not in (
            "/me", "/accounts/data", "/desk/v1/decisions", "/desk/v1/assistant"
        ):
            return self.reply(404)
        return self.dashboard()

    def do_POST(self):
        if self.path in ("/login", "/logout"):
            return super().do_POST()
        if self.path == "/desk/v1/assistant":
            return self.dashboard()
        return self.reply(404)

    def dashboard(self):
        actor = self.actor()
        if not actor:
            return self.reply(401, {})
        # Stand in for the authenticated reverse proxy on this isolated server.
        for name, value in (("Gateway", "public"), ("Proxy-Token", self.server.test_proxy),
                            ("Workspace", actor["workspace"]),
                            ("Role", actor["role"])):
            key = "X-Pdd-" + name
            del self.headers[key]
            self.headers[key] = value
        return native_web.Gateway.dispatch(self)


def sample_after_sales(day, section, *, verified):
    """Use the Web builders, including a second claim on the same order."""
    day = dict(day, refundCases=2, reportedRefundOrders=1, detailRefund=day["refund"],
               debited=day["refund"] if verified else None, refundCoupon=0 if verified else None)
    d, income = day["day"], day["income"]
    amounts = [100, day["refund"] - 100]
    tables = {
        "orders": {"rows": [[d, "s", None, None, None, 1, income - 100, 100, income, "已收货"]]},
        "returns": {"rows": [
            [d, ref, "s", "sku", 1, value, value, 0, None, "退款", "退款成功",
             None, None, None, "已核", None, d, 0] for ref, value in enumerate(amounts, 1)
        ]},
        "cash": {"rows": [
            [d, None, "s", "订单回款", income - (100 if verified else 101), "交易收入", "交易收入", "", "a"],
            [d, None, "s", "订单退款", -day["refund"], "退款", "退款", "", "b"],
            [d, None, "s", "优惠券补贴", 100, "优惠券结算", "优惠券补贴", "优惠券补贴", "c"],
            [d, None, "s", "平台补贴退回", -3, "其他", "其他支出", "平台补贴-补贴退回", "r"],
        ]},
    }
    tables.update(marketing_subsidies.build([day], tables))
    facts = {1: dict(stage="未发货", extent="部分"), 2: dict(stage="已收货", extent="部分")}
    tables.update(refund_analysis.build([day], tables, facts))
    if section == "orderchecks":
        today = str(dt.date.fromisoformat(d) + dt.timedelta(days=1))
        return order_checks.build([day], tables, today=today)
    return tables[section]


def check_profit(row, today):
    """Run the synthetic day through the same Python engine as the ledger."""
    day = row['day']
    def yuan(fen):
        return f'{fen//100}.{fen%100:02d}'
    trade = json.dumps(dict(stateDate=day, payOrdrAmt=yuan(row['gmv']),
                            payOrdrCnt=1, sucRfOrdrAmt1d=yuan(row['refund']), sucRfOrdrCnt1d=1))
    rate = cost_book.Rates([dict(sku='sku', since=day, cents=row['cost'])])
    result = profit_calc.calculate_day(
        day, [dict(sn='sale', sku='sku', qty=1, income=row['income'])],
        [dict(sn='sale', status='退款成功', cents=row['refund'])], [], None, trade,
        {('daily', day):dict(status='complete', row_count=1, settled=True)},
        {k:[(day, day)] for k in ('orders','refunds')}, rate, today,
        dict(spend_source='官方分天报表', spend=row['spend'], bill_ready=True,
             other=row['other'], fee=row['fee'], refundGap=False))
    if result['gaps'] or any(result[k]!=row[k] for k in ('profit','income','refund','spend','cost','fee','other')):
        raise AssertionError('合成报表与 Python 逐日利润计算不符')


def sample_report(folder, mall, label, section, window=None, *, question=""):
    if mall == 1 and "缺报演练" in question:
        raise OSError("Synthetic report unavailable")
    fixture = test_decisions.sample()
    offset = dt.datetime.now(decisions.TZ).date() - dt.date.fromisoformat(fixture[0]["today"])

    def shift(match):
        return str(dt.date.fromisoformat(match.group()) + offset)

    adjusted = re.sub(r"\d{4}-\d{2}-\d{2}", shift, json.dumps(fixture))
    info, tables, items, stock = json.loads(adjusted)
    info.update(label=label, sync={"finished": info["today"] + "T03:00:00+08:00", "busy": False})
    for day in info["days"]:
        day["detailOrders"] = 1
        day["available"]["dealEvidence"] = True
    items[-1][3:6] = ["other-sku", "示例商品", "小装"]
    if mall == 4:
        # The two merchants share a display name, but have different receipts.
        for day in info["days"]:
            for field in ("income", "gmv", "profit"):
                day[field] += 100
            day["adRevenue"] += 100
    if section == "summary":
        for row in info['days']:
            check_profit(row, info['today'])
        return info
    if section in ("refundstages", "marketing", "orderchecks"):
        return sample_after_sales(info["days"][-1], section, verified=mall != 2)
    if section != "decisions":
        raise AssertionError("Unexpected report")
    report = decisions.analyze(info, tables, items, stock, window=window)
    if mall == 4:
        return report  # Keep a v1 merchant without optional insights.
    return operator_analysis.extend(report, folder, mall, info, items, stock, question)


def populate(base, team):
    passwords = [secrets.token_urlsafe() for _ in range(4)]
    owner = team.enroll(team.invite(members.PRIMARY, "owner"), "fixture-owner",
                        passwords[0], "reserved", expected_role="owner")
    team.enroll(team.invite(owner, "operator"), "fixture-operator", passwords[1],
                "reserved", expected_role="operator")
    team.enroll(team.invite(owner, "viewer"), "fixture-reader", passwords[2],
                "reserved", expected_role="viewer")
    other = team.enroll(team.invite(members.PRIMARY, "owner"), "fixture-other",
                        passwords[3], "reserved", expected_role="owner")
    with closing(sqlite3.connect(base / "registry.db")) as db, db:
        db.execute(account_manager.SCHEMA)
        for i, letter in enumerate("abcd"):
            workspace = owner["workspace"] if i < 3 else other["workspace"]
            db.execute("insert into accounts (id,label,mall,status,workspace) values (?,?,?,'ready',?)",
                       (letter * 32, f"fixture-{'a' if i == 3 else letter}", str(i + 1), workspace))
    return "\n".join(passwords)


def main():
    dart = shutil.which("dart")
    if not dart:
        raise SystemExit("请先把 Dart 加入 PATH")
    with tempfile.TemporaryDirectory() as folder, \
            ThreadingHTTPServer(("127.0.0.1", 0), FixtureSite) as server:
        base = Path(folder)
        origin = f"http://127.0.0.1:{server.server_port}"
        server.members = members.Members(base / "members.db")
        server.test_proxy = secrets.token_hex(32)
        password = populate(base, server.members)
        with patch.object(account_manager, "BASE", base), \
                patch.object(auth, "ORIGIN", origin), \
                patch.object(auth, "admin_record", return_value=("reserved", None)), \
                patch.object(native_web, "ORIGIN", origin), \
                patch.object(native_web.gateway_identity, "credential", return_value=server.test_proxy), \
                patch.object(native_web.merchant_console, "fetch", sample_report), \
                patch.object(shop_assistant, "capabilities",
                             return_value=dict(version=1, standard=False, deep=False)), \
                patch.object(shop_assistant, "call_provider", side_effect=AssertionError) as model:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                script = Path(__file__).with_name("check_web.dart")
                subprocess.run([dart, str(script), str(server.server_port)],
                               input=password + "\n", text=True, timeout=75, check=True)
                model.assert_not_called()
                if auth.sessions:
                    raise RuntimeError("退出后测试会话仍存在")
            finally:
                server.shutdown()
                worker.join()


if __name__ == "__main__":
    main()
