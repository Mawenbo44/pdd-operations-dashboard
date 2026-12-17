import 'package:material_ui/material_ui.dart';
import 'decision_api.dart';
import 'finding_evidence.dart';
import 'style.dart';

class Overview extends StatelessWidget {
  final Report report;
  final Future<void> Function() onRefresh;
  final void Function(Finding) onOpen;
  final VoidCallback onAll;
  const Overview(
      {super.key,
      required this.report,
      required this.onOpen,
      required this.onAll,
      required this.onRefresh});

  String shopTime(ShopReport shop) {
    final instant = DateTime.tryParse(shop.stamp ?? '');
    if (instant == null || !instant.isUtc) return '时点待核';
    final cn = instant.add(const Duration(hours: 8));
    return cn.toString().substring(0, 16);
  }

  @override
  Widget build(BuildContext context) {
    final picks = report.priorities;
    final count = report.all.map((c) => c.id).toSet().length;
    final asOf =
        DateTime.tryParse(report.asOf)?.toUtc().add(const Duration(hours: 8));
    return RefreshIndicator(
        onRefresh: onRefresh,
        child: ListView(
            padding: const EdgeInsets.fromLTRB(18, 0, 18, 28),
            physics: const AlwaysScrollableScrollPhysics(),
            children: [
              _Summary(report),
              for (final gap in report.missing)
                Container(
                    margin: const EdgeInsets.only(top: 12),
                    padding: const EdgeInsets.all(14),
                    decoration: const BoxDecoration(
                        color: Color(0xffffedda), borderRadius: cardRadius),
                    child: Text('${gap.label} · ${gap.reason}',
                        style: type(14, color: amber))),
              if (report.scope.ids.length > 1)
                Padding(
                    padding: const EdgeInsets.only(top: 12),
                    child: Material(
                        color: Colors.white,
                        borderRadius: cardRadius,
                        child: InkWell(
                            borderRadius: cardRadius,
                            onTap: () => onOpen(report.comparison),
                            child: Padding(
                                padding: const EdgeInsets.all(16),
                                child: Column(
                                    crossAxisAlignment:
                                        CrossAxisAlignment.start,
                                    children: [
                                      Row(children: [
                                        Text('店铺贡献',
                                            style: type(16,
                                                weight: FontWeight.bold)),
                                        const Spacer(),
                                        Text('较上期利润',
                                            style: type(12, color: muted)),
                                        const Icon(Icons.chevron_right,
                                            size: 16, color: muted)
                                      ]),
                                      const SizedBox(height: 6),
                                      for (final shop in report.shops)
                                        _ShopChange(shop, report.shops),
                                      if (report.missing.isNotEmpty)
                                        Text(report.comparison.fact,
                                            style: type(13, color: amber)),
                                    ]))))),
              const SizedBox(height: 10),
              Row(children: [
                Text('优先处理', style: type(19, weight: FontWeight.bold)),
                const Spacer(),
                SmallLink('全部 $count 项', onAll)
              ]),
              for (final c in picks) FindingTile(c, onTap: () => onOpen(c)),
              if (picks.isEmpty)
                Container(
                    decoration: panel,
                    padding: const EdgeInsets.all(20),
                    child: Text(
                        report.missing.isNotEmpty
                            ? '报表尚未齐全，暂缓判断。'
                            : '暂无优先事项，可查看全部指标的核验情况。',
                        style: type(14, color: muted))),
              if (report.shops.isNotEmpty)
                Padding(
                    padding: const EdgeInsets.only(top: 14),
                    child: Text('各店数据时点 · 北京时间',
                        style: type(13, color: muted, weight: FontWeight.bold))),
              for (final shop in report.shops)
                Text('${shop.label} · ${shopTime(shop)}',
                    style: type(12, color: muted)),
              if (asOf != null)
                Center(
                    child: Padding(
                        padding: const EdgeInsets.only(top: 14),
                        child: Text(
                            '报表生成于 ${asOf.toString().substring(5, 16)} · 北京时间',
                            style: type(12, color: muted)))),
            ]));
  }
}

int? _change(ShopReport shop) {
  final a = shop.current['profit'], b = shop.prior['profit'];
  return a == null || b == null ? null : a - b;
}

