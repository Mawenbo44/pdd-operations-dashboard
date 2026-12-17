import 'package:material_ui/material_ui.dart';

import 'decision_api.dart';
import 'desk_connection.dart';
import 'style.dart';

/// Only mounted while the sheet's order section is expanded. Search and
/// status filters never send business identifiers back to the server.
class OrderChecks extends StatefulWidget {
  final Finding card;
  final DecisionApi api;
  final ValueChanged<String>? onExpired;
  const OrderChecks({
    super.key,
    required this.card,
    required this.api,
    this.onExpired,
  });

  @override
  State<OrderChecks> createState() => _OrderChecksState();
}

class _OrderChecksState extends State<OrderChecks> with WidgetsBindingObserver {
  final search = TextEditingController();
  List<Json>? rows;
  Json? revealed;
  String? error, status;
  int limit = 5;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    load();
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    search.dispose();
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state != AppLifecycleState.resumed && revealed != null) {
      setState(() => revealed = null);
    }
  }

  Future<void> load() async {
    final onExpired = widget.onExpired;
    try {
      final result = await widget.api.orderChecks(widget.card);
      if (mounted) setState(() => rows = result);
    } catch (e) {
      if (e is DeskError && e.signedOut) onExpired?.call(e.message);
      if (!mounted) return;
      setState(() => error = e is DeskError ? e.message : '逐单对账暂不可用，请稍后重试。');
    }
  }

  void filter(String? value) => setState(() {
    status = value;
    limit = 5;
    revealed = null;
  });

  @override
  Widget build(BuildContext context) {
    final source = rows;
    if (error != null) {
      return Column(
        children: [
          Text(error!, style: type(13, color: amber)),
          TextButton(
            onPressed: () {
              setState(() => error = null);
              load();
            },
            child: const Text('重新读取逐单对账'),
          ),
        ],
      );
    }
    if (source == null) return const LinearProgressIndicator();
    if (source.isEmpty) return const Text('选期内暂无可核验订单，请检查报表覆盖。');
    final query = search.text.trim();
    final matches = source
        .where(
          (row) =>
              (status == null || row['核验状态'] == status) &&
              (row['订单号'] as String).contains(query),
        )
        .toList();
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          '按核对日筛选。近 90 天内成交的订单用成交日，更早的订单取窗口内首次相关业务日。',
          style: type(13, color: muted),
        ),
        const SizedBox(height: 10),
        TextField(
          controller: search,
          autocorrect: false,
          enableSuggestions: false,
          enableIMEPersonalizedLearning: false,
          obscureText: true,
          textInputAction: TextInputAction.search,
          onChanged: (_) => filter(status),
          decoration: InputDecoration(
            labelText: '查订单号或尾号',
            suffixIcon: query.isEmpty
                ? null
                : IconButton(
                    tooltip: '清空订单号',
                    icon: const Icon(Icons.clear),
                    onPressed: () {
                      search.clear();
                      filter(status);
                    },
                  ),
          ),
        ),
        Wrap(
          spacing: 5,
          children: [
            for (final value in [null, ...DecisionApi.orderStatuses])
              ChoiceChip(
                label: Text(value ?? '全部'),
                selected: status == value,
                showCheckmark: false,
                selectedColor: lime,
                onSelected: (_) => filter(value),
              ),
          ],
        ),
        Text(
          '匹配 ${matches.length} 单，共 ${source.length} 单',
          style: type(13, color: muted),
        ),
        for (final row in matches.take(limit)) order(row),
        if (matches.length > limit)
          TextButton(
            onPressed: () => setState(() => limit += 10),
            child: Text('查看更多订单（还有 ${matches.length - limit} 单）'),
          ),
        const SizedBox(height: 8),
        Text(
          '已核对仅涵盖订单与截至昨日的流水。补贴所属活动仍待核，无订单号的补贴请到工作台查看补贴流水。',
          style: type(13, color: muted),
        ),
      ],
    );
  }

  Widget order(Json row) {
    final sn = row['订单号'] as String;
    final masked = sn.length > 4
        ? '••••${sn.substring(sn.length - 4)}'
        : '••••';
    final visible = identical(revealed, row);
    return ExpansionTile(
      key: ObjectKey(row),
      tilePadding: EdgeInsets.zero,
      expandedCrossAxisAlignment: CrossAxisAlignment.start,
      onExpansionChanged: (open) {
        if (!open && visible) setState(() => revealed = null);
      },
      title: Text(
        '${row['核验状态']} · $masked',
        style: type(14, weight: FontWeight.bold),
      ),
      subtitle: Text('核对日 ${row['核对日']}', style: type(13, color: muted)),
      children: [
        TextButton.icon(
          icon: Icon(
            visible ? Icons.visibility_off_outlined : Icons.visibility_outlined,
          ),
          onPressed: () => setState(() => revealed = visible ? null : row),
          label: Text(visible ? '隐藏本单金额和编号' : '显示本单金额和编号'),
        ),
        if (visible) ...[
          Text('订单号 $sn', style: type(14)),
          if (row['差异原因'] != null)
            Text(row['差异原因'], style: type(13, color: amber)),
          if (row['核对建议'] != null)
            Text(row['核对建议'], style: type(13, color: pine)),
          Text('成交日 ${row['成交日'] ?? '待核'}', style: type(13)),
          for (final fields in [
            ['订单实收', '买家实付', '订单回款', '回款差额'],
            ['平台优惠', '券入账', '券差额'],
            ['对照本金', '退款扣账', '本金差额'],
            ['应退券', '退券扣账', '退券差额'],
            ['补贴汇入', '补贴退回', '平台补贴净额'],
          ]) ...[
            const Divider(color: line),
            for (final field in fields)
              Padding(
                padding: const EdgeInsets.symmetric(vertical: 3),
                child: Row(
                  children: [
                    Expanded(
                      child: Text(field, style: type(13, color: muted)),
                    ),
                    Flexible(
                      child: Text(
                        money(row['$field¥'], delta: field.endsWith('差额')),
                        textAlign: TextAlign.end,
                        style: type(14),
                      ),
                    ),
                  ],
                ),
              ),
          ],
          Text(
            '差额按流水金额绝对值减对照项计算。对照本金优先用已核本金，未匹配扣账且明确不含退券时用售后金额。',
            style: type(13, color: muted),
          ),
          Text('成功退款笔数 ${row['成功退款笔数'] ?? '待核'}', style: type(13)),
          for (final field in ['售后编号', '对账编号'])
            Text('$field ${row[field] ?? '未提供'}', style: type(13)),
        ],
      ],
    );
  }
}
