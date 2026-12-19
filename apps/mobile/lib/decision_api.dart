import 'dart:async';

typedef Json = Map<String, dynamic>;
typedef Transport = Future<Json> Function(DeskRequest request);
typedef Shop = ({String id, String label});
typedef ModelRoutes = ({bool standard, bool deep});

class DeskRequest {
  final Uri uri;
  final Json? body;
  const DeskRequest(this.uri, [this.body]);
  String get method => body == null ? 'GET' : 'POST';
  Map<String, String> get headers => body == null
      ? const {}
      : const {'Content-Type': 'application/json', 'X-Dashboard': 'sync'};
}

String iso(DateTime d) => d.toIso8601String().substring(0, 10);
String brief(String d) => d.substring(5, 10).replaceAll('-', '.');

/// A missing zone cannot be recovered from the device's local time zone.
String? beijingTime(Object? value) {
  if (value is! String ||
      !RegExp(r'^\d{4}-\d\d-\d\d[T ](?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d+)?)?(?:[zZ]|[+-](?:(?:0\d|1[0-3]):?[0-5]\d|14:?00))$').hasMatch(value)) {
    return null;
  }
  final instant = DateTime.tryParse(value);
  final day = value.substring(0, 10);
  final date = DateTime.tryParse('${day}T00:00:00Z');
  if (instant == null || !instant.isUtc || date == null || iso(date) != day) {
    return null;
  }
  return instant.add(const Duration(hours: 8)).toString().substring(0, 16);
}

class Scope {
  final List<String> ids;
  final String first, last;
  late final String priorFirst, priorLast;
  Scope(List<String> shops, this.first, this.last)
    : ids = List.unmodifiable(shops) {
    if (ids.isEmpty ||
        ids.toSet().length != ids.length ||
        ids.any((s) => !RegExp(r'^[a-f0-9]{32}$').hasMatch(s))) {
      throw ArgumentError('店铺范围无效');
    }
    final start = DateTime.parse('${first}T00:00:00Z');
    final end = DateTime.parse('${last}T00:00:00Z');
    if (iso(start) != first ||
        iso(end) != last ||
        end.isBefore(start) ||
        end.difference(start).inDays >= 90)
      throw ArgumentError('日期范围无效');
    final days = end.difference(start).inDays + 1;
    priorFirst = iso(start.subtract(Duration(days: days)));
    priorLast = iso(start.subtract(const Duration(days: 1)));
  }

  factory Scope.recent(List<String> ids, DateTime now, {int days = 7}) {
    final cn = now.toUtc().add(const Duration(hours: 8));
    final midnight = DateTime.utc(cn.year, cn.month, cn.day);
    return Scope(
      ids,
      iso(midnight.subtract(Duration(days: days))),
      iso(midnight.subtract(const Duration(days: 1))),
    );
  }
  String get range =>
      first == last ? brief(first) : '${brief(first)} – ${brief(last)}';

  bool matches(Scope other) =>
      first == other.first &&
      last == other.last &&
      ids.length == other.ids.length &&
      ids.toSet().containsAll(other.ids);

  bool includesDay(Object? day) {
    if (day is! String || day.compareTo(first) < 0 || day.compareTo(last) > 0) {
      return false;
    }
    final parsed = DateTime.tryParse(day);
    return parsed != null && iso(parsed) == day;
  }
}

void check(bool ok) {
  if (!ok) throw const FormatException('经营数据格式或范围不匹配');
}

String money(int? cents, {bool delta = false}) {
  if (cents == null) return '待核';
  final digits = (cents.abs() ~/ 100).toString().replaceAllMapped(
    RegExp(r'(\d)(?=(\d{3})+$)'),
    (m) => '${m[1]},',
  );
  final sign = cents < 0 ? '−' : (delta && cents > 0 ? '+' : '');
  return '$sign¥$digits.${(cents.abs() % 100).toString().padLeft(2, '0')}';
}

