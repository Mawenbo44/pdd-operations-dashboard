import 'package:material_ui/material_ui.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:dianzhang_mobile/decision_api.dart';
import 'package:dianzhang_mobile/decision_journal.dart';
import 'package:dianzhang_mobile/demo.dart';
import 'package:dianzhang_mobile/finding_evidence.dart';

final _shop = demoShops.first;
final _scope = Scope([_shop.id], '2026-12-11', '2026-12-12');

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
}) async {
  t.view.devicePixelRatio = 1;
  t.view.physicalSize = const Size(320, 680);
  addTearDown(t.view.resetPhysicalSize);
  addTearDown(t.view.resetDevicePixelRatio);
  await t.pumpWidget(
    MaterialApp(
      home: Scaffold(
        body: SingleChildScrollView(
          child: FindingEvidence(card: card, api: api),
        ),
      ),
    ),
  );
  await t.tap(find.text(title));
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
    expect(observed, hasLength(2));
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
          api: DecisionApi((r) async => {}, [_shop.id]),
          onExpired: (message) => fail(message),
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
