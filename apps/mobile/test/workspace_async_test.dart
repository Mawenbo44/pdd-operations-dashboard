import 'dart:async';

import 'package:material_ui/material_ui.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:dianzhang_mobile/decision_api.dart';
import 'package:dianzhang_mobile/demo.dart';
import 'package:dianzhang_mobile/workspace.dart';
import 'package:dianzhang_mobile/desk_connection.dart';

Future<void> enter(
  WidgetTester t,
  Transport transport, {
  int count = 1,
  bool loading = false,
}) async {
  final shops = demoShops.take(count).toList();
  await t.pumpWidget(
    MaterialApp(
      home: Builder(
        builder: (ctx) => Scaffold(
          body: TextButton(
            onPressed: () {
              final api = DecisionApi(transport, shops.map((s) => s.id));
              Navigator.of(ctx).push<String>(
                MaterialPageRoute(
                  builder: (_) =>
                      Workspace(shops: shops, api: api, role: 'owner'),
                ),
              );
            },
            child: const Text('登录'),
          ),
        ),
      ),
    ),
  );
  await t.tap(find.text('登录'));
  if (loading) {
    await t.pump();
    await t.pump(const Duration(milliseconds: 600));
  } else {
    await t.pumpAndSettle();
  }
}

Future<void> yesterday(WidgetTester t) async {
  await t.tap(find.byTooltip('选择店铺和日期'));
  await t.pump();
  await t.pump(const Duration(milliseconds: 600));
  await t.tap(find.text('昨日'));
  await t.pump();
  await t.tap(find.text('查看 1 家店铺'));
  await t.pumpAndSettle();
  expect(find.text('¥762.50'), findsOneWidget);
}

Future<void> ask(WidgetTester t, String question) async {
  await t.tap(find.text('问答'));
  await t.pumpAndSettle();
  await t.enterText(find.byType(TextField), question);
  await t.tap(find.byTooltip('发送'));
  await t.pump();
}