class Finding {
  static const lastSupportedScene = 29;
  final String? shop;
  final String? evidenceHash;
  final Scope? scope;
  final Json? peer, competition;
  final String label;
  final int id;
  final String name,
      status,
      fact,
      action,
      checkText,
      basis,
      evidence,
      sample,
      target,
      query;
  final int? impact;
  final String owner, stop;
  final int priority;
  Finding(this.shop, this.label, Json data, {this.scope})
    : evidenceHash = data['evidenceHash'] as String?,
      peer = data['id'] == 26 ? data['peer'] as Json? : null,
      competition = data['id'] == 27 ? data['competition'] as Json? : null,
      owner = data['owner'] ?? '',
      stop = data['stop'] ?? '',
      priority = data['priority'] ?? 60,
      id = data['id'],
      name = data['name'],
      status = data['status'],
      fact = data['fact'],
      action = data['action'],
      checkText = data['check'],
      basis = data['basis'],
      evidence = data['evidence'] ?? '',
      sample = data['sample'] ?? '',
      target = data['target'],
      query = data['query'] ?? '',
      impact = data['impact'] {
    check(shop == null ? id == 1 : (id >= 2 && id <= lastSupportedScene));
    check(const ['待核', '关注', '增长', '稳定', '样本不足'].contains(status));
  }

  bool get supportsOrderChecks => const {11, 14, 17}.contains(id);

  bool matches(String text) {
    if ('$name$label$fact$query'.contains(text)) return true;
    if (supportsOrderChecks && '逐单对账逐单核验订单号回款差额待回款'.contains(text)) return true;
    if (id == 26 && '同行同层访客数浏览量成交转化率'.contains(text)) return true;
    if (id == 11 &&
        ('售后退款对账退券运费补偿申诉补回退款分类营销补贴平台补贴优惠券'.contains(text) ||
            AfterSaleTable.categories.any((name) => name.contains(text)))) {
      return true;
    }
    if (id != 27) return false;
    if ('竞品机会商品${competition?['keyword'] ?? ''}'.contains(text)) return true;
    final rows = competition?['rows'];
    return rows is List &&
        rows.whereType<Json>().any(
          (r) => r['title'] is String && (r['title'] as String).contains(text),
        );
  }
}

class ShopReport {
  final String id, label, priorFirst, priorLast;
  final bool homeReady, priorReady;
  final String? stamp;
  final List<Finding> cards;
  final Json? book;
  final Map<String, int?> current, prior;
  static Map<String, int?> metrics(Json row) => {
    for (final key in ['income', 'gmv', 'profit']) key: row[key] as int?,
  };
  ShopReport(Json row, Scope scope)
    : id = row['id'],
      homeReady = row['home'] is Json && row['home']['version'] == 1 && row['home']['current'] == true,
      priorReady = row['home'] is Json && row['home']['version'] == 1 && row['home']['prior'] == true,
      label = row['label'],
      stamp = row['stamp'],
      priorFirst = row['priorFirst'],
      priorLast = row['priorLast'],
      current = metrics(row['totals']['current']),
      prior = metrics(row['totals']['prior']),
      book = row['book'] as Json?,
      cards = [
        for (final c in row['cards'])
          Finding(row['id'], row['label'], c, scope: scope),
        // New optional v1 insights must not prevent reconciliation on old clients.
        for (final c in row['insights'] ?? const [])
          if ((c['id'] as int) <= Finding.lastSupportedScene)
            Finding(row['id'], row['label'], c, scope: scope),
      ] {
    check(
      scope.ids.contains(id) &&
          row['first'] == scope.first &&
          row['last'] == scope.last &&
          priorFirst == scope.priorFirst &&
          priorLast == scope.priorLast,
    );
    check(cards.map((c) => c.id).toSet().length == cards.length);
  }
}

typedef Gap = ({String id, String label, String reason});

class Report {
  final Scope scope;
  final List<ShopReport> shops;
  final List<Gap> missing;
  final Finding comparison;
  final String asOf;
  Report(this.scope, Json data)
    : shops = [for (final s in data['shops']) ShopReport(s, scope)],
      missing = [
        for (final s in data['missing'])
          (
            id: s['id'] as String,
            label: s['label'] as String,
            reason: s['reason'] as String,
          ),
      ],
      asOf = data['asOf'],
      comparison = Finding(null, '多店对比', data['comparison']) {
    final returned = [...shops.map((s) => s.id), ...missing.map((s) => s.id)];
    check(
      data['version'] == 1 &&
          data['selected'] == scope.ids.length &&
          data['covered'] == shops.length,
    );
    check(
      returned.length == scope.ids.length &&
          returned.toSet().containsAll(scope.ids),
    );
  }

