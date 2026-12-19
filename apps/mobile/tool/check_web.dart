import 'dart:async';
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
  final result = await runWebReference(
    jsonEncode({
      'periods': periods,
      'cards': [
        for (final c in report.all)
          {
            'id': c.id,
            'shop': c.shop,
            'status': c.status,
            'impact': c.impact,
            'priority': c.priority,
          },
      ],
    }),
  );
  require(jsonEncode(result['money']) == jsonEncode(expected), 'Web JS 两期金额');
  require(
    jsonEncode(result['selected']) ==
        jsonEncode([
          for (final item in report.priorities) [item.shop, item.id],
        ]),
    'Web JS 首屏优先判断',
  );
}

Future<Json> runWebReference(
  String input, {
  Duration timeout = const Duration(seconds: 10),
}) async {
  final starting = Process.start('node', [
    Platform.script.resolve('web_reference.cjs').toFilePath(),
  ]);
  final proc = await starting.timeout(
    timeout,
    onTimeout: () {
      unawaited(
        starting.then<void>((p) {
          p.kill(ProcessSignal.sigkill);
        }, onError: (Object _) {}),
      );
      throw TimeoutException('Web 核对程序启动超时');
    },
  );
  try {
    final output = proc.stdout.transform(utf8.decoder).join();
    final errors = proc.stderr.transform(utf8.decoder).join();
    proc.stdin.writeln(input);
    final results = await Future.wait<dynamic>([
      proc.stdin.close(),
      proc.exitCode,
      output,
      errors,
    ], eagerError: true).timeout(timeout);
    if (results[1] != 0) throw StateError(results[3] as String);
    return jsonDecode(results[2] as String) as Json;
  } catch (_) {
    proc.kill(ProcessSignal.sigkill);
    rethrow;
  }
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
            result.checkedDays == user.shops.length * 14 &&
            result.incompleteDays == 0 &&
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
        final card = b.all.singleWhere((c) => c.id == 11);
        final api = DecisionApi(site.send, ids);
        for (final load in [
          () => api.afterSaleStats(card, AfterSaleTable.marketing),
          () => api.orderChecks(card),
        ]) {
          try {
            await load();
            throw StateError('旧服务未提供新统计表');
          } on DeskError catch (e) {
            require(!e.signedOut, '可选表缺失不应退出');
          }
        }
        require((await api.refundDetails(card)).isNotEmpty, '旧版仍可查售后');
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
  final card = report.shops.first.cards.singleWhere((c) => c.id == 11);
  final stages = (await api.afterSaleStats(
    card,
    AfterSaleTable.stages,
  ))[scope.last]!;
  final total = stages.first;
  require(
    total['退款分类'] == '合计' &&
        total['退款笔数'] == 2 &&
        total['退款订单数'] == 1 &&
        total['已核本金¥'] == 118000 &&
        total['退券扣账¥'] == 0 &&
        stages.singleWhere((r) => r['退款分类'] == '未发货退款')['售后金额¥'] == 100 &&
        stages.singleWhere((r) => r['退款分类'] == '已收货部分退款')['售后金额¥'] == 117900,
    '同单两笔退款分组与订单去重',
  );
  final pendingShop = report.shops.singleWhere((s) => s.id == ids[1]);
  final verifiedOrder = (await api.orderChecks(card)).single;
  final discrepancy = (await api.orderChecks(
    pendingShop.cards.singleWhere((c) => c.id == 14),
  )).single;
  require(
    verifiedOrder['核验状态'] == '已核对' &&
        verifiedOrder['成功退款笔数'] == 2 &&
        verifiedOrder['对照本金¥'] == 118000 &&
        verifiedOrder['平台补贴净额¥'] == -3 &&
        discrepancy['核验状态'] == '有差异' &&
        discrepancy['回款差额¥'] == -1,
    '同号订单按店核验，补贴不冲抵回款差额',
  );
  final pending = await api.afterSaleStats(
    pendingShop.cards.singleWhere((c) => c.id == 11),
    AfterSaleTable.stages,
  );
  require(
    pending[scope.last]!.every((r) => r['已核本金¥'] == null && r['退券扣账¥'] == null),
    '未核实的本金和退券在合计与分组中均应留空',
  );
  final marketing = (await api.afterSaleStats(
    card,
    AfterSaleTable.marketing,
  ))[scope.last]!.single;
  require(
    marketing['订单平台优惠¥'] == 100 &&
        marketing['券净额¥'] == 100 &&
        marketing['平台补贴退回¥'] == 3 &&
        marketing['平台补贴净额¥'] == -3,
    '按成交日与入账日分别取补贴统计',
  );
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
  require(!caps.standard && !caps.deep, '只读成员不可发起在线问答');
  for (final mode in ['auto', 'standard', 'deep']) {
    final answer = await api.ask(scope, '利润为什么变化？', mode);
    final profitShops = answer.sources
        .where((source) => source.scene == 13)
        .map((source) => source.shop)
        .toSet();
    require(
      answer.notice &&
          answer.provider == 'local' &&
          !answer.text.contains('¥') &&
          profitShops.containsAll(ids),
      mode,
    );
    require(answer.sources.any((s) => s.supplemental), '保留补充查询');
    for (final source in answer.sources) {
      final resolved = answer.resolve(report, source);
      if (source.supplemental) {
        final card = report.all.singleWhere(
          (c) => c.shop == source.shop && c.id == source.scene,
        );
        require(
          source.evidenceHash != null &&
              source.evidenceHash != card.evidenceHash &&
              resolved == null,
          '补充查询不可跳转到普通决策卡',
        );
      } else {
        require(resolved != null, '依据跳转');
      }
    }
  }
  final pair = await api.ask(scope, 'fixture-a 和 fixture-b 哪家店利润高？', 'auto');
  final comparison = pair.sources.singleWhere((source) => source.scene == 1);
  require(
    pair.evidenceScope.matches(
          Scope(ids.take(2).toList(), scope.first, scope.last),
        ) &&
        pair.resolve(report, comparison) == null,
    '两店比较不能引用三店合计',
  );
  final pairReport = await api.load(pair.evidenceScope);
  require(pair.resolve(pairReport, comparison) != null, '按点名范围核对两店依据');
  // A named shop can fail while the remaining reports are available.
  // The dashboard must never substitute one of those stores in this reply.
  final unavailable = await api.ask(scope, '遇到缺报演练，fixture-a的利润是多少？', 'auto');
  require(
    unavailable.notice &&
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
  final second = await api.ask(
    scope,
    '那推广呢？',
    'standard',
    previous: question,
    context: sku.context,
  );
  final third = await api.ask(
    scope,
    '那退款呢？',
    'standard',
    previous: '那推广呢？',
    context: second.context,
  );
  require(
    third.sources.isNotEmpty &&
        third.sources.every((source) => source.shop == ids[1]) &&
        third.sources.any((source) => source.query == 'other-sku'),
    '连续追问保留店铺和指定规格',
  );
  print(
    'Viewer, shop scope, extended findings, totals and read-only notices passed.',
  );
}
