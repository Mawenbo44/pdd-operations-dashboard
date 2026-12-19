import 'dart:async';

import 'package:material_ui/material_ui.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:dianzhang_mobile/main.dart';
import 'package:dianzhang_mobile/decision_api.dart';
import 'package:dianzhang_mobile/demo.dart';
import 'package:dianzhang_mobile/workspace.dart';
import 'package:dianzhang_mobile/desk_connection.dart';

void main() {
  for (final backWhileSaving in [false, true]) {
    testWidgets('档案保存遇表单错误可重试，权限失效后清除整个工作空间，提前返回 $backWhileSaving', (t) async {
      final shop = demoShops.first;
      final write = Completer<Json>();
      var writes = 0;
      final api = DecisionApi((request) async {
        if (request.uri.path == '/desk/v1/action') {
          if (++writes == 1) throw const DeskError('请检查表单内容');
          return write.future;
        }
        final data = await demoTransport(request);
        if (request.uri.path == '/desk/v1/decisions') {
          data['shops'][0]['book'] = {
            'mall': '1',
            'revision': 0,
            'profile': {'goal': '保利润', 'state': '待确认', 'resume': '', 'budget': 20000},
            'actions': [],
            'observations': [],
          };
        }
        return data;
      }, [shop.id]);
      String? expired;
      await t.pumpWidget(MaterialApp(
        home: Builder(builder: (ctx) => Scaffold(body: TextButton(
          onPressed: () async {
            expired = await Navigator.of(ctx).push<String>(MaterialPageRoute(
              builder: (_) => Workspace(shops: [shop], api: api, role: 'owner'),
            ));
          },
          child: const Text('返回登录页'),
        ))),
      ));
      await t.tap(find.text('返回登录页'));
      await t.pumpAndSettle();
      expect(find.text('¥5,126.40'), findsOneWidget);
      await t.tap(find.byTooltip('经营档案与行动复盘'));
      await t.pumpAndSettle();
      for (var attempt = 0; attempt < 2; attempt++) {
        await t.tap(find.text('编辑'));
        await t.pumpAndSettle();
        await t.tap(find.text('保存'));
        await t.pump();
        if (attempt == 0) {
          await t.pumpAndSettle();
          expect(find.text('请检查表单内容'), findsOneWidget);
          expect(find.textContaining('日预算 200.00'), findsOneWidget);
        }
      }
      await t.pump(const Duration(milliseconds: 500));
      if (backWhileSaving) {
        await t.pageBack();
        await t.pumpAndSettle();
      }
      write.completeError(const DeskError('权限已失效', signedOut: true));
      await t.pumpAndSettle();
      expect(expired, '权限已失效');
      expect(find.text('返回登录页'), findsOneWidget);
      expect(find.textContaining('日预算 200.00'), findsNothing);
      expect(find.text('¥5,126.40'), findsNothing);
    });
  }

  testWidgets('单店长名称与报表读取重试', (t) async {
    t.view.devicePixelRatio = 1;
    t.view.physicalSize = const Size(320, 680);
    addTearDown(t.view.resetPhysicalSize);
    addTearDown(t.view.resetDevicePixelRatio);
    final shop = (id: demoShops.first.id, label: '测试店铺很长的名称' * 5);
    var loads = 0;
    final api = DecisionApi((request) async {
      if (request.uri.path.endsWith('/decisions')) {
        if (++loads == 1) throw const DeskError('报表暂不可用');
        final data = await demoTransport(request);
        data['shops'][0]['label'] = shop.label;
        return data;
      }
      return demoTransport(request);
    }, [shop.id]);
    await t.pumpWidget(
      MaterialApp(
        home: Workspace(shops: [shop], api: api, role: 'owner'),
      ),
    );
    await t.pumpAndSettle();
    expect(find.text('报表暂不可用'), findsOneWidget);
    await t.tap(find.text('重新读取'));
    await t.pumpAndSettle();
    expect(loads, 2);
    expect(find.text('¥5,126.40'), findsOneWidget);
    expect(t.takeException(), isNull);
  });

  testWidgets('只读成员没有就绪店铺时不请求报表或问答', (t) async {
    final api = DecisionApi((_) => fail('不应发送请求'), []);
    await t.pumpWidget(
      MaterialApp(
        home: Workspace(shops: const [], api: api, role: 'viewer'),
      ),
    );
    await t.pumpAndSettle();
    expect(find.text('只读成员'), findsOneWidget);
    expect(find.text('当前工作空间暂无已就绪店铺'), findsOneWidget);
    expect(find.byTooltip('选择店铺和日期'), findsNothing);
  });

  testWidgets('连续追问保留服务器确认的店铺与规格，切换筛选后清空', (t) async {
    final shops = demoShops.take(2).toList();
    final posts = <Json>[];
    final api = DecisionApi((request) async {
      final result = await demoTransport(request);
      if (request.body == null) return result;
      posts.add(request.body!);
      return {
        ...result,
        'provider': 'deepseek',
        'kind': 'answer',
        'context': {
          'shops': [shops.first.id],
          'from': result['first'],
          'to': result['last'],
          'selector': 'SKU:x2',
        },
      };
    }, shops.map((s) => s.id));
    await t.pumpWidget(
      MaterialApp(home: Workspace(shops: shops, api: api, role: 'operator')),
    );
    await t.pumpAndSettle();
    Future<void> tap(Finder target) async {
      await t.tap(target);
      await t.pumpAndSettle();
    }

    Future<void> ask(String question) async {
      await t.enterText(find.byType(TextField), question);
      await tap(find.byTooltip('发送'));
      await t.pump(const Duration(milliseconds: 200));
      await t.pumpAndSettle();
    }

    await tap(find.text('问答'));
    await ask('${shops.first.label} SKU:x2 的利润？');
    await ask('那推广呢？');
    await ask('那退款呢？');
    expect(posts.first.containsKey('context'), isFalse);
    expect(posts[2]['previous'], '那推广呢？');
    for (final post in posts.skip(1)) {
      expect(post['context'], {
        'shops': [shops.first.id],
        'from': post['from'],
        'to': post['to'],
        'selector': 'SKU:x2',
      });
    }
    await tap(find.byTooltip('选择店铺和日期'));
    await tap(find.text('昨日'));
    await tap(find.text('查看 2 家店铺'));
    await tap(find.text('问答'));
    await ask('利润是多少？');
    expect(posts, hasLength(4));
    expect(posts.last.containsKey('context'), isFalse);
    expect(posts.last.containsKey('previous'), isFalse);
  });

  testWidgets('提示和旧版本地摘要不能当作正式回答或传入下一次追问', (t) async {
    final shops = demoShops.take(1).toList();
    final posts = <Json>[];
    final api = DecisionApi((request) async {
      final result = await demoTransport(request);
      if (request.body == null) return result;
      posts.add(request.body!);
      return {
        ...result,
        if (posts.length == 1) 'kind': 'notice',
        'answer': posts.length == 1 ? '请稍后重试' : '不应显示的旧版摘要',
      };
    }, shops.map((s) => s.id));
    await t.pumpWidget(
      MaterialApp(home: Workspace(shops: shops, api: api, role: 'viewer')),
    );
    await t.pumpAndSettle();
    await t.tap(find.text('问答'));
    await t.pumpAndSettle();
    for (final q in ['昨天利润', '那退款呢']) {
      await t.enterText(find.byType(TextField), q);
      await t.tap(find.byTooltip('发送'));
      await t.pump(const Duration(milliseconds: 250));
      await t.pumpAndSettle();
    }
    expect(posts, hasLength(2));
    expect(posts.last.containsKey('previous'), isFalse);
    expect(find.text('提示'), findsNWidgets(2));
    expect(find.text('不应显示的旧版摘要'), findsNothing);
    expect(find.text('当前未取得在线回答，请稍后重试。'), findsOneWidget);
  });

  testWidgets('问答只显示可用状态和回答模式，隐藏服务商、型号和旧线路提示', (t) async {
    final shops = demoShops.take(2).toList();
    var posts = 0;
    final api = DecisionApi((request) async {
      if (request.uri.path == '/desk/v1/assistant' && request.body == null) {
        return {'version': 1, 'standard': true, 'deep': false};
      }
      final result = await demoTransport(request);
      if (request.body != null) {
        posts++;
        return {
          ...result,
          'model': 'fixture-model',
          'kind': 'answer',
          'provider': 'deepseek',
          'reason': '旧版 GPT 提示',
          'legend': '店铺1 = 测试店',
          'warning': '暂缓增长实验',
        };
      }
      return result;
    }, shops.map((s) => s.id));
    await t.pumpWidget(
      MaterialApp(
        home: Workspace(shops: shops, api: api, role: 'operator'),
      ),
    );
    await t.pumpAndSettle();
    expect(find.text('操作员'), findsOneWidget);
    await t.tap(find.text('问答'));
    await t.pumpAndSettle();
    expect(find.text('在线问答已开启'), findsOneWidget);
    expect(find.textContaining('可能产生费用'), findsOneWidget);
    expect(find.textContaining('发往服务器'), findsOneWidget);
    expect(find.textContaining('DeepSeek'), findsNothing);
    expect(posts, 0);
    await t.tap(find.text('利润为什么变化？'));
    await t.pumpAndSettle();
    expect(posts, 1);
    expect(find.text('常规'), findsOneWidget);
    expect(find.text('店铺1 = 测试店'), findsOneWidget);
    expect(find.text('暂缓增长实验'), findsOneWidget);
    expect(find.textContaining('DeepSeek'), findsNothing);
    expect(find.textContaining('GPT'), findsNothing);
    expect(find.textContaining('fixture-model'), findsNothing);
  });

  for (final (width, height, platform) in [
    (320.0, 760.0, TargetPlatform.android),
    (390.0, 760.0, TargetPlatform.android),
    (375.0, 667.0, TargetPlatform.iOS),
    (820.0, 1180.0, TargetPlatform.iOS),
  ]) {
    testWidgets('移动端演示：决策、过滤、引用、局部缺失及退出 ($platform $width)', (t) async {
      debugDefaultTargetPlatformOverride = platform;
      addTearDown(() => debugDefaultTargetPlatformOverride = null);
      t.view.devicePixelRatio = 1;
      t.view.physicalSize = Size(width, height);
      addTearDown(t.view.resetPhysicalSize);
      addTearDown(t.view.resetDevicePixelRatio);
      await t.pumpWidget(const ShopApp());
      Future<void> tap(Finder f) async {
        await t.ensureVisible(f.first);
        await t.pumpAndSettle();
        await t.tap(f.first);
        await t.pumpAndSettle();
        await t.pump(const Duration(milliseconds: 300));
        await t.pumpAndSettle();
        expect(t.takeException(), isNull);
      }

      await tap(find.text('体验演示数据'));
      expect(find.text('¥8,426.50'), findsOneWidget);
      expect(find.text('订单实收'), findsOneWidget);
      expect(find.text('支付金额'), findsOneWidget);
      expect(find.text('成交金额'), findsNothing);
      await tap(find.text('全部 17 项'));
      await t.enterText(find.byType(TextField), '库存');
      await t.pumpAndSettle();
      await tap(find.textContaining('仅剩 12 件'));
      await tap(find.text('就这项提问'));
      expect(find.textContaining('演示问答免费'), findsOneWidget);
      await tap(find.byTooltip('发送'));
      expect(find.text('演示示例'), findsOneWidget);
      await tap(find.textContaining('[1] 禾田食品旗舰店 · 在售与库存'));
      expect(find.text('复核方法'), findsOneWidget);
      Navigator.of(t.element(find.text('复核方法'))).pop();
      await t.pumpAndSettle();
      await tap(find.byTooltip('选择店铺和日期'));
      await tap(find.text('全选'));
      await tap(find.text('查看 3 家店铺'));
      expect(find.text('经营报表准备中'), findsOneWidget);
      expect(find.textContaining('退款日报尚未发布'), findsNothing);
      expect(find.textContaining('待核'), findsNothing);
      expect(find.text('¥8,426.50'), findsNothing);
      await tap(find.text('查看报表进度'));
      expect(find.textContaining('退款日报尚未发布'), findsOneWidget);
      Navigator.of(t.element(find.text('报表进度'))).pop();
      await t.pumpAndSettle();
      await tap(find.text('问答'));
      expect(find.text('演示示例'), findsNothing);
      await tap(find.byTooltip('退出演示'));
      expect(find.text('登录经营工作台'), findsOneWidget);
    });
  }
}
