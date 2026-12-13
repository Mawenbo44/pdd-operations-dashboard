import 'dart:io';
import 'package:dianzhang_mobile/desk_connection.dart';
import 'package:dianzhang_mobile/decision_api.dart';

void require(bool ok, String step) {
  if (!ok) throw StateError(step);
}

Future<void> main(List<String> args) async {
  final site = DeskConnection.loopback(int.parse(args.single));
  try {
    await site.login('fixture-reader', stdin.readLineSync()!);
    final user = await site.account();
    final ids = user.shops.map((s) => s.id).toList();
    require(user.role == 'viewer', '成员角色');
    require(ids.join() == 'a' * 32 + 'b' * 32 + 'c' * 32, '授权店铺范围');
    final api = DecisionApi(site.send, ids);
    final scope = Scope.recent(ids, DateTime.now());
    final report = await api.load(scope);
    require(report.all.length == 49 && report.total('profit') == 1470000,
        '三店决策与合计');
    final single = await api.load(Scope([ids.first], scope.first, scope.last));
    require(single.all.length == 17, '单店决策');
    final caps = await api.capabilities();
    require(!caps.standard && !caps.deep, '本地模式');
    for (final mode in ['auto', 'standard', 'deep']) {
      final answer = await api.ask(scope, '利润为什么变化？', mode);
      require(answer.provider == 'local' && answer.sources.length == 3, mode);
      for (final source in answer.sources) {
        require(answer.resolve(report, source) != null, '依据跳转');
      }
    }
    print(
        'Viewer, shop scope, 49/17 findings, totals and local answers passed.');
  } finally {
    await site.logout();
  }
}
