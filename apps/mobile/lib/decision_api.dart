import 'dart:async';

typedef Json = Map<String, dynamic>;
typedef Transport = Future<Json> Function(DeskRequest request);
typedef Shop = ({String id, String label});
typedef ModelRoutes = ({bool standard, bool deep, String deepProvider, bool deepBackup});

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

class Scope {
  final List<String> ids;
  final String first, last;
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

  bool matches(String text) {
    if ('$name$label$fact$query'.contains(text)) return true;
    if (id == 26 && '同行同层访客数浏览量成交转化率'.contains(text)) return true;
    if (id == 11 && '售后退款对账退券运费补偿申诉补回'.contains(text)) return true;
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
  final String? stamp;
  final List<Finding> cards;
  final Json? book;
  final Map<String, int?> current, prior;
  static Map<String, int?> metrics(Json row) => {
    for (final key in ['income', 'gmv', 'profit']) key: row[key] as int?,
  };
  ShopReport(Json row, Scope scope)
    : id = row['id'],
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
          row['last'] == scope.last,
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

  List<Finding> get priorities {
    final seen = <Object>{};
    return _ordered(home: true)
        .where((c) {
          if (c.status == '稳定' || c.status == '样本不足' || c.priority >= 100)
            return false;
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
  String title,
  String target,
  String query,
  String? evidenceHash,
});

class Answer {
  final String text, provider, model, mode, reason, first, last;
  final Json? context;
  final List<Source> sources;
  Answer(Scope scope, Json data)
    : text = data['answer'],
      provider = data['provider'],
      model = data['model'],
      mode = data['mode'],
      reason = data['reason'] ?? '',
      context = data['context'] as Json?,
      first = data['first'],
      last = data['last'],
      sources = [
        for (final s in data['sources'])
          (
            shop: s['shop'] as String?,
            scene: (s['detailScene'] ?? s['scene']) as int,
            title: s['title'] as String,
            target: s['target'] as String,
            query: s['query'] as String? ?? '',
            evidenceHash: s['evidenceHash'] as String?,
          ),
      ] {
    check(
      data['version'] == 1 &&
          ['local', 'deepseek', 'openai'].contains(provider),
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
    }
  }
  Finding? resolve(Report report, Source source) {
    if (first != report.scope.first || last != report.scope.last) return null;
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

class DecisionApi {
  final Transport send;
  final Set<String> _allowed;
  DecisionApi(this.send, Iterable<String> authorizedIds)
    : _allowed = Set.unmodifiable(authorizedIds);

  void _authorize(Scope scope) {
    if (!_allowed.containsAll(scope.ids)) throw StateError('请重新选择有权限的店铺');
  }

  // Read the same reconciled values as the Web workbench. Retain only the
  // selected card's shop and dates, including cards opened from AI citations.
  Future<List<Json>> refundDetails(
    Finding card, {
    bool exceptions = false,
  }) async {
    final shop = card.shop, scope = card.scope;
    if (card.id != 11 ||
        scope == null ||
        !scope.ids.contains(shop) ||
        !_allowed.contains(shop)) {
      throw StateError('请选择有权限的店铺及退款场景');
    }
    final section = exceptions ? 'exceptions' : 'summary';
    final raw = await send(DeskRequest(Uri(path: '/shop/$shop/desk/$section')))
        .timeout(const Duration(seconds: 30));
    bool within(dynamic d) =>
        d is String &&
        d.compareTo(scope.first) >= 0 &&
        d.compareTo(scope.last) <= 0 &&
        DateTime.tryParse(d) != null &&
        iso(DateTime.parse(d)) == d;
    final selected = <Json>[];
    if (exceptions) {
      // The refund review report can contain multiple claims on one order.
      for (final row in raw['rows'] as List) {
        check(row is List && row.length >= 9);
        if (!within(row[0])) continue;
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
      for (final day in (raw['days'] as List).cast<Json>()) {
        if (!within(day['day'])) continue;
        check(seen.add(day['day']));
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
            key: day[key] as int?,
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
    // Older v1 servers offered OpenAI as the only remote deep route.
    final provider = data['deepProvider'] ?? 'openai';
    check(const ['openai', 'deepseek', 'local'].contains(provider));
    return (
      standard: data['standard'] == true,
      deep: data['deep'] == true,
      deepProvider: provider as String,
      deepBackup: data['deepFallback'] == 'deepseek',
    );
  }

  Future<({bool standard, bool deep})> capabilities() async {
    final routes = await modelRoutes();
    return (standard: routes.standard, deep: routes.deep);
  }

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