class _ShopChange extends StatelessWidget {
  final ShopReport shop;
  final List<ShopReport> all;
  const _ShopChange(this.shop, this.all);
  @override
  Widget build(BuildContext context) {
    final v = _change(shop);
    final max = all
        .map((e) => _change(e)?.abs() ?? 0)
        .fold(1, (int a, int b) => a > b ? a : b);
    final color = v == null
        ? muted
        : v < 0
            ? amber
            : teal;
    return Padding(
        padding: const EdgeInsets.only(top: 10, bottom: 4),
        child: Row(children: [
          Expanded(
              flex: 4,
              child: Text(shop.label,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: type(13))),
          const SizedBox(width: 10),
          Expanded(
              flex: 3,
              child: ClipRRect(
                  borderRadius: BorderRadius.circular(8),
                  child: LinearProgressIndicator(
                      value: (v?.abs() ?? 0) / max,
                      backgroundColor: line,
                      color: v != null && v < 0
                          ? const Color(0xffe48c52)
                          : const Color(0xff27a087),
                      minHeight: 7))),
          const SizedBox(width: 8),
          Expanded(
              flex: 3,
              child: FittedBox(
                  fit: BoxFit.scaleDown,
                  alignment: Alignment.centerRight,
                  child: Text(money(v, delta: true),
                      style: type(14, color: color, weight: FontWeight.bold)))),
        ]));
  }
}

class _Summary extends StatelessWidget {
  final Report report;
  const _Summary(this.report);
  Widget metric(String name, String key) => Expanded(
          child:
              Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(name, style: type(12, color: const Color(0xffc5e5d9))),
        const SizedBox(height: 4),
        FittedBox(
            fit: BoxFit.scaleDown,
            child: Text(money(report.total(key)),
                style: type(18, color: Colors.white, weight: FontWeight.bold))),
      ]));
  @override
  Widget build(BuildContext context) {
    final delta = report.profitDelta;
    return Container(
        clipBehavior: Clip.antiAlias,
        decoration: const BoxDecoration(
            borderRadius: cardRadius,
            gradient: LinearGradient(
                begin: Alignment.topLeft,
                end: Alignment.bottomRight,
                colors: [Color(0xff145f55), Color(0xff083f39)])),
        child: Stack(children: [
          const Positioned(
              right: -70,
              top: -80,
              child: Icon(Icons.blur_circular,
                  size: 256, color: Color(0x12ddffbb))),
          Padding(
              padding: const EdgeInsets.fromLTRB(20, 18, 20, 19),
              child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(children: [
                      Expanded(
                          child: Text('经营利润',
                              style: type(15, color: Colors.white))),
                      Text(report.scope.range,
                          style: type(13, color: const Color(0xffc5e5d9)))
                    ]),
                    const SizedBox(height: 6),
                    FittedBox(
                        fit: BoxFit.scaleDown,
                        child: Text(money(report.total('profit')),
                            style: type(36,
                                color: Colors.white, weight: FontWeight.w700))),
                    const SizedBox(height: 5),
                    Wrap(spacing: 12, runSpacing: 4, children: [
                      Text(
                          delta == null
                              ? '暂停比较'
                              : '较上期  ${money(delta, delta: true)}',
                          style:
                              type(13, color: lime, weight: FontWeight.bold)),
                      Text(
                          '已读取 ${report.shops.length}/${report.scope.ids.length} 店',
                          style: type(13, color: const Color(0xffc5e5d9))),
                    ]),
                    const Divider(color: Color(0x38ffffff), height: 28),
                    Row(children: [
                      metric('订单实收', 'income'),
                      const SizedBox(width: 12),
                      metric('支付金额', 'gmv')
                    ]),
                  ])),
        ]));
  }
}

class Status extends StatelessWidget {
  final String status;
  const Status(this.status, {super.key});
  @override
  Widget build(BuildContext context) => switch (status) {
        '待核' ||
        '关注' =>
          Tag(status, color: amber, fill: const Color(0xffffefdf)),
        '样本不足' => Tag(status, color: muted, fill: canvas),
        _ => Tag(status),
      };
}

class FindingTile extends StatelessWidget {
  final Finding c;
  final VoidCallback onTap;
  const FindingTile(this.c, {super.key, required this.onTap});
  @override
  Widget build(BuildContext context) => Padding(
      padding: const EdgeInsets.only(bottom: 10),
      child: Material(
          color: Colors.white,
          borderRadius: cardRadius,
          child: InkWell(
              onTap: onTap,
              borderRadius: cardRadius,
              child: Padding(
                  padding: const EdgeInsets.all(16),
                  child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Row(children: [
                          Status(c.status),
                          const SizedBox(width: 8),
                          Expanded(
                              child: Text(
                                  c.shop == null
                                      ? c.name
                                      : '${c.label} · ${c.name}',
                                  maxLines: 2,
                                  overflow: TextOverflow.ellipsis,
                                  style: type(12, color: muted))),
                          const Icon(Icons.chevron_right,
                              size: 19, color: muted)
                        ]),
                        const SizedBox(height: 10),
                        Text(c.fact, style: type(16, weight: FontWeight.bold)),
                        const SizedBox(height: 7),
                        Text(c.action,
                            maxLines: 2,
                            overflow: TextOverflow.ellipsis,
                            style: type(13, color: muted)),
                      ])))));
}

