import 'dart:convert';
import 'dart:io';

import 'package:dianzhang_mobile/desk_connection.dart';
import 'package:dianzhang_mobile/decision_api.dart';

import 'reconcile.dart';

Future<void> compareWeb(DeskConnection site, Report report) async {
  final periods = <List>[];
  final expected = <List<int?>>[];
  for (final shop in report.shops) {
    final web = await site.webSummary(shop.id);
    final days = web['days'] as List;
    for (final (first, last, values) in [
      (report.scope.first, report.scope.last, shop.current),
      (shop.priorFirst, shop.priorLast, shop.prior),
    ]) {
      periods.add(
        days
            .where(
              (d) =>
                  (d['day'] as String).compareTo(first) >= 0 &&
                  (d['day'] as String).compareTo(last) <= 0,
            )
            .toList(),
      );
      expected.add([for (final key in fields) values[key]]);
    }
  }
  final proc = await Process.start('node', [
    Platform.script.resolve('web_reference.cjs').toFilePath(),
  ]);
  final output = proc.stdout.transform(utf8.decoder).join();
  final errors = proc.stderr.transform(utf8.decoder).join();
  proc.stdin.writeln(
    jsonEncode({
      'periods': periods,
      'cards': [
        for (final c in report.all)
          {'id': c.id, 'shop': c.shop, 'status': c.status, 'impact': c.impact, 'priority': c.priority},
      ],
    }),
  );
  await proc.stdin.close();
  if (await proc.exitCode != 0) throw StateError(await errors);
  final result = jsonDecode(await output);
  require(jsonEncode(result['money']) == jsonEncode(expected), 'Web JS 两期金额');
  require(
    jsonEncode(result['selected']) ==
        jsonEncode([
          for (final item in report.priorities) [item.shop, item.id],
        ]),
    'Web JS 首屏优先判断',
  );
}

void require(bool ok, String step) {
  if (!ok) throw StateError(step);
}

Future<void> main(List<String> args) async {
  final seen = Scopes();
  final port = int.parse(args.single);
  for (final (name, role, group) in [
    ('fixture-owner', 'owner', 'A'),
    ('fixture-operator', 'operator', 'A'),
    ('fixture-reader', 'viewer', 'A'),
    ('fixture-other', 'owner', 'B'),
  ]) {
    final site = DeskConnection.loopback(port);
    try {
      await site.login(name, stdin.readLineSync()!);
      final user = await site.account();
      require(user.role == role, '角色不一致');
      final ids = user.shops.map((s) => s.id).toList();
      require(
        ids.join() ==
            (group == 'A' ? 'a' * 32 + 'b' * 32 + 'c' * 32 : 'd' * 32),
        '所属店铺不一致',
      );
      require(user.shops.first.label == 'fixture-a', '同名店铺');
      final status = seen.observe(group, site.registered, user.role);
      require(await site.ownerRosterAvailable() == (role == 'owner'), '成员管理入口');
      final result = await review(site, user.shops, DateTime.now());
      require(
        result.equal == (group == 'A' ? 21 : 6) &&
            result.unknown == 0 &&
            result.different == 0 &&
            result.missingCards == 0 &&
            result.changing == 0,
        result.summary,
      );
      print('$group $role ${result.summary} · $status');
      if (role == 'viewer') await checkAnswers(site);
      if (group == 'B') {
        final b = await DecisionApi(
          site.send,
          ids,
        ).load(Scope.recent(ids, DateTime.now()));
        require(b.total('profit') == 490700, '第二商家独立金额');
        require(b.shops.single.cards.every((c) => c.id < 18), '兼容基础结构');
      }
    } finally {
      await site.logout();
    }
    require(site.logoutConfirmed && site.registered.isEmpty, '退出与清理');
  }
}

Future<void> checkAnswers(DeskConnection site) async {
  final user = await site.account();
  final ids = user.shops.map((s) => s.id).toList();
  require(user.role == 'viewer', '成员角色');
  require(ids.join() == 'a' * 32 + 'b' * 32 + 'c' * 32, '授权店铺范围');
  final api = DecisionApi(site.send, ids);
  final scope = Scope.recent(ids, DateTime.now());
  final report = await api.load(scope);
  await compareWeb(site, report);
  bool hasInsights(ShopReport shop) {
    final scenes = shop.cards.map((card) => card.id).toSet();
    return scenes.containsAll([for (var id = 18; id <= 28; id++) id]);
  }
  require(
    report.shops.length == 3 &&
        report.shops.every(hasInsights) &&
        report.total('profit') == 1470000,
    '三店决策与合计',
  );
  final single = await api.load(Scope([ids.first], scope.first, scope.last));
  require(hasInsights(single.shops.single), '单店扩展决策');
  final caps = await api.capabilities();
  require(!caps.standard && !caps.deep, '本地模式');
  for (final mode in ['auto', 'standard', 'deep']) {
    final answer = await api.ask(scope, '利润为什么变化？', mode);
    final profitShops = answer.sources
        .where((source) => source.scene == 13)
        .map((source) => source.shop)
        .toSet();
    require(answer.provider == 'local' && profitShops.containsAll(ids), mode);
    for (final source in answer.sources) {
      require(answer.resolve(report, source) != null, '依据跳转');
    }
  }
  // A named shop can fail while the remaining reports are available.
  // The dashboard must never substitute one of those stores in this reply.
  final unavailable = await api.ask(scope, '遇到缺报演练，fixture-a的利润是多少？', 'auto');
  require(
    unavailable.provider == 'local' &&
        unavailable.sources.isEmpty &&
        unavailable.text.contains('fixture-a') &&
        !unavailable.text.contains('fixture-b') &&
        !unavailable.text.contains('fixture-c') &&
        !unavailable.text.contains('¥'),
    '点名店铺缺报时不得展示其他店铺的经营数据',
  );
  final singleAnswer = await api.ask(scope, 'fixture-b的利润是多少？', 'standard');
  require(
    singleAnswer.sources.isNotEmpty &&
        singleAnswer.sources.every((s) => s.shop == ids[1]),
    '只引用指定店铺',
  );
  const question = 'fixture-b 的 SKU:other-sku 每单赚多少？';
  final sku = await api.ask(scope, question, 'standard');
  final evidence = sku.sources.firstWhere((source) => source.scene == 25);
  require(
    evidence.shop == ids[1] &&
        evidence.query == 'other-sku' &&
        sku.resolve(report, evidence) == null,
    '不能将问题中的指定规格跳转到默认主力规格',
  );
  final second = await api.ask(scope, '那推广呢？', 'standard',
      previous: question, context: sku.context);
  final third = await api.ask(scope, '那退款呢？', 'standard',
      previous: '那推广呢？', context: second.context);
  require(
    third.sources.isNotEmpty &&
        third.sources.every((source) => source.shop == ids[1]) &&
        third.sources.any((source) => source.query == 'other-sku'),
    '连续追问保留店铺和指定规格',
  );
  print('Viewer, shop scope, extended findings, totals and local answers passed.');
}
