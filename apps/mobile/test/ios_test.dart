import 'package:dianzhang_mobile/main.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

void main() {
  for (final screen in [
    (
      name: 'iPhone 横屏',
      size: const Size(812, 375),
      top: 0.0,
      bottom: 21.0,
      keyboard: 218.0,
    ),
    (
      name: 'iPhone SE',
      size: const Size(375, 667),
      top: 20.0,
      bottom: 0.0,
      keyboard: 285.0,
    ),
    (
      name: 'iPhone',
      size: const Size(393, 852),
      top: 59.0,
      bottom: 34.0,
      keyboard: 336.0,
    ),
    (
      name: 'iPad',
      size: const Size(820, 1180),
      top: 24.0,
      bottom: 20.0,
      keyboard: 420.0,
    ),
  ]) {
    testWidgets('${screen.name} 登录、键盘、问答和退出', (tester) async {
      final view = tester.view;
      view.devicePixelRatio = 1;
      view.physicalSize = screen.size;
      view.viewPadding = FakeViewPadding(
        top: screen.top,
        bottom: screen.bottom,
      );
      view.padding = view.viewPadding;
      addTearDown(view.reset);

      Future<void> keyboard(bool visible) async {
        view.viewInsets = FakeViewPadding(
          bottom: visible ? screen.keyboard : 0,
        );
        view.padding = FakeViewPadding(
          top: screen.top,
          bottom: visible ? 0 : screen.bottom,
        );
        await tester.pumpAndSettle();
        expect(tester.takeException(), isNull);
      }

      Future<void> tap(Finder finder) async {
        await tester.ensureVisible(finder.first);
        await tester.pumpAndSettle();
        await tester.tap(finder.first);
        await tester.pumpAndSettle();
        expect(tester.takeException(), isNull);
      }

      await tester.pumpWidget(const ShopApp());
      final fields = find.byType(TextField);
      expect(tester.widget<TextField>(fields.last).obscureText, isTrue);
      await tester.enterText(fields.first, 'demo');
      await keyboard(true);
      await tester.testTextInput.receiveAction(TextInputAction.next);
      await tester.pumpAndSettle();
      await tester.testTextInput.receiveAction(TextInputAction.done);
      await keyboard(false);
      expect(find.text('请输入账号和密码'), findsOneWidget);
      await tap(find.text('体验演示数据'));
      expect(find.text('¥8,426.50'), findsOneWidget);
      expect(
        tester.getTopLeft(find.byTooltip('退出演示')).dy,
        greaterThanOrEqualTo(screen.top),
      );
      expect(
        tester.getBottomLeft(find.text('问答')).dy,
        lessThanOrEqualTo(screen.size.height - screen.bottom),
      );
      await tester.scrollUntilVisible(
        find.text('全部 17 项'),
        110,
        scrollable: find.byType(Scrollable).first,
      );
      await tap(find.text('全部 17 项'));
      await tester.enterText(fields.first, '库存');
      await keyboard(true);
      await tester.testTextInput.receiveAction(TextInputAction.done);
      await keyboard(false);
      expect(find.textContaining('仅剩 12 件'), findsOneWidget);
      Navigator.of(tester.element(find.text('全部决策'))).pop();
      await tester.pumpAndSettle();
      await tap(find.text('问答'));
      await tester.enterText(fields, '最近利润为什么下降？');
      await keyboard(true);
      expect(
        tester.getBottomLeft(find.byTooltip('发送')).dy,
        lessThanOrEqualTo(screen.size.height - screen.keyboard),
      );
      await tester.testTextInput.receiveAction(TextInputAction.send);
      await keyboard(false);
      expect(find.text('演示示例'), findsOneWidget);
      await tap(find.byTooltip('退出演示'));
      expect(find.text('登录经营工作台'), findsOneWidget);
      expect(tester.widget<TextField>(fields.first).controller!.text, isEmpty);
    }, variant: TargetPlatformVariant.only(TargetPlatform.iOS));
  }
}