  // Only aggregate server-provided integers for a complete cohort.
  int? total(String key, {bool prior = false}) {
    if (missing.isNotEmpty || shops.isEmpty) return null;
    var sum = 0;
    for (final s in shops) {
      final n = (prior ? s.prior : s.current)[key];
      if (n == null) return null;
      sum += n;
    }
    return sum;
  }

  int? get profitDelta {
    final a = total('profit'), b = total('profit', prior: true);
    return a == null || b == null ? null : a - b;
  }

  // Stay within the Web client's exact integer range even when two shops
  // have very large profits with opposite signs.
  bool _published({required bool prior}) {
    if (missing.isNotEmpty || shops.isEmpty) return false;
    const limit = 9007199254740991;
    final totals = <String, int>{};
    for (final s in shops) {
      if (!(prior ? s.priorReady : s.homeReady)) return false;
      for (final e in (prior ? s.prior : s.current).entries) {
        final v = e.value;
        if (v == null || v < -limit || v > limit) return false;
        final subtotal = (totals[e.key] ?? 0) + v.abs();
        if (subtotal > limit) return false;
        totals[e.key] = subtotal;
      }
    }
    return true;
  }

  bool get homeReady => _published(prior: false);
  bool get homeComparable => homeReady && _published(prior: true);

  List<Finding> get all => [comparison, for (final s in shops) ...s.cards];
  // Preserve the Web workbench's stable ordering, including equal-impact shops.
  // tool/check_web.dart compares these picks with work/decisions.js.
  List<Finding> _ordered({required bool home}) {
    const rank = ['待核', '关注', '增长', '稳定', '样本不足'];
    const causes = [12, 10, 11, 17, 5, 2, 7, 9];
    int weight(int id) {
      final index = causes.indexOf(id);
      return index < 0 ? causes.length : index;
    }

    final indexed = all.indexed.toList();
    indexed.sort((left, right) {
      final a = left.$2, b = right.$2;
      if (a.priority != b.priority) return a.priority.compareTo(b.priority);
      final r = rank.indexOf(a.status).compareTo(rank.indexOf(b.status));
      if (r != 0) return r;
      if (home) {
        final category = weight(a.id).compareTo(weight(b.id));
        if (category != 0) return category;
      }
      final amount = (b.impact?.abs() ?? 0).compareTo(a.impact?.abs() ?? 0);
      if (amount != 0) return amount;
      return a.id == b.id ? left.$1.compareTo(right.$1) : a.id.compareTo(b.id);
    });
    return indexed.map((pair) => pair.$2).toList();
  }

  List<Finding> get ranked => _ordered(home: false);

  List<Finding> get priorities => _priorities(overview: false);
  List<Finding> get homePicks =>
      homeComparable ? _priorities(overview: true) : const [];

  List<Finding> _priorities({required bool overview}) {
    final seen = <Object>{};
    return _ordered(home: true)
        .where((c) {
          if (c.status == '稳定' || c.status == '样本不足' || c.priority >= 100)
            return false;
          if (overview && (c.id == 17 || c.status == '待核' ||
              RegExp('待核|待补|缺成本').hasMatch(
                  '${c.fact}${c.action}${c.sample}${c.evidence}'))) return false;
          if (c.status == '待核') {
            if ([4, 12, 13].contains(c.id)) return seen.add('cost');
            if ([9, 10].contains(c.id)) return seen.add('ads');
          }
          return seen.add(c.id);
        })
        .take(3)
        .toList();
  }
}

typedef Source = ({
  String? shop,
  int scene,
  bool supplemental,
  String title,
  String target,
  String query,
  String? evidenceHash,
});

