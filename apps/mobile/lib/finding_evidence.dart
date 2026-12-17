import 'package:material_ui/material_ui.dart';

import 'decision_api.dart';
import 'desk_connection.dart';
import 'order_checks.dart';
import 'style.dart';

/// In the decision sheet, keep the source and its exact period next to the
/// recommendation. Refund reports are fetched only after an explicit tap.
class FindingEvidence extends StatefulWidget {
  final Finding card;
  final DecisionApi? api;
  final ValueChanged<String>? onExpired;
  const FindingEvidence({
    super.key,
    required this.card,
    this.api,
    this.onExpired,
  });

  @override
  State<FindingEvidence> createState() => _FindingEvidenceState();
}

class _FindingEvidenceState extends State<FindingEvidence> {
  String? selected;
  int limit = 5;
  bool busy = false;
  bool hidden = false;
  bool ordersOpen = false;
  String? error;
  List<Json>? days, exceptions;
  final statistics = <AfterSaleTable, Map<String, List<Json>>>{};
  final loading = <AfterSaleTable>{};
  final errors = <AfterSaleTable, String>{};

  @override
  void didUpdateWidget(FindingEvidence oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.card == widget.card && oldWidget.api == widget.api) return;
    selected = null;
    ordersOpen = false;
    limit = 5;
    days = exceptions = null;
    busy = false;
    error = null;
    statistics.clear();
    loading.clear();
    errors.clear();
  }

  Future<void> loadStats(AfterSaleTable table) async {
    final api = widget.api, card = widget.card;
    final onExpired = widget.onExpired;
    if (api == null ||
        loading.contains(table) ||
        statistics.containsKey(table)) {
      return;
    }
    bool current() => mounted && widget.api == api && widget.card == card;
    setState(() {
      loading.add(table);
      errors.remove(table);
    });
    try {
      final values = await api.afterSaleStats(card, table);
      if (current()) statistics[table] = values;
    } catch (e) {
      if (e is DeskError && e.signedOut) onExpired?.call(e.message);
      if (!current()) return;
      errors[table] = e is DeskError
          ? e.message
          : '暂时无法读取${table.title}，原有对账明细仍可查看。';
    } finally {
      if (current()) setState(() => loading.remove(table));
    }
  }

  Future<void> load({bool review = false}) async {
    final api = widget.api, card = widget.card;
    final onExpired = widget.onExpired;
    if (api == null || busy) return;
    bool current() => mounted && widget.api == api && widget.card == card;
    setState(() {
      busy = true;
      error = null;
    });
    try {
      final rows = await api.refundDetails(card, exceptions: review);
      if (!current()) return;
      if (review) {
        exceptions = rows;
      } else {
        days = rows;
      }
    } catch (e) {
      if (e is DeskError && e.signedOut) onExpired?.call(e.message);
      if (!current()) return;
      error = e is DeskError ? e.message : '暂时无法读取对账明细，请稍后重试';
    } finally {
      if (current()) setState(() => busy = false);
    }
  }

  Widget hint(String text, {bool warning = false}) => Padding(
    padding: const EdgeInsets.symmetric(vertical: 5),
    child: Text(text, style: type(13, color: warning ? amber : muted)),
  );

  Widget heading(String title) => Padding(
    padding: const EdgeInsets.only(top: 14, bottom: 5),
    child: Text(
      title,
      style: type(14, color: pine, weight: FontWeight.bold),
    ),
  );

  Widget pair(String name, String value) => Padding(
    padding: const EdgeInsets.symmetric(vertical: 4),
    child: Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Expanded(
          child: Text(name, style: type(13, color: muted)),
        ),
        const SizedBox(width: 8),
        Expanded(
          child: Text(value, textAlign: TextAlign.end, style: type(14)),
        ),
      ],
    ),
  );

  Widget dropdown(List<String> dates) => DropdownButton<String>(
    value: selected ?? dates.first,
    isExpanded: true,
    items: [
      for (final day in dates) DropdownMenuItem(value: day, child: Text(day)),
    ],
    onChanged: (value) => setState(() {
      selected = value;
      limit = 5;
    }),
  );

  Widget checked(Object? value) {
    final instant = DateTime.tryParse('$value');
    if (instant == null) return const SizedBox.shrink();
    final cn = instant.isUtc ? instant.add(const Duration(hours: 8)) : instant;
    return hint('采集时间 ${cn.toString().substring(0, 16)} · 北京时间');
  }

  Widget more(int count) => TextButton(
    onPressed: () => setState(() => limit += 10),
    child: Text('查看更多（还有 ${count - limit} 条）'),
  );

  List<Json> rows(Json data) => data['rows'] is List
      ? (data['rows'] as List).whereType<Json>().toList()
      : [];

  List<Widget> peer(Json data) {
    final scope = widget.card.scope;
    final byDate = <String, Map<String, Json>>{};
    for (final row in rows(data)) {
      final day = row['day'], metric = row['metric'];
      if (day is! String || metric is! String) continue;
      if (scope != null &&
          (day.compareTo(scope.first) < 0 || day.compareTo(scope.last) > 0))
        continue;
      (byDate[day] ??= {})[metric] = row;
    }
    if (byDate.isEmpty) return [hint('选期内暂未发布同层数据，店铺同步时会自动复查。')];
    final dates = byDate.keys.toList()..sort((a, b) => b.compareTo(a));
    final current = byDate[selected ?? dates.first]!;
    const metrics = {'cfmUvRto': '成交转化率', 'uv': '访客数', 'pv': '浏览量'};
    const reasons = {
      'zero_uv': '本店访客为零，成交转化率不适用',
      'invalid_ratio': '转化率超出有效范围，暂不比较',
      'missing_uv': '本店访客数待核',
      'missing_ratio': '本店成交转化率待核',
    };
    String value(String metric, String key) {
      final row = current[metric];
      if (key == 'own' && row?['reason'] == 'zero_uv') return '不适用';
      final v = row?[key];
      if (v is! num || !v.isFinite || v < 0) return '待核';
      if (metric == 'cfmUvRto') {
        return v <= 1 ? '${(v * 100).toStringAsFixed(2)}%' : '待核';
      }
      return v.toString();
    }

    final ratio = current['cfmUvRto'];
    final reason = reasons[ratio?['reason']];
    return [
      hint(
        '全店成交转化可比 ${data['comparableDays'] ?? '—'}/${data['selectedDays'] ?? '—'} 天，按经营日查看。',
      ),
      dropdown(dates),
      for (final metric in metrics.entries) ...[
        heading(metric.value),
        pair('本店', value(metric.key, 'own')),
        pair('同层均值', value(metric.key, 'mean')),
        pair('同层优秀值', value(metric.key, 'excellent')),
        if (metric.key == 'cfmUvRto' && reason != null)
          hint(reason, warning: true),
      ],
      checked(
        ratio?['checked'] ?? current.values.first['checked'] ?? data['checked'],
      ),
    ];
  }

  List<Widget> competition(Json data) {
    final source = rows(data);
    final products = [
      ...source.where((r) => r['related'] == true),
      ...source.where((r) => r['related'] != true),
    ];
    final keyword = data['keyword'];
    return [
      if (data['outsidePeriod'] == true)
        hint('快照在所选日期之外，仅供历史参考。', warning: true),
      if (data['state'] == 'unavailable')
        hint('最新采集暂不可用，已有快照将继续保留。', warning: true),
      if (products.isEmpty)
        hint('暂无机会商品快照，系统会随店铺同步再次检查。')
      else ...[
        heading('快照日期 ${data['day'] ?? '待核'}'),
        if (keyword is String && keyword.isNotEmpty) hint('搜索词 · $keyword'),
        hint(
          '标题相关 ${data['relatedCount'] ?? '—'}/${products.length} 条。仅供找款，展示价不能当作成交价或到手价，热度不能换算成销量。',
        ),
        for (final r in products.take(limit)) ...[
          const Divider(color: line),
          Text(
            '${r['title'] ?? '名称待核'}',
            style: type(15, weight: FontWeight.bold),
          ),
          pair(
            '平台展示价',
            r['cents'] is int && r['cents'] > 0 ? money(r['cents']) : '待核',
          ),
          pair('平台热度', '${r['heat'] ?? '待核'}'),
          hint(r['related'] == true ? '标题相关 · 规格待核' : '标题未命中 · 不参与价格参考'),
        ],
        if (products.length > limit) more(products.length),
        checked(data['checked']),
      ],
    ];
  }

  String amount(int? cents) => hidden && cents != null ? '••••' : money(cents);

  Widget refundCounts(Json item) {
    final cases = item['退款笔数'], orders = item['退款订单数'];
    final counts = [
      cases == null ? '笔数待核' : '$cases 笔',
      orders == null ? '单数待核' : '$orders 单',
    ].join(' / ');
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          '$counts · ${amount(item['售后金额¥'])}',
          style: type(13, color: muted),
        ),
        if (item['核验'] != '已核') hint(item['核验'] ?? '待核', warning: true),
      ],
    );
  }

  Widget dailyTable(AfterSaleTable table, String day) {
    final daily = statistics[table]?[day];
    return ExpansionTile(
      key: ValueKey(table),
      tilePadding: EdgeInsets.zero,
      title: Text(
        table.title,
        style: type(15, color: pine, weight: FontWeight.bold),
      ),
      onExpansionChanged: (open) {
        if (open) loadStats(table);
      },
      expandedCrossAxisAlignment: CrossAxisAlignment.start,
      children: [
        if (loading.contains(table))
          const LinearProgressIndicator()
        else if (errors[table] case final message?) ...[
          hint(message, warning: true),
          TextButton(
            onPressed: () => loadStats(table),
            child: const Text('重新读取'),
          ),
        ] else if (daily == null)
          hint('$day 暂无${table.title}数据，待核。', warning: true)
        else if (table == AfterSaleTable.stages) ...[
          hint('$day · 以退款成功时的发货和确认收货记录分类。全额或部分按同单截至该笔的累计已核本金与买家实付比较。'),
          hint('同一订单可能有多笔退款并跨类，订单数请看合计。'),
          for (final item in daily)
            ExpansionTile(
              key: ValueKey((day, item['退款分类'])),
              tilePadding: EdgeInsets.zero,
              initiallyExpanded: item['退款分类'] == '合计',
              title: Text(
                item['退款分类'],
                style: type(14, weight: FontWeight.bold),
              ),
              subtitle: refundCounts(item),
              children: [
                for (final name in ['售后金额', '已核本金', '退券扣账'])
                  pair(name, amount(item['$name¥'])),
                if (item['核验'] == '已核') pair('核验', '已核'),
              ],
            ),
        ] else ...[
          hint('$day · 订单优惠按成交日统计，优惠券和平台补贴按资金发生日统计。三项分列，已核金额无需再加到利润。'),
          pair('订单平台优惠', amount(daily.single['订单平台优惠¥'])),
          pair('订单核验', daily.single['订单核验'] ?? '待核'),
          const Divider(color: line),
          for (final name in ['优惠券入账', '退款退券', '券净额'])
            pair(name, amount(daily.single['$name¥'])),
          const Divider(color: line),
          for (final name in ['平台补贴汇入', '平台补贴退回', '平台补贴净额'])
            pair(name, amount(daily.single['$name¥'])),
          pair('资金核验', daily.single['资金核验'] ?? '待核'),
        ],
      ],
    );
  }

  List<Widget> refundDays(List<Json> source) {
    if (source.isEmpty) return [hint('所选日期暂无可核对的售后日报。')];
    final row = source.firstWhere(
      (r) => r['day'] == (selected ?? source.first['day']),
    );
    final cases = exceptions?.where((r) => r['day'] == row['day']).toList();
    return [
      Row(
        children: [
          Expanded(
            child: dropdown([for (final r in source) r['day'] as String]),
          ),
          IconButton(
            tooltip: hidden ? '显示金额' : '隐藏金额',
            icon: Icon(
              hidden
                  ? Icons.visibility_outlined
                  : Icons.visibility_off_outlined,
            ),
            onPressed: () => setState(() => hidden = !hidden),
          ),
        ],
      ),
      dailyTable(AfterSaleTable.stages, row['day']),
      dailyTable(AfterSaleTable.marketing, row['day']),
      heading('按退款完成日'),
      pair('平台日报成功退款', amount(row['reportedRefund'])),
      pair('已采售后成功金额', amount(row['detailRefund'])),
      pair(
        '退款订单 / 售后笔数',
        '${row['refundOrders'] ?? '—'} 单 / ${row['refundCases'] ?? '—'} 笔',
      ),
      pair('商家已核退款本金', amount(row['debited'])),
      pair('关联退券', amount(row['refundCoupon'])),
      pair('计入利润的退款', amount(row['refund'])),
      pair('待匹配扣账', '${row['refundPending'] ?? '待核'}'),
      pair('流水号未分配', '${row['refundUnallocated'] ?? '待核'}'),
      if ((row['unallocatedCouponCases'] ?? 0) > 0)
        hint('有 ${row['unallocatedCouponCases']} 笔售后涉及整单退券。订单已扣一次，单笔金额未分配。'),
      heading('按资金发生日'),
      pair('退款本金支出', amount(row['cashRefund'])),
      pair('退券支出', amount(row['cashRefundCoupon'])),
      pair('其中整单退券', amount(row['orderCouponCash'])),
      pair('售后补偿', amount(row['serviceDebit'])),
      pair('其中运费补偿', amount(row['shippingCompensation'])),
      pair('申诉补回收入', amount(row['cashback'])),
      hint('扣账可能晚于退款。两组数据按不同日期归集，不能直接相减。申诉补回仅冲抵店铺其他扣款。'),
      if (cases == null && !busy)
        OutlinedButton(
          onPressed: () => load(review: true),
          child: const Text('查看当日退款复核'),
        ),
      if (cases != null) ...[
        heading('当日退款复核 · ${cases.length} 笔'),
        if (cases.isEmpty) hint('当日未返回异常记录，数据缺项仍需核对。'),
        for (final r in cases.take(limit)) ...[
          const Divider(color: line),
          pair('售后编号', '${r['claim'] ?? '待核'}'),
          pair('订单号', '${r['order'] ?? '待核'}'),
          pair('售后金额', amount(r['amount'])),
          pair('已核商家扣账', amount(r['debited'])),
          pair('当日待结扣账', amount(r['provisional'])),
          pair('扣账日', '${r['booking'] ?? '待核'}'),
          pair('扣账编号', '${r['bill'] ?? '待核'}'),
          hint('${r['note'] ?? '待核'}', warning: true),
        ],
        if (cases.length > limit) more(cases.length),
      ],
    ];
  }

  @override
  Widget build(BuildContext context) {
    final card = widget.card;
    final scope = card.scope, api = widget.api;
    final refunds = card.id == 11 && api != null && scope != null;
    final evidence = card.peer != null || card.competition != null || refunds;
    final orders = card.supportsOrderChecks && api != null && scope != null;
    if (!evidence && !orders) {
      return const SizedBox.shrink();
    }
    return Padding(
      padding: const EdgeInsets.only(top: 14),
      child: Material(
        color: canvas,
        borderRadius: BorderRadius.circular(14),
        child: Column(
          children: [
            if (evidence)
              ExpansionTile(
                key: ValueKey((card, widget.api)),
                title: Text(
                  refunds
                      ? '售后对账明细'
                      : card.id == 26
                      ? '同行同层逐日对比'
                      : '机会商品快照',
                  style: type(15, color: pine, weight: FontWeight.bold),
                ),
                onExpansionChanged: (expanded) {
                  if (expanded && refunds && days == null && !busy) load();
                },
                expandedCrossAxisAlignment: CrossAxisAlignment.start,
                childrenPadding: const EdgeInsets.fromLTRB(16, 0, 16, 14),
                children: [
                  if (card.peer != null) ...peer(card.peer!),
                  if (card.competition != null)
                    ...competition(card.competition!),
                  if (refunds) ...[
                    hint('最新账台 · ${scope.first} 至 ${scope.last}'),
                    if (days != null) ...refundDays(days!),
                    if (busy) const LinearProgressIndicator(),
                    if (error != null) hint(error!, warning: true),
                    if (error != null && days == null && !busy)
                      TextButton(
                        onPressed: () => load(),
                        child: const Text('重新读取'),
                      ),
                  ],
                ],
              ),
            if (orders)
              ExpansionTile(
                key: ValueKey(('orderchecks', card, api)),
                title: Text(
                  '逐单对账',
                  style: type(15, color: pine, weight: FontWeight.bold),
                ),
                subtitle: Text(
                  '${scope.first} 至 ${scope.last}',
                  style: type(13, color: muted),
                ),
                childrenPadding: const EdgeInsets.fromLTRB(16, 0, 16, 14),
                onExpansionChanged: (open) => setState(() => ordersOpen = open),
                children: [
                  if (ordersOpen)
                    OrderChecks(
                      card: card,
                      api: api,
                      onExpired: widget.onExpired,
                    ),
                ],
              ),
          ],
        ),
      ),
    );
  }
}