void main() {
  for (final request in ['报表', '问答', '回答依据']) {
    testWidgets('切换筛选后仍处理本次登录的失效通知 · $request', (t) async {
      final slow = Completer<Json>();
      var delayed = false;
      var reports = 0;
      await enter(t, (r) async {
        if (r.uri.path.endsWith('/decisions')) reports++;
        if (!delayed &&
            switch (request) {
              '报表' => reports == 1,
              '问答' => r.body != null,
              _ => reports == 2,
            }) {
          delayed = true;
          return slow.future;
        }
        final data = await demoTransport(r);
        if (r.body != null) data['first'] = data['last'];
        return data;
      }, loading: request == '报表');
      if (request != '报表') await ask(t, '利润为什么变化？');
      if (request == '回答依据') {
        await t.pump(const Duration(milliseconds: 250));
        await t.pumpAndSettle();
        await t.tap(find.text('[1] 禾田食品旗舰店 · 利润变化拆解'));
        await t.pump();
      }
      expect(delayed, isTrue);
      await yesterday(t);
      slow.completeError(const DeskError('权限已失效', signedOut: true));
      await t.pumpAndSettle();
      expect(find.text('登录'), findsOneWidget);
      expect(find.text('¥762.50'), findsNothing);
    });
  }

  testWidgets('问答已超时仍处理本次登录的失效通知', (t) async {
    final slow = Completer<Json>();
    await enter(t, (r) => r.body == null ? demoTransport(r) : slow.future);
    await ask(t, '利润');
    await t.pump(const Duration(seconds: 91));
    await t.pumpAndSettle();
    expect(find.text('暂时未取得回答，可重新发送'), findsOneWidget);
    slow.completeError(const DeskError('权限已失效', signedOut: true));
    await t.pumpAndSettle();
    expect(find.text('登录'), findsOneWidget);
  });

  testWidgets('上次登录的失效通知不能退出新会话', (t) async {
    final slow = Completer<Json>();
    await enter(t, (r) => r.body == null ? demoTransport(r) : slow.future);
    await ask(t, '利润');
    await t.tap(find.byTooltip('退出登录'));
    await t.pumpAndSettle();
    await t.tap(find.text('登录'));
    await t.pumpAndSettle();
    slow.completeError(const DeskError('权限已失效', signedOut: true));
    await t.pumpAndSettle();
    expect(find.text('¥5,126.40'), findsOneWidget);
  });

  testWidgets('切换筛选后忽略旧报表的普通错误', (t) async {
    final slow = Completer<Json>();
    var delayed = false;
    await enter(t, (r) async {
      if (!delayed && r.uri.path.endsWith('/decisions')) {
        delayed = true;
        return slow.future;
      }
      return demoTransport(r);
    }, loading: true);
    await yesterday(t);
    slow.completeError(const DeskError('报表暂不可用'));
    await t.pumpAndSettle();
    expect(find.text('¥762.50'), findsOneWidget);
    expect(find.text('报表暂不可用'), findsNothing);
  });

  for (final result in ['成功', '版本冲突', '超时']) {
    testWidgets('档案保存中返回后重新读取预算和版本 · $result', (t) async {
      final save = Completer<Json>();
      var reads = 0;
      final writes = <int>[];
      await enter(t, (r) async {
        if (r.uri.path.endsWith('/action')) {
          writes.add(r.body!['revision']);
          if (writes.length > 1) return {'revision': 2};
          expect(r.body!['budget'], 30000);
          return save.future;
        }
        final data = await demoTransport(r);
        if (r.uri.path.endsWith('/decisions')) {
          reads++;
          data['shops'][0]['book'] = {
            'mall': '1',
            'revision': save.isCompleted ? 1 : 0,
            'profile': {
              'state': '待确认',
              'goal': '保利润',
              'resume': '',
              'budget': save.isCompleted ? 30000 : 20000,
            },
            'actions': [],
            'observations': [],
          };
        }
        return data;
      });
      await t.tap(find.byTooltip('经营档案与行动复盘'));
      await t.pumpAndSettle();
      await t.tap(find.text('编辑'));
      await t.pumpAndSettle();
      await t.enterText(find.widgetWithText(TextFormField, '200.00'), '300.00');
      await t.tap(find.text('保存'));
      await t.pump();
      await t.pump(const Duration(milliseconds: 500));
      await t.pageBack();
      await t.pumpAndSettle();
      expect(find.byTooltip('档案保存中'), findsOneWidget);
      expect(find.byTooltip('经营档案与行动复盘'), findsNothing);
      switch (result) {
        case '成功':
          save.complete({'revision': 1});
        case '版本冲突':
          save.completeError(const DeskError('版本已更新', refreshJournal: true));
        case '超时':
          save.completeError(TimeoutException('超时'));
      }
      await t.pumpAndSettle();
      expect(writes, [0]);
      expect(reads, 2);
      if (result != '成功') {
        expect(find.byType(SnackBar), findsOneWidget);
        await t.pump(const Duration(seconds: 5));
        await t.pumpAndSettle();
      }
      await t.tap(find.byTooltip('经营档案与行动复盘'));
      await t.pumpAndSettle();
      expect(find.textContaining('日预算 300.00'), findsOneWidget);
      await t.tap(find.text('编辑'));
      await t.pumpAndSettle();
      await t.tap(find.text('保存'));
      await t.pumpAndSettle();
      expect(writes, [0, 1]);
      expect(find.byTooltip('经营档案与行动复盘'), findsOneWidget);
    });
  }

  testWidgets('首页等待全部店铺放行，重读后才展示利润', (t) async {
    var ready = false;
    await enter(t, (r) async {
      final data = await demoTransport(r);
      if (r.uri.path.endsWith('/decisions')) {
        data['shops'][1]['home']['current'] = ready;
      }
      return data;
    }, count: 2);
    expect(find.text('经营报表准备中'), findsOneWidget);
    expect(find.textContaining('待核'), findsNothing);
    expect(find.textContaining('¥'), findsNothing);
    expect(find.text('店铺贡献'), findsNothing);
    ready = true;
    await t.tap(find.text('刷新报表'));
    await t.pumpAndSettle();
    expect(find.text('经营报表准备中'), findsNothing);
    expect(find.textContaining('+¥830.00'), findsOneWidget);
    expect(find.textContaining('待核'), findsNothing);
  });

  testWidgets('错期暂停比较，重新读取后按店标注北京时间', (t) async {
    var firstRead = true;
    await enter(t, (r) async {
      final data = await demoTransport(r);
      if (r.uri.path.endsWith('/decisions')) {
        if (firstRead) data['shops'][1]['priorLast'] = data['shops'][1]['last'];
        data['shops'][0]['stamp'] = '2026-01-01T18:30:00Z';
        data['shops'][1]['stamp'] = null;
        firstRead = false;
      }
      return data;
    }, count: 2);
    expect(find.textContaining('已暂停比较'), findsOneWidget);
    expect(find.textContaining('较上期'), findsNothing);
    await t.tap(find.text('重新读取'));
    await t.pumpAndSettle();
    expect(find.textContaining('+¥830.00'), findsOneWidget);
    await t.drag(find.byType(ListView), const Offset(0, -1000));
    await t.pumpAndSettle();
    expect(find.text('禾田食品旗舰店 · 2026-01-02 02:30'), findsOneWidget);
    expect(find.text('青禾烘焙店 · 未提供同步时间'), findsOneWidget);
  });

  testWidgets('三店中点名两店时按回答范围重取对比依据', (t) async {
    final pair = demoShops.take(2).map((s) => s.id).toList();
    final scopes = <List<String>>[];
    await enter(t, (r) async {
      if (r.uri.path.endsWith('/decisions')) {
        scopes.add(r.uri.queryParametersAll['shop']!);
      }
      final response = await demoTransport(r);
      if (r.body != null) {
        response['context'] = {
          'shops': pair,
          'selector': '',
          'from': response['first'],
          'to': response['last'],
        };
        response['sources'][0]['evidenceHash'] = 'a' * 64;
      } else if (r.uri.path.endsWith('/decisions') && scopes.last.length == 2) {
        response['comparison']['evidenceHash'] = 'a' * 64;
      }
      return response;
    }, count: 3);
    await ask(t, '对比');
    await t.pump(const Duration(milliseconds: 250));
    await t.pumpAndSettle();
    await t.tap(find.text('[1] 多店对比 · 多店贡献'));
    await t.pumpAndSettle();
    expect(scopes.last, pair);
    expect(find.text('2/2 家可读'), findsOneWidget);
    expect(find.text('复核方法'), findsOneWidget);
  });
}