class Answer {
  final String text, provider, mode, first, last, warning, legend;
  final bool notice;
  final Json? context;
  late final Scope evidenceScope;
  final List<Source> sources;
  Answer(Scope scope, Json data)
    : text = data['answer'],
      provider = data['provider'],
      notice = data['kind'] == 'notice',
      warning = data['warning'] ?? '',
      legend = data['legend'] ?? '',
      mode = data['mode'],
      context = data['context'] as Json?,
      first = data['first'],
      last = data['last'],
      sources = [
        for (final s in data['sources'])
          (
            shop: s['shop'] as String?,
            scene: (s['detailScene'] ?? s['scene']) as int,
            supplemental: s['supplemental'] as bool? ?? false,
            title: s['title'] as String,
            target: s['target'] as String,
            query: s['query'] as String? ?? '',
            evidenceHash: s['evidenceHash'] as String?,
          ),
      ] {
    check(
      data['version'] == 1 &&
          ((provider == 'local' && (notice || data['kind'] == null)) ||
              (provider == 'deepseek' &&
                  (data['kind'] == 'answer' || data['kind'] == null))),
    );
    check(['standard', 'deep', 'auto'].contains(mode));
    for (final s in sources) {
      check(
        s.shop == null
            ? s.scene == 1
            : scope.ids.contains(s.shop) &&
                s.scene >= 2 &&
                s.scene <= Finding.lastSupportedScene,
      );
    }
    check(
      iso(DateTime.parse(first)) == first &&
          iso(DateTime.parse(last)) == last &&
          first.compareTo(last) <= 0,
    );
    var active = scope.ids;
    if (context case final previous?) {
      final shops = previous['shops'];
      check(
        shops is List &&
            shops.isNotEmpty &&
            shops.toSet().length == shops.length &&
            shops.every(scope.ids.contains) &&
            previous['selector'] is String &&
            previous['from'] == first &&
            previous['to'] == last,
      );
      active = List<String>.from(shops);
    }
    evidenceScope = Scope(active, first, last);
  }
  Finding? resolve(Report report, Source source) {
    if (source.supplemental) return null;
    if (first != report.scope.first || last != report.scope.last) return null;
    // A comparison has no individual shop ID. Its whole cohort must match
    // even on an older v1 server without evidence hashes.
    if (source.shop == null
        ? !evidenceScope.matches(report.scope)
        : !evidenceScope.ids.contains(source.shop)) return null;
    return report.all
        .where(
          (f) =>
              f.id == source.scene &&
              f.shop == source.shop &&
              f.target == source.target &&
              f.query == source.query &&
              f.evidenceHash == source.evidenceHash,
        )
        .firstOrNull;
  }
}

// The gateway returns the full shop table. Keep the requested columns and
// business days only, regardless of display order or optional extra columns.
Iterable<Json> _scopedRows(Json raw, String names, Scope scope) sync* {
  final fields = (raw['fields'] as List).cast<String>();
  final columns = names.split(' ');
  final indices = {for (final (index, name) in fields.indexed) name: index};
  check(indices.length == fields.length && columns.every(indices.containsKey));
  for (final row in (raw['rows'] as List).cast<List>()) {
    check(row.length == fields.length);
    final day = row[indices[columns.first]!] as String;
    if (!scope.includesDay(day)) continue;
    final data = <String, dynamic>{};
    for (final field in columns) {
      final value = row[indices[field]!];
      if (field.endsWith('¥')) {
        check(value == null || value is int);
      } else if (const {'退款笔数', '退款订单数', '成功退款笔数'}.contains(field)) {
        check(value == null || (value is int && value >= 0));
      } else {
        check(value == null || value is String);
      }
      data[field] = value;
    }
    yield data;
  }
}

enum AfterSaleTable {
  stages('refundstages', '退款分类', '退款成功日 退款分类 退款笔数 退款订单数 售后金额¥ 已核本金¥ 退券扣账¥ 核验'),
  marketing(
    'marketing',
    '营销补贴',
    '日期 订单平台优惠¥ 优惠券入账¥ 退款退券¥ 券净额¥ 平台补贴汇入¥ 平台补贴退回¥ 平台补贴净额¥ 订单核验 资金核验',
  );

  final String path, title, _columns;
  const AfterSaleTable(this.path, this.title, this._columns);
  static const categories = [
    '合计',
    '未发货退款',
    '已发货全额退款',
    '已发货部分退款',
    '已收货全额退款',
    '已收货部分退款',
    '待核',
  ];

