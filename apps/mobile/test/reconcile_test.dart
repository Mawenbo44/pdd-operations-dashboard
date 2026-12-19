import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:dianzhang_mobile/desk_connection.dart';
import 'package:dianzhang_mobile/decision_api.dart';
import 'package:dianzhang_mobile/demo.dart';

import '../tool/reconcile.dart';

void main() {
  test('跨端同源总额也逐日检查六项，不能用相反误差抵消', () {
    final r = Result();
    final row = <String, dynamic>{
      'income': 1000,
      'refund': 150,
      'spend': 110,
      'fee': 5,
      'other': -18,
      'cost': 300,
      'beforeCost': 753,
      'profit': 453,
    };
    r.verifyProfit(row, 'a');
    r.verifyProfit({...row, 'profit': 454}, 'b');
    r.verifyProfit({...row, 'profit': 452}, 'c');
    r.verifyProfit({...row, 'other': null}, 'd');
    expect([r.checkedDays, r.incompleteDays, r.different], [1, 1, 2]);
  });

  test('跨端核对限制单次读取时间', () async {
    final scope = Scope([demoShops.first.id], '2026-12-12', '2026-12-12');
    final report = Report(scope, demoReport(scope));
    await expectLater(
      reconcile(
        report,
        (_) => Completer<Json>().future,
        timeout: const Duration(milliseconds: 10),
      ),
      throwsA(isA<TimeoutException>()),
    );
  });

  test('店铺依据内部登记范围比较，同名店铺由不同登记区分', () {
    final scopes = Scopes();
    final a = {demoShops.first.id};
    final b = {demoShops[1].id};
    scopes.observe('A', a, 'owner');
    expect(scopes.observe('A', a, 'viewer'), contains('不同角色的登记店铺一致'));
    expect(scopes.observe('B', b, 'owner'), contains('无交集'));
    expect(() => scopes.observe('B', a, 'owner'), throwsA(isA<DeskError>()));
    expect(() => scopes.observe('A', b, 'operator'), throwsA(isA<DeskError>()));
  });

  test('同日同版本才对账，遇采集中或更新跳过，区分未知、零与真实差异', () async {
    final scope = Scope([demoShops.first.id], '2026-12-12', '2026-12-12');
    final data = demoReport(scope);
    final shop = data['shops'][0];
    shop['totals']['current']['profit'] = 0;
    shop['totals']['prior']['income'] = null;
    final report = Report(scope, data);
    final web = {
      'sync': {'busy': false, 'finished': shop['stamp']},
      'label': shop['label'],
      'days': <Json>[
        {'day': '2026-12-11', ...shop['totals']['prior'], 'income': 500},
        {'day': '2026-12-12', ...shop['totals']['current'], 'gmv': -1},
      ],
    };
    final r = await reconcile(report, (_) async => web);
    expect(names['gmv'], '支付金额');
    expect([r.equal, r.unknown, r.different, r.changing], [4, 1, 1, 0]);
    for (final sync in [
      {'busy': true, 'finished': shop['stamp']},
      {'finished': 'another'},
      <String, dynamic>{},
    ]) {
      final paused = await reconcile(
        report,
        (_) async => {...web, 'sync': sync},
      );
      expect(paused.changing, 1);
      expect(paused.equal, 0);
    }
  });

  test('与 Web 相同，待核优先，同类成本和推广问题合并', () {
    final scope = Scope([demoShops.first.id], '2026-12-12', '2026-12-12');
    final data = demoReport(scope);
    data['comparison']['status'] = '关注';
    for (final c in data['shops'][0]['cards']) {
      c['status'] = [4, 9, 10, 12, 13].contains(c['id']) ? '待核' : '稳定';
    }
    expect(Report(scope, data).priorities.map((f) => f.id), [12, 10, 1]);
  });

  test('基础、扩展和缺卡响应均逐分核对两期金额，单列缺少的基础场景', () async {
    final scope = Scope([demoShops.first.id], '2026-12-12', '2026-12-12');
    final data = demoReport(scope);
    final shop = data['shops'][0];
    final web = {
      'stamp': shop['stamp'],
      'label': shop['label'],
      'days': <Json>[
        {'day': '2026-12-11', ...shop['totals']['prior']},
        {'day': '2026-12-12', ...shop['totals']['current']},
      ],
    };
    Future<Result> compare() =>
        reconcile(Report(scope, data), (_) async => web);
    expect((await compare()).equal, 6);
    shop['totals']['current']['profit'] += 1;
    for (final last in [17, 28, 29, 30]) {
      shop['insights'] = [
        for (var id = 18; id <= last; id++)
          {...shop['cards'][0] as Json, 'id': id},
      ];
      final result = await compare();
      expect(result.equal, 5);
      expect(result.different, 1);
      expect(result.changing, 0);
      expect(result.missingCards, 0);
      expect(result.details.single, contains('本期经营利润：金额不一致'));
    }
    shop['cards'].removeWhere((card) => card['id'] == 13);
    final incomplete = await compare();
    expect(incomplete.missingCards, 1);
    expect(incomplete.details.first, contains('缺少基础判断编号 13'));
    expect(incomplete.equal, 5);
    expect(incomplete.different, 1);
  });
}
