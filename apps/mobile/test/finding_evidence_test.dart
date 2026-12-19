import 'dart:async';

import 'package:material_ui/material_ui.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:dianzhang_mobile/decision_api.dart';
import 'package:dianzhang_mobile/decision_journal.dart';
import 'package:dianzhang_mobile/demo.dart';
import 'package:dianzhang_mobile/desk_connection.dart';
import 'package:dianzhang_mobile/finding_evidence.dart';

final _shop = demoShops.first;
final _scope = Scope([_shop.id], '2026-12-11', '2026-12-12');

Json _summary() => {
  'label': _shop.label,
  'days': [
    {'day': _scope.first, 'reportedRefund': 0},
    {'day': _scope.last, 'reportedRefund': 230},
  ],
};

Json _stages() => {
  'fields': '退款成功日 退款分类 退款笔数 退款订单数 售后金额¥ 已核本金¥ 退券扣账¥ 核验'.split(' '),
  'rows': [
    ['2026-12-10', '合计', 1, 1, 99900, null, null, '选期外'],
    [_scope.last, '已发货部分退款', 1, 1, 101, 100, 1, '已核'],
    [_scope.last, '已收货全额退款', 1, 1, 129, 129, 0, '已核'],
    [_scope.last, '合计', 2, 1, 230, 229, 1, '已核'],
    [_scope.last, '待核', null, null, null, null, null, '售后待核'],
    for (final name in ['未发货退款', '已发货全额退款', '已收货部分退款'])
      [_scope.last, name, 0, 0, 0, 0, 0, '已核'],
  ],
};

Json _marketing() => {
  // Column order can change without changing the meaning of an amount.
  'fields': '日期 订单平台优惠¥ 优惠券入账¥ 退款退券¥ 券净额¥ 平台补贴净额¥ 平台补贴汇入¥ 平台补贴退回¥ 订单核验 资金核验'
      .split(' '),
  'rows': [
    [_scope.first, 0, null, null, null, null, null, null, '成交已核', '资金待补采'],
    [_scope.last, 111, 112, 118, -6, 401, 410, 9, '成交已核', '已核账单'],
    ['2026-12-13', 99900, 0, 0, 0, 0, 0, 0, '选期外', '选期外'],
  ],
};

Json _orders() => {
  'fields':
      ('核对日 订单号 核验状态 差异原因 成交日 买家实付¥ 订单回款¥ 回款差额¥ 平台优惠¥ 券入账¥ '
              '券差额¥ 订单实收¥ 成功退款笔数 对照本金¥ 退款扣账¥ 本金差额¥ 应退券¥ 退券扣账¥ 退券差额¥ '
              '补贴汇入¥ 补贴退回¥ 平台补贴净额¥ 售后编号 对账编号 核对建议')
          .split(' '),
  'rows': [
    for (var i = 0; i <= 7; i++)
      [
        i == 7 ? '2026-12-13' : _scope.last,
        'fixture-${8100 + i}',
        ['已核对', '待回款', '待核', '有差异'][i % 4],
        '核对流水',
        '2026-11-01',
        100,
        100,
        0,
        20,
        19,
        -1,
        120,
        1,
        16,
        17,
        1,
        null,
        null,
        null,
        10,
        0,
        10,
        'claim-$i',
        'bill-$i',
        '查看退券扣账',
      ],
  ],
};

Finding _card(int id, [Json extra = const {}]) {
  final report = demoReport(_scope);
  final shop = report['shops'][0];
  if (id > 17) {
    shop['insights'] = [
      {...shop['cards'][0] as Json, 'id': id, ...extra},
    ];
  }
  return Report(_scope, report).all.firstWhere((c) => c.id == id);
}

Future<void> _open(
  WidgetTester t,
  Finding card,
  String title, {
  DecisionApi? api,
  ValueChanged<String>? onExpired,
}) async {
  t.view.devicePixelRatio = 1;
  t.view.physicalSize = const Size(320, 680);
  addTearDown(t.view.resetPhysicalSize);
  addTearDown(t.view.resetDevicePixelRatio);
  await t.pumpWidget(
    MaterialApp(
      home: Scaffold(
        body: SingleChildScrollView(
          child: FindingEvidence(card: card, api: api, onExpired: onExpired),
        ),
      ),
    ),
  );
  await t.tap(find.text(title));
  await t.pumpAndSettle();
}