  // Project by column name. Never infer a missing amount or sum order counts
  // across categories, since one order can have several successful claims.
  Map<String, List<Json>> _read(Json raw, Scope scope) {
    final result = <String, List<Json>>{};
    for (final data in _scopedRows(raw, _columns, scope)) {
      final day = data[this == stages ? '退款成功日' : '日期'] as String;
      final daily = result.putIfAbsent(day, () => []);
      check(
        this == stages
            ? categories.contains(data['退款分类']) &&
                  !daily.any((item) => item['退款分类'] == data['退款分类'])
            : daily.isEmpty,
      );
      daily.add(data);
    }
    if (this == stages) {
      for (final daily in result.values) {
        check(daily.length == categories.length);
        daily.sort(
          (a, b) => categories
              .indexOf(a['退款分类'])
              .compareTo(categories.indexOf(b['退款分类'])),
        );
      }
    }
    return result;
  }
}

class DecisionApi {
  final Transport send;
  final Set<String> _allowed;
  DecisionApi(this.send, Iterable<String> authorizedIds)
    : _allowed = Set.unmodifiable(authorizedIds);

  // Observe the transport before individual requests apply their deadlines.
  // The same permission set is retained, with no callback on a shared client.
  DecisionApi observingErrors(void Function(Object) observe) =>
      DecisionApi((request) async {
        try {
          return await send(request);
        } catch (error) {
          observe(error);
          rethrow;
        }
      }, _allowed);

  void _authorize(Scope scope) {
    if (!_allowed.containsAll(scope.ids)) throw StateError('请重新选择有权限的店铺');
  }

  static const orderStatuses = ['有差异', '待核', '待回款', '已核对'];
  static const _orderColumns =
      '核对日 订单号 核验状态 差异原因 成交日 买家实付¥ 订单回款¥ 回款差额¥ 平台优惠¥ 券入账¥ 券差额¥ '
      '订单实收¥ 成功退款笔数 对照本金¥ 退款扣账¥ 本金差额¥ 应退券¥ 退券扣账¥ 退券差额¥ 补贴汇入¥ '
      '补贴退回¥ 平台补贴净额¥ 售后编号 对账编号 核对建议';

  Future<List<Json>> orderChecks(Finding card) async {
    final scope = _detailScope(card, orders: true);
    final raw = await send(
      DeskRequest(Uri(path: '/shop/${card.shop}/desk/orderchecks')),
    ).timeout(const Duration(seconds: 30));
    final result = _scopedRows(raw, _orderColumns, scope).toList();
    final seen = <String>{};
    for (final row in result) {
      final sn = row['订单号'];
      check(sn is String && sn.trim().isNotEmpty && seen.add(sn.trim()));
      check(orderStatuses.contains(row['核验状态']));
    }
    return result;
  }

  Scope _detailScope(Finding card, {bool orders = false}) {
    final shop = card.shop, scope = card.scope;
    if ((orders ? !card.supportsOrderChecks : card.id != 11) ||
        scope == null ||
        !scope.ids.contains(shop) ||
        !_allowed.contains(shop)) {
      throw StateError('请选择有权限的店铺及对账场景');
    }
    return scope;
  }

  Future<Map<String, List<Json>>> afterSaleStats(
    Finding card,
    AfterSaleTable table,
  ) async {
    final scope = _detailScope(card);
    final raw = await send(
      DeskRequest(Uri(path: '/shop/${card.shop}/desk/${table.path}')),
    ).timeout(const Duration(seconds: 30));
    return table._read(raw, scope);
  }

