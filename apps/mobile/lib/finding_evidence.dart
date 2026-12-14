import 'package:material_ui/material_ui.dart';

import 'decision_api.dart';
import 'desk_connection.dart';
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
  String? error;
  List<Json>? days, exceptions;

  Future<void> load({bool review = false}) async {
    final api = widget.api;
    if (api == null || busy) return;
    setState(() {
      busy = true;
      error = null;
    });
    try {
      final rows = await api.refundDetails(widget.card, exceptions: review);
      if (!mounted) return;
      if (review) {
        exceptions = rows;
      } else {
        days = rows;
      }
    } catch (e) {
      if (!mounted) return;
      if (e is DeskError && e.signedOut) {
        widget.onExpired?.call(e.message);
      }
      error = e is DeskError ? e.message : '暂时无法读取对账明细，请稍后重试';
    } finally {
      if (mounted) setState(() => busy = false);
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

  List<Widget> refundDays(List<Json> source) {
    if (source.isEmpty) return [hint('所选日期暂无可核对的售后日报。')];
    final row = source.firstWhere(
      (r) => r['day'] == (selected ?? source.first['day']),
    );
    final cases = exceptions?.where((r) => r['day'] == row['day']).toList();
    return [
      dropdown([for (final r in source) r['day'] as String]),
      heading('按退款完成日'),
      pair('平台日报成功退款', money(row['reportedRefund'])),
      pair('已采售后成功金额', money(row['detailRefund'])),
      pair(
        '退款订单 / 售后笔数',
        '${row['refundOrders'] ?? '—'} 单 / ${row['refundCases'] ?? '—'} 笔',
      ),
      pair('商家已核退款本金', money(row['debited'])),
      pair('关联退券', money(row['refundCoupon'])),
      pair('计入利润的退款', money(row['refund'])),
      pair('待匹配扣账', '${row['refundPending'] ?? '待核'}'),
      pair('流水号未分配', '${row['refundUnallocated'] ?? '待核'}'),
      if ((row['unallocatedCouponCases'] ?? 0) > 0)
        hint('有 ${row['unallocatedCouponCases']} 笔售后涉及整单退券。订单已扣一次，单笔金额未分配。'),
      heading('按资金发生日'),
      pair('退款本金支出', money(row['cashRefund'])),
      pair('退券支出', money(row['cashRefundCoupon'])),
      pair('其中整单退券', money(row['orderCouponCash'])),
      pair('售后补偿', money(row['serviceDebit'])),
      pair('其中运费补偿', money(row['shippingCompensation'])),
      pair('申诉补回收入', money(row['cashback'])),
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
          pair('售后金额', money(r['amount'])),
          pair('已核商家扣账', money(r['debited'])),
          pair('当日待结扣账', money(r['provisional'])),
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
    final refunds = card.id == 11 && widget.api != null && card.scope != null;
    if (card.peer == null && card.competition == null && !refunds) {
      return const SizedBox.shrink();
    }
    final scope = card.scope;
    return Padding(
      padding: const EdgeInsets.only(top: 14),
      child: Material(
        color: canvas,
        borderRadius: BorderRadius.circular(14),
        child: ExpansionTile(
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
            if (card.competition != null) ...competition(card.competition!),
            if (refunds && scope != null) ...[
              hint('最新账台 · ${scope.first} 至 ${scope.last}'),
              if (days != null) ...refundDays(days!),
              if (busy) const LinearProgressIndicator(),
              if (error != null) hint(error!, warning: true),
              if (error != null && days == null && !busy)
                TextButton(onPressed: () => load(), child: const Text('重新读取')),
            ],
          ],
        ),
      ),
    );
  }
}
