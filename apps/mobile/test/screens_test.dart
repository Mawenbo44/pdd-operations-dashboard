import 'package:material_ui/material_ui.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:dianzhang_mobile/main.dart';
import 'package:dianzhang_mobile/decision_api.dart';
import 'package:dianzhang_mobile/demo.dart';
import 'package:dianzhang_mobile/workspace.dart';
import 'package:dianzhang_mobile/desk_connection.dart';

void main() {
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

  testWidgets('标准可用和深度回退按服务器状态展示，回答标注实际来源', (t) async {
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
          'provider': 'deepseek',
          'reason': '合成回答',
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
    expect(find.textContaining('标准 · DeepSeek'), findsOneWidget);
    expect(find.textContaining('深度 · 本地'), findsOneWidget);
    expect(posts, 0);
    await t.tap(find.text('利润为什么变化？'));
    await t.pumpAndSettle();
    expect(posts, 1);
    expect(find.text('DeepSeek'), findsOneWidget);
    expect(find.text('fixture-model'), findsOneWidget);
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
      await tap(find.byTooltip('发送'));
      expect(find.text('本地分析'), findsOneWidget);
      await tap(find.textContaining('[1] 禾田食品旗舰店 · 在售与库存'));
      expect(find.text('复核方法'), findsOneWidget);
      Navigator.of(t.element(find.text('复核方法'))).pop();
      await t.pumpAndSettle();
      await tap(find.byTooltip('选择店铺和日期'));
      await tap(find.text('全选'));
      await tap(find.text('查看 3 家店铺'));
      expect(find.textContaining('退款日报尚未发布'), findsOneWidget);
      expect(find.text('¥8,426.50'), findsNothing);
      await tap(find.text('问答'));
      expect(find.text('本地分析'), findsNothing);
      await tap(find.byTooltip('退出演示'));
      expect(find.text('登录经营工作台'), findsOneWidget);
    });
  }
}