Future<bool?> showFinding(
  BuildContext context,
  Finding c, {
  DecisionApi? api,
  ValueChanged<String>? onExpired,
}) =>
    showModalBottomSheet<bool>(
        context: context,
        showDragHandle: true,
        isScrollControlled: true,
        useSafeArea: true,
        backgroundColor: Colors.white,
        builder: (context) => SafeArea(
            child: SingleChildScrollView(
                padding: const EdgeInsets.fromLTRB(22, 0, 22, 22),
                child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Wrap(
                          spacing: 8,
                          runSpacing: 6,
                          crossAxisAlignment: WrapCrossAlignment.center,
                          children: [
                            Status(c.status),
                            Text(c.label, style: type(14, color: muted)),
                            Text(c.sample, style: type(13, color: muted))
                          ]),
                      const SizedBox(height: 15),
                      Text(c.name, style: type(23, weight: FontWeight.bold)),
                      const SizedBox(height: 8),
                      Text(c.fact, style: type(17)),
                      FindingEvidence(card: c, api: api, onExpired: onExpired),
                      for (final (label, value) in [
                        ('数据依据', c.evidence),
                        ('统计口径', c.basis),
                        ('相关对象', c.query),
                          ('执行人', c.owner),
                        ('建议动作', c.action),
                          ('停止条件', c.stop),
                        ('复核方法', c.checkText)
                      ])
                        if (value.isNotEmpty) ...[
                          const SizedBox(height: 18),
                          Text(label,
                              style: type(13,
                                  color: teal, weight: FontWeight.bold)),
                          const SizedBox(height: 5),
                          Text(value, style: type(15)),
                        ],
                      const SizedBox(height: 24),
                      FullButton('就这项提问', () => Navigator.pop(context, true)),
                    ]))));

class Catalog extends StatefulWidget {
  final Report report;
  final DecisionApi? api;
  final ValueChanged<String>? onExpired;
  const Catalog({super.key, required this.report, this.api, this.onExpired});
  @override
  State<Catalog> createState() => _CatalogState();
}

class _CatalogState extends State<Catalog> {
  String filter = '全部', query = '';
  @override
  Widget build(BuildContext context) {
    final items = widget.report.ranked
        .where((c) =>
            (filter == '全部' || c.status == filter) &&
            c.matches(query))
        .toList();
    return Scaffold(
        appBar: MediaQuery.viewInsetsOf(context).bottom > 0 &&
                MediaQuery.sizeOf(context).height < 500
            ? null
            : AppBar(title: const Text('全部决策')),
        body: SafeArea(
            child: Padding(
                padding: const EdgeInsets.symmetric(horizontal: 16),
                child: Column(children: [
                  TextField(
                      onTapOutside: (_) =>
                          FocusManager.instance.primaryFocus?.unfocus(),
                      decoration: const InputDecoration(
                          hintText: '搜索指标、商品或店铺',
                          prefixIcon: Icon(Icons.search)),
                      onChanged: (v) => setState(() => query = v.trim())),
                  SingleChildScrollView(
                      scrollDirection: Axis.horizontal,
                      child: Row(children: [
                        for (final s in ['全部', '待核', '关注', '增长', '稳定', '样本不足'])
                          Padding(
                              padding: const EdgeInsets.fromLTRB(0, 10, 7, 10),
                              child: ChoiceChip(
                                  label: Text(s),
                                  selected: s == filter,
                                  selectedColor: lime,
                                  showCheckmark: false,
                                  onSelected: (_) =>
                                      setState(() => filter = s))),
                      ])),
                  if (items.isEmpty)
                    const Padding(
                        padding: EdgeInsets.all(24), child: Text('没有符合条件的判断')),
                  Expanded(
                      child: ListView.builder(
                          itemCount: items.length,
                          itemBuilder: (_, i) =>
                              FindingTile(items[i], onTap: () async {
                                if (await showFinding(context, items[i],
                                        api: widget.api,
                                        onExpired: widget.onExpired) ==
                                        true &&
                                    context.mounted)
                                  Navigator.pop(context, items[i]);
                              }))),
                ]))));
  }
}