Future<void> _tap(WidgetTester t, Finder target) async {
  await t.ensureVisible(target);
  await t.pumpAndSettle();
  await t.tap(target);
  await t.pumpAndSettle();
}

void main() {
  testWidgets('同行同层按日查看，比例与访客零值分开', (t) async {
    final card = _card(26, {
      'peer': {
        'day': _scope.last,
        'checked': '2026-12-12T21:30:00Z',
        'comparableDays': 1,
        'selectedDays': 2,
        'rows': [
          {
            'day': _scope.last,
            'metric': 'cfmUvRto',
            'own': 0.125,
            'mean': 0.09,
            'excellent': 0.28,
          },
          {
            'day': _scope.last,
            'metric': 'uv',
            'own': 654,
            'mean': 300,
            'excellent': 950,
          },
          {
            'day': _scope.last,
            'metric': 'pv',
            'own': 1980,
            'mean': 1200,
            'excellent': 3100,
          },
          {
            'day': _scope.first,
            'metric': 'cfmUvRto',
            'own': null,
            'reason': 'zero_uv',
          },
          {'day': '2026-12-10', 'metric': 'uv', 'own': 909},
        ],
      },
    });
    expect(card.matches('同层'), isTrue);
    await _open(t, card, '同行同层逐日对比');
    for (final value in ['12.50%', '9.00%', '28.00%', '654', '1980']) {
      expect(find.text(value), findsOneWidget);
    }
    expect(find.textContaining('2026-12-13 05:30'), findsOneWidget);
    await t.tap(find.text(_scope.last));
    await t.pumpAndSettle();
    expect(find.text('2026-12-10'), findsNothing);
    await t.tap(find.text(_scope.first).last);
    await t.pumpAndSettle();
    expect(find.text('不适用'), findsOneWidget);
    expect(find.text('0.00%'), findsNothing);
  });

  testWidgets('机会商品展示价保留分与快照时间，区分选期外样本和未命中商品', (t) async {
    final card = _card(27, {
      'competition': {
        'day': '2026-12-10',
        'keyword': '鲜花',
        'state': 'unavailable',
        'outsidePeriod': true,
        'relatedCount': 1,
        'rows': [
          {'title': '仿真花', 'cents': 1900, 'heat': '22', 'related': false},
          {'title': '玫瑰花束', 'cents': 1299, 'heat': '100+', 'related': true},
        ],
      },
    });
    expect(card.matches('玫瑰'), isTrue);
    await _open(t, card, '机会商品快照');
    for (final text in [
      '所选日期之外',
      '最新采集暂不可用',
      '不能当作成交价',
      '标题未命中',
      '¥12.99',
      '100+',
    ]) {
      expect(find.textContaining(text), findsOneWidget);
    }
  });

  testWidgets('旧版决策只有事实与行动时不构造虚假对标', (t) async {
    await t.pumpWidget(MaterialApp(home: FindingEvidence(card: _card(26))));
    expect(find.byType(ExpansionTile), findsNothing);
  });

  testWidgets('售后按需请求单店并保留当前卡片日期，复核不按订单号合并', (t) async {
    final observed = <String>[];
    final api = DecisionApi((r) async {
      observed.add(r.uri.path);
      expect(r.method, 'GET');
      if (r.uri.path.endsWith('summary')) {
        return {
          'label': _shop.label,
          'days': [
            {'day': '2026-12-10', 'reportedRefund': 99900},
            {
              'day': _scope.last,
              'reportedRefund': 300,
              'detailRefund': 320,
              'refundPending': 2,
              'cashRefund': 0,
              'shippingCompensation': 80,
            },
          ],
        };
      }
      return {
        'rows': [
          [_scope.last, 'order', 'one', 100, null, null, null, null, '缺扣账依据'],
          [_scope.last, 'order', 'two', 220, null, 200, null, null, '未结日待核'],
          ['2026-12-13', 'other', 'outside', 200, null, null, null, null, '待查'],
        ],
      };
    }, [_shop.id]);
    final card = _card(11);
    await _open(t, card, '售后对账明细', api: api);
    expect(observed, ['/shop/${_shop.id}/desk/summary']);
    expect(find.text('¥3.00'), findsOneWidget);
    expect(find.text('¥3.20'), findsOneWidget);
    expect(find.text('¥0.00'), findsOneWidget);
    expect(find.text('¥0.80'), findsOneWidget);
    expect(find.text('¥999.00'), findsNothing);
    expect(find.textContaining('整单退券分配情况待核'), findsOneWidget);
    final button = find.text('查看当日退款复核');
    await t.ensureVisible(button);
    await t.pumpAndSettle();
    await t.tap(button);
    await t.pumpAndSettle();
    expect(observed.last, '/shop/${_shop.id}/desk/exceptions');
    expect(find.text('order'), findsNWidgets(2));
    expect(find.text('outside'), findsNothing);
    final unauthorized = DecisionApi(
      (r) async => throw StateError('不应发出请求'),
      [],
    );
    await expectLater(unauthorized.refundDetails(card), throwsStateError);
    await expectLater(api.refundDetails(_card(26)), throwsStateError);
    for (final row in [
      [_scope.last, 'order', 'claim', '100', null, null, null, null, '待查'],
      [_scope.last, 'order', 'claim', 100, true, null, null, null, '待查'],
      [_scope.last, 'order', 'claim', 100, null, 1.5, null, null, '待查'],
    ]) {
      final bad = DecisionApi((_) async => {'rows': [row]}, [_shop.id]);
      await expectLater(bad.refundDetails(card, exceptions: true), throwsFormatException);
    }
    expect(observed, hasLength(2));
  });

  testWidgets('分日统计按需查询，保留同单多类的去重合计、资金正负与金额遮罩', (t) async {
    final observed = <String>[];
    final api = DecisionApi((request) async {
      expect(request.method, 'GET');
      expect(request.uri.hasQuery, isFalse);
      expect(request.uri.path, startsWith('/shop/${_shop.id}/desk/'));
      final section = request.uri.pathSegments.last;
      observed.add(section);
      return switch (section) {
        'summary' => _summary(),
        'refundstages' => _stages(),
        'marketing' => _marketing(),
        _ => throw StateError(section),
      };
    }, [_shop.id]);
    final card = _card(11);
    expect(card.matches('营销补贴'), isTrue);
    expect(card.matches('已收货部分退款'), isTrue);
    await _open(t, card, '售后对账明细', api: api);
    expect(observed, ['summary']);
    await _tap(t, find.text('退款分类'));
    expect(observed, ['summary', 'refundstages']);
    for (final name in AfterSaleTable.categories) {
      expect(find.text(name), findsWidgets);
    }
    expect(find.text('2 笔 / 1 单 · ¥2.30'), findsOneWidget);
    expect(find.text('笔数待核 / 单数待核 · 待核'), findsOneWidget);
    expect(find.text('售后待核'), findsOneWidget);
    expect(find.text('¥2.29'), findsOneWidget);
    await _tap(t, find.text('已发货部分退款'));
    expect(find.text('¥1.00'), findsOneWidget);
    await _tap(t, find.text('营销补贴'));
    for (final value in [
      '¥1.11',
      '¥1.12',
      '¥1.18',
      '−¥0.06',
      '¥4.01',
      '¥4.10',
      '¥0.09',
    ]) {
      expect(find.text(value), findsOneWidget);
    }
    expect(find.textContaining('¥999.00'), findsNothing);
    await _tap(t, find.byTooltip('隐藏金额'));
    expect(find.textContaining('¥'), findsNothing);
    expect(find.text('••••'), findsWidgets);
    expect(find.text('待核'), findsWidgets);
    await _tap(t, find.byTooltip('显示金额'));
    expect(find.text('¥4.01'), findsOneWidget);
    await _tap(t, find.byType(DropdownButton<String>));
    await _tap(t, find.text(_scope.first).last);
    expect(find.textContaining('暂无退款分类数据'), findsOneWidget);
    expect(find.text('资金待补采'), findsOneWidget);
    expect(find.text('¥0.00'), findsWidgets);
    expect(find.text('¥4.01'), findsNothing);
    expect(observed, ['summary', 'refundstages', 'marketing']);
    expect(t.takeException(), isNull);
  });

  testWidgets('旧服务缺少分类时保留日报和补贴表，重试时失效的会话通知工作空间', (t) async {
    var attempts = 0;
    final expired = <String>[];
    final api = DecisionApi((request) async {
      if (request.uri.path.endsWith('summary')) return _summary();
      if (request.uri.path.endsWith('marketing')) return _marketing();
      if (++attempts == 1) throw const DeskError('分类暂不可用');
      throw const DeskError('会话过期', signedOut: true);
    }, [_shop.id]);
    await _open(t, _card(11), '售后对账明细', api: api, onExpired: expired.add);
    await _tap(t, find.text('退款分类'));
    expect(expired, isEmpty);
    expect(find.text('分类暂不可用'), findsOneWidget);
    expect(find.text('¥2.30'), findsOneWidget);
    await _tap(t, find.text('营销补贴'));
    expect(find.text('¥4.01'), findsOneWidget);
    await _tap(t, find.text('重新读取'));
    expect(expired, ['会话过期']);
  });

  test('分类与补贴只能读取已授权售后卡，拒绝重复、缺列和非整数分', () async {
    final card = _card(11);
    final denied = DecisionApi((_) async => fail('不能发出跨店请求'), []);
    for (final table in AfterSaleTable.values) {
      await expectLater(denied.afterSaleStats(card, table), throwsStateError);
      final data = table == AfterSaleTable.stages ? _stages() : _marketing();
      final api = DecisionApi((_) async => data, [_shop.id]);
      await expectLater(api.afterSaleStats(_card(26), table), throwsStateError);
      final valid = await api.afterSaleStats(card, table);
      expect(valid.keys, isNot(contains('2026-12-10')));
      expect(valid.keys, isNot(contains('2026-12-13')));
      final rows = data['rows'] as List;
      rows.add(rows[1]);
      await expectLater(api.afterSaleStats(card, table), throwsFormatException);
      rows.removeLast();
      rows[1][4] = 0.1;
      await expectLater(api.afterSaleStats(card, table), throwsFormatException);
      data['fields'].removeLast();
      await expectLater(api.afterSaleStats(card, table), throwsFormatException);
    }
  });

  testWidgets('逐单对账在本机过滤和翻页，完整编号、关联依据和金额只显示当前选中的一单', (t) async {
    final observed = <String>[];
    final api = DecisionApi((request) async {
      observed.add(request.uri.toString());
      expect(request.method, 'GET');
      return _orders();
    }, [_shop.id]);
    final card = _card(14);
    expect(card.matches('逐单核验'), isTrue);
    await _open(t, card, '逐单对账', api: api);
    expect(observed, ['/shop/${_shop.id}/desk/orderchecks']);
    expect(find.text('匹配 7 单，共 7 单'), findsOneWidget);
    expect(find.textContaining('fixture-'), findsNothing);
    expect(find.textContaining('8106'), findsNothing);
    await _tap(t, find.textContaining('查看更多订单'));
    expect(find.text('待核 · ••••8106'), findsOneWidget);
    await _tap(t, find.text('有差异'));
    expect(find.text('匹配 1 单，共 7 单'), findsOneWidget);
    await _tap(t, find.text('有差异 · ••••8103'));
    expect(find.textContaining('bill-'), findsNothing);
    expect(find.textContaining('¥'), findsNothing);
    await _tap(t, find.text('显示本单金额和编号'));
    expect(find.text('订单号 fixture-8103'), findsOneWidget);
    expect(find.text('成交日 2026-11-01'), findsOneWidget);
    expect(find.text('−¥0.01'), findsOneWidget);
    expect(find.text('+¥0.01'), findsOneWidget);
    expect(find.text('对照本金'), findsOneWidget);
    expect(find.text('售后编号 claim-3'), findsOneWidget);
    expect(find.text('对账编号 bill-3'), findsOneWidget);
    expect(find.text('查看退券扣账'), findsOneWidget);
    t.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
    await t.pump();
    t.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await t.pumpAndSettle();
    expect(find.textContaining('bill-'), findsNothing);
    expect(find.textContaining('¥'), findsNothing);
    await _tap(t, find.text('显示本单金额和编号'));
    expect(find.text('对账编号 bill-3'), findsOneWidget);
    await _tap(t, find.text('全部'));
    expect(find.textContaining('bill-'), findsNothing);
    expect(find.textContaining('¥'), findsNothing);
    await t.enterText(find.byType(TextField), '8106');
    await t.pumpAndSettle();
    expect(find.text('匹配 1 单，共 7 单'), findsOneWidget);
    expect(find.text('待核 · ••••8106'), findsOneWidget);
    expect(find.textContaining('8107'), findsNothing);
    await _tap(t, find.text('逐单对账'));
    expect(find.byType(TextField), findsNothing);
    expect(observed, hasLength(1));
    await _tap(t, find.text('逐单对账'));
    expect(find.text('匹配 7 单，共 7 单'), findsOneWidget);
    expect(observed, hasLength(2));
    expect(t.takeException(), isNull);
  });

  test('逐单核验仅开放给当前店的对账场景并拒绝空单号、重复及未知状态', () async {
    final card = _card(17);
    final data = _orders();
    final api = DecisionApi((_) async => data, [_shop.id]);
    final denied = DecisionApi((_) async => fail('越权请求'), []);
    await expectLater(denied.orderChecks(card), throwsStateError);
    await expectLater(api.orderChecks(_card(26)), throwsStateError);
    expect(await api.orderChecks(_card(11)), hasLength(7));
    expect(await api.orderChecks(card), hasLength(7));
    final rows = data['rows'] as List;
    rows.first[1] = '';
    await expectLater(api.orderChecks(card), throwsFormatException);
    rows.first[1] = rows[1][1];
    await expectLater(api.orderChecks(card), throwsFormatException);
    rows.first[1] = 'synthetic';
    rows.first[2] = 'unknown';
    await expectLater(api.orderChecks(card), throwsFormatException);
  });

  testWidgets('逐单对账缺表时不影响原有售后对账，失效时通知工作空间', (t) async {
    final expired = <String>[];
    var attempts = 0;
    final api = DecisionApi((request) async {
      if (request.uri.path.endsWith('summary')) return _summary();
      if (++attempts == 1) throw const DeskError('当前服务缺表');
      throw const DeskError('登录失效', signedOut: true);
    }, [_shop.id]);
    await _open(t, _card(11), '售后对账明细', api: api, onExpired: expired.add);
    expect(attempts, 0);
    await _tap(t, find.text('逐单对账'));
    expect(find.text('当前服务缺表'), findsOneWidget);
    expect(find.text('¥2.30'), findsOneWidget);
    await _tap(t, find.text('重新读取逐单对账'));
    expect(expired, ['登录失效']);
  });

  testWidgets('收起逐单对账后收到权限失效，仍通知原工作空间', (t) async {
    final pending = Completer<Json>();
    final expired = <String>[];
    final api = DecisionApi((_) => pending.future, [_shop.id]);
    await t.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: FindingEvidence(
            card: _card(17),
            api: api,
            onExpired: expired.add,
          ),
        ),
      ),
    );
    await t.tap(find.text('逐单对账'));
    await t.pump();
    await t.pump(const Duration(milliseconds: 450));
    expect(find.byType(LinearProgressIndicator), findsOneWidget);
    await t.tap(find.text('逐单对账'));
    await t.pumpAndSettle();
    pending.completeError(const DeskError('店铺已移除', signedOut: true));
    await t.pump();
    expect(expired, ['店铺已移除']);
    expect(t.takeException(), isNull);
  });

  testWidgets('保留历史手填对标，新增只允许原料到仓价', (t) async {
    final data = demoReport(_scope);
    data['shops'][0]['book'] = {
      'mall': '8',
      'revision': 1,
      'profile': {'state': '正常经营', 'goal': '保利润', 'resume': ''},
      'actions': [],
      'observations': [
        {
          'kind': '同行支付转化率',
          'day': _scope.last,
          'value': 500,
          'source': '历史样本',
          'sku': '',
          'match': '同类目',
        },
      ],
    };
    await t.pumpWidget(
      MaterialApp(
        home: DecisionJournal(
          report: Report(_scope, data),
          role: 'owner',
          onSave: (_, _) async => fail('仅打开表单，不应保存'),
        ),
      ),
    );
    expect(find.textContaining('同行支付转化率 · 5.00%'), findsOneWidget);
    expect(find.text('添加对标记录'), findsNothing);
    await t.tap(find.text('添加原料到仓价'));
    await t.pumpAndSettle();
    expect(find.text('每件原料到仓价（元）'), findsOneWidget);
    expect(find.text('竞品到手价'), findsNothing);
    expect(find.text('同行支付转化率'), findsNothing);
  });
}
