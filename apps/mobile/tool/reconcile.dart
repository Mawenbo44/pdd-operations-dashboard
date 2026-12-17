import 'package:dianzhang_mobile/decision_api.dart';
import 'package:dianzhang_mobile/desk_connection.dart';

const fields = ['profit', 'income', 'gmv'];
const names = {'profit': '经营利润', 'income': '订单实收', 'gmv': '支付金额'};

/// A sample contains no shop names, IDs, account names or monetary amounts.
class Result {
  int equal = 0, unknown = 0, different = 0, changing = 0;
  int missingCards = 0;
  final details = <String>[];

  void compare(int? app, int? web, String label) {
    if (app == null) {
      unknown++;
      details.add('$label：${web == null ? "两端均缺数" : "App 待核，Web 有值"}');
    } else if (app == web) {
      equal++;
    } else {
      different++;
      details.add('$label：${web == null ? "Web 缺数，App 有值" : "金额不一致"}');
    }
  }

  void defer(String reason) {
    changing++;
    details.add(reason);
  }

  String get summary =>
      '相同 $equal 项，待核 $unknown 项，差异 $different 项，暂缓 $changing 处'
      '${missingCards == 0 ? "" : "，缺少基础判断 $missingCards 项"}';
}

typedef Daily = Map<String, Json>;

/// Mirror work/desk.js slice/aggregate. Never recreate the profit formula.
int? dailyTotal(Daily table, String first, String last, String key) {
  final end = DateTime.parse('${last}T00:00:00Z');
  var d = DateTime.parse('${first}T00:00:00Z');
  check(!end.isBefore(d) && end.difference(d).inDays < 90);
  var sum = 0;
  while (!d.isAfter(end)) {
    final value = table[iso(d)]?[key];
    if (value is! int) return null;
    sum += value;
    d = d.add(const Duration(days: 1));
  }
  return sum;
}

Future<Result> reconcile(
  Report report,
  Future<Json> Function(String) fetch,
) async {
  final out = Result();
  final scope = report.scope;
  final aggregates = <String, int?>{for (final key in fields) key: 0};
  for (final gap in report.missing) {
    out.defer('第 ${scope.ids.indexOf(gap.id) + 1} 店未覆盖');
  }
  final start = DateTime.parse('${scope.first}T00:00:00Z');
  final end = DateTime.parse('${scope.last}T00:00:00Z');
  final priorFirst = iso(
    start.subtract(Duration(days: end.difference(start).inDays + 1)),
  );
  final priorLast = iso(start.subtract(const Duration(days: 1)));
  for (final shop in report.shops) {
    final number = scope.ids.indexOf(shop.id) + 1;
    final prefix = '第 $number 店';
    final web = await fetch(shop.id);
    final stamp = web['sync']?['finished'] ?? web['stamp'];
    if (stamp == null ||
        stamp == '' ||
        stamp != shop.stamp ||
        web['sync']?['busy'] == true) {
      out.defer('$prefix 数据时点不可比或采集中');
      continue;
    }
    if (web['label'] != shop.label ||
        shop.priorFirst != priorFirst ||
        shop.priorLast != priorLast) {
      out.different++;
      out.defer('$prefix 店铺或期间不一致');
      continue;
    }
    // Check the v1 base scenes independently of optional insights and money.
    final ids = shop.cards.map((card) => card.id).toSet();
    final missing = [for (var id = 2; id <= 17; id++) if (!ids.contains(id)) id];
    if (missing.isNotEmpty) {
      out.missingCards += missing.length;
      out.details.add('$prefix 缺少基础判断编号 ${missing.join("、")}');
    }
    final rows = web['days'] as List;
    final daily = {for (final day in rows) day['day'] as String: day as Json};
    check(daily.length == rows.length);
    for (final key in fields) {
      final current = dailyTotal(daily, scope.first, scope.last, key);
      final prior = dailyTotal(daily, priorFirst, priorLast, key);
      out.compare(shop.current[key], current, '$prefix 本期${names[key]}');
      out.compare(shop.prior[key], prior, '$prefix 上期${names[key]}');
      final acc = aggregates[key];
      aggregates[key] = current == null || acc == null ? null : acc + current;
    }
  }
  if (out.changing == 0 && report.shops.length > 1) {
    for (final key in fields) {
      out.compare(report.total(key), aggregates[key], '多店本期${names[key]}');
    }
  }
  return out;
}

class Scopes {
  final _seen = <String, Set<String>>{};
  final _roles = <String, Set<String>>{};

  String observe(String group, Set<String> ids, String role) {
    if (_seen.entries.any(
      (e) => e.key != group && e.value.intersection(ids).isNotEmpty,
    )) {
      throw const DeskError('不同商家出现相同登记店铺，请确认分组。已停止本次核对。');
    }
    final previous = _seen[group];
    if (previous != null &&
        (ids.length != previous.length || !ids.containsAll(previous))) {
      throw const DeskError('同商家成员的登记店铺集合不同，请核实成员归属或绑定变化。');
    }
    _seen[group] = Set.of(ids);
    (_roles[group] ??= <String>{}).add(role);
    final available = _seen.values.where((s) => s.isNotEmpty).length;
    final multiple = _roles.values.any((s) => s.length > 1);
    return '${available >= 2 ? "不同商家可见登记店铺无交集" : "跨商家需两组非空店铺"}，'
        '${multiple ? "同商家不同角色的登记店铺一致" : "同商家不同角色待核"}';
  }
}

Future<Result> review(
  DeskConnection site,
  List<Shop> shops,
  DateTime now,
) async {
  final ids = shops.map((s) => s.id).toList();
  if (ids.isEmpty) return Result()..defer('无就绪店铺');
  if (ids.any(site.isSyncing)) return Result()..defer('有店铺正在采集，暂缓本轮对账');
  final api = DecisionApi(site.send, ids);
  final scope = Scope.recent(ids, now);
  final report = await api.load(scope);
  final result = await reconcile(report, (id) async {
    await Future<void>.delayed(const Duration(milliseconds: 400));
    return site.webSummary(id).timeout(const Duration(seconds: 30));
  });
  return result;
}