  // Read the same reconciled values as the Web workbench. Retain only the
  // selected card's shop and dates, including cards opened from AI citations.
  Future<List<Json>> refundDetails(
    Finding card, {
    bool exceptions = false,
  }) async {
    final scope = _detailScope(card);
    final shop = card.shop;
    final section = exceptions ? 'exceptions' : 'summary';
    final raw = await send(DeskRequest(Uri(path: '/shop/$shop/desk/$section')))
        .timeout(const Duration(seconds: 30));
    final selected = <Json>[];
    if (exceptions) {
      // The refund review report can contain multiple claims on one order.
      final rows = raw['rows'];
      if (rows is! List) throw const FormatException();
      for (final row in rows) {
        if (row is! List || row.length < 9 || row[0] is! String) {
          throw const FormatException();
        }
        if (!scope.includesDay(row[0])) continue;
        check([3,4,5].every((i) => row[i] == null || row[i] is int));
        check([1,2,6,7,8].every((i) => row[i] == null || row[i] is String));
        selected.add({
          'day': row[0],
          'order': row[1],
          'claim': row[2],
          'amount': row[3] as int?,
          'debited': row[4] as int?,
          'provisional': row[5] as int?,
          'booking': row[6],
          'bill': row[7],
          'note': row[8],
        });
      }
    } else {
      check(raw['label'] == card.label);
      final seen = <String>{};
      final days = raw['days'];
      if (days is! List) throw const FormatException();
      for (final day in days) {
        if (day is! Json || day['day'] is! String) throw const FormatException();
        if (!scope.includesDay(day['day'])) continue;
        check(seen.add(day['day']));
        check(day['refundBasis'] == null || day['refundBasis'] is String);
        int? amount(String key) {
          final value = day[key];
          if (value != null && value is! int) throw const FormatException();
          return value as int?;
        }
        selected.add({
          'day': day['day'],
          'refundBasis': day['refundBasis'] as String?,
          for (final key in const [
            'reportedRefund',
            'detailRefund',
            'refundOrders',
            'refundCases',
            'refund',
            'debited',
            'refundCoupon',
            'refundPending',
            'unallocatedCouponCases',
            'refundUnallocated',
            'cashRefund',
            'cashRefundCoupon',
            'orderCouponCash',
            'serviceDebit',
            'shippingCompensation',
            'cashback',
          ])
            key: amount(key),
        });
      }
    }
    selected.sort((a, b) => (b['day'] as String).compareTo(a['day']));
    return selected;
  }

  Future<Report> load(Scope scope) async {
    _authorize(scope);
    final uri = Uri(
      path: '/desk/v1/decisions',
      queryParameters: {
        'shop': scope.ids,
        'from': scope.first,
        'to': scope.last,
      },
    );
    return Report(
      scope,
      await send(DeskRequest(uri)).timeout(const Duration(seconds: 60)),
    );
  }

  Future<void> record(ShopReport shop, Json fields) async {
    if (!_allowed.contains(shop.id) || shop.book == null) {
      throw StateError('请重新选择店铺');
    }
    final data = await send(
      DeskRequest(Uri(path: '/desk/v1/action'), {
        ...fields,
        'shop': shop.id,
        'revision': shop.book!['revision'],
        'mall': shop.book!['mall'],
      }),
    ).timeout(const Duration(seconds: 30));
    check(data['revision'] == shop.book!['revision'] + 1);
  }

  Future<ModelRoutes> modelRoutes() async {
    final data = await send(DeskRequest(Uri(path: '/desk/v1/assistant')))
        .timeout(const Duration(seconds: 10));
    check(data['version'] == 1);
    check(data['standard'] is bool && data['deep'] is bool);
    return (standard: data['standard'] as bool, deep: data['deep'] as bool);
  }

  Future<ModelRoutes> capabilities() => modelRoutes();

  Future<Answer> ask(
    Scope scope,
    String question,
    String mode, {
    String? previous,
    Json? context,
  }) async {
    _authorize(scope);
    final q = question.trim();
    if (q.isEmpty ||
        q.runes.length > 500 ||
        (previous?.runes.length ?? 0) > 500 ||
        !['auto', 'standard', 'deep'].contains(mode)) {
      throw ArgumentError('问题或回答模式无效');
    }
    final request = DeskRequest(Uri(path: '/desk/v1/assistant'), {
      'shops': scope.ids,
      'from': scope.first,
      'to': scope.last,
      'question': q,
      'mode': mode,
      if (previous != null) 'previous': previous,
      if (previous != null && context != null) 'context': context,
    });
    return Answer(
      scope,
      await send(request).timeout(const Duration(seconds: 90)),
    );
  }
}
