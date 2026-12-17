import 'decision_api.dart';

// Static examples for interface development. No credentials, endpoints or real shop data.
const demoShops = <Shop>[
  (id: 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', label: '禾田食品旗舰店'),
  (id: 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb', label: '青禾烘焙店'),
  (id: 'cccccccccccccccccccccccccccccccc', label: '南巷零食店'),
];

const _scenes = [
  ('多店贡献', 'compare.comparison', '查看店铺间的利润变化。', '同一批店铺的本期与上期利润', '核对分店变化与合计。'),
  ('成交与单均金额', 'sales.dailySales', '成交结构稳定。', '支付金额 ÷ 支付单数', '拆分订单数和单均金额。'),
  ('订单状态变化', 'sales.changes', '订单状态未见集中变化。', '按状态变化发现日统计', '抽查同批订单的最终状态。'),
  (
    '商品与规格贡献',
    'products.variants',
    '主力规格毛利保持稳定。',
    '未分摊推广消耗和公共费用',
    '按同一售后周期复核规格毛利。'
  ),
  ('在售与库存', 'products.stock', '在售规格库存正常。', '最近一次采集的可售数量', '检查库存与在途商品。'),
  (
    '到手价与平台优惠',
    'products.items',
    '缺少同规格、同件数的可比订单。',
    '同款、同规格、同件数对比',
    '等有相同规格成交后再复核。'
  ),
  ('店铺访客与成交', 'traffic.trend', '访客转化保持稳定。', '买家人次 ÷ 访客人次', '对比相同星期的流量来源。'),
  (
    '商品流量效率',
    'traffic.traffic',
    '重点商品的流量效率稳定。',
    '支付件数 ÷ 商品访客数',
    '抽查主力商品的库存和到手价。'
  ),
  ('推广带来的成交', 'ads.adproducts', '净投产与上期相近。', '净归因成交 ÷ 推广消耗', '核对商品级消耗与退款。'),
  ('推广消耗核对', 'ads.ads', '推广明细与分天报表一致。', '推广充值不计入消耗', '复查未归属消耗。'),
  (
    '退款与商家承担',
    'returns.returns',
    '退款核算未见明显变化。',
    '按售后成功日核对商家扣账',
    '对比同一成交批次的退货原因。'
  ),
  (
    '成本缺口与变动',
    'profit.costGaps',
    '所选期间未发现缺失成本。',
    '按 SKU 成交日匹配生效成本',
    '确认近期调价的生效日。'
  ),
  (
    '利润变化拆解',
    'profit.profits',
    '利润变化见核算明细。',
    '实收减成本、退款、推广、平台净费用和其他扣款',
    '逐项核对两期的金额差。'
  ),
  ('待核回款与账龄', 'funds.pending', '没有新增超期回款。', '逐笔核对成交与入账记录', '核对未匹配的分笔回款。'),
  ('费用与资金划转', 'funds.expenses', '本期费用已归类。', '平台净费用与其他经营扣款', '检查退费是否冲抵。'),
  ('可用资金与限制', 'funds.balance', '最新两次余额快照无异常。', '只比较相邻快照，不跨日累加', '查看限制变动和资金流水。'),
  ('数据覆盖与同步', 'health.daily', '所选期间报表来源已覆盖。', '按日期和来源核对', '下次同步后复查延迟发布的报表。'),
];

Json _card(int id, String sample,
    {String? fact,
    String? action,
    String status = '稳定',
    String evidence = '',
    String query = '',
    int? impact}) {
  final row = _scenes[id - 1];
  return {
    'id': id,
    'name': row.$1,
    'target': row.$2,
    'status': status,
    'fact': fact ?? row.$3,
    'basis': row.$4,
    'action': action ?? row.$5,
    'check': id == 13 ? '确认六项变化之和与利润差额相等。' : row.$5,
    'sample': sample,
    'evidence': evidence,
    'query': query,
    'impact': impact
  };
}

Json _shop(Shop s, Scope scope) {
  final a = s.id == demoShops.first.id;
  final week = scope.first != scope.last;
  final days = week ? 7 : 1;
  final start = DateTime.parse('${scope.first}T00:00:00Z');
  final current = week
      ? (a ? [512640, 2932600, 3385000] : [330010, 1899050, 2023630])
      : (a ? [76250, 431000, 450300] : [32500, 266500, 303200]);
  final prior = week
      ? (a ? [387640, 2682600, 3096000] : [372010, 1899050, 2023630])
      : (a ? [58250, 395000, 414300] : [36500, 266500, 303200]);
  Json totals(List<int> t) => {'profit': t[0], 'income': t[1], 'gmv': t[2]};
  final change = current[0] - prior[0];
  final ad = week ? 36000 : 3200, refund = week ? 6000 : 800;
  final sample = week ? '7 天' : '1 天';
  final cards = <Json>[];
  for (var i = 2; i <= 17; i++) {
    var card = _card(i, sample, status: i == 6 ? '样本不足' : '稳定');
    if (i == 2)
      card = _card(i, sample,
          fact:
              '成交 ${money(current[2])}，较上期 ${money(current[2] - prior[2], delta: true)}。',
          status: a ? '增长' : '稳定',
          impact: current[2] - prior[2]);
    if (i == 5 && a)
      card = _card(i, '最新库存快照',
          status: '关注',
          fact: '绵白糖 500g 仅剩 12 件可售',
          query: '绵白糖 500g',
          evidence: '上次可售 46 件，本次 12 件。未取得在途量和补货周期。',
          action: '先确认仓库现货和在途量，再决定补货数量。');
    if (i == 9 && !a)
      card = _card(i, sample,
          status: '关注',
          fact: '推广多花 ${money(ad)}，净成交持平',
          evidence: '推广消耗增加，净归因成交没有同步增长，净投产下降。',
          action: '先核对高消耗计划的商品和退款，再小范围调整预算。');
    if (i == 11 && !a)
      card = _card(i, sample, fact: '商家实际承担的退款增加 ${money(refund)}。');
    if (i == 13)
      card = _card(i, sample,
          impact: change,
          status: a ? '增长' : '关注',
          fact: '利润${a ? '增加' : '减少'} ${money(change.abs())}',
          evidence: a
              ? '实收增加 ${money(change * 2)}，成本增加 ${money(change)}，其他四项持平。'
              : '推广消耗增加 ${money(ad)}，核算退款增加 ${money(refund)}，其他四项持平。',
          action: a ? '拆分主力规格的销量和单位成本，确认增量能否持续。' : '先看高消耗推广计划，再核对退款集中的商品规格。');
    cards.add(card);
  }
  return {
    'id': s.id,
    'label': s.label,
    'stamp': '${scope.last}T23:50:00+08:00',
    'first': scope.first,
    'last': scope.last,
    'priorFirst': iso(start.subtract(Duration(days: days))),
    'priorLast': iso(start.subtract(const Duration(days: 1))),
    'totals': {'current': totals(current), 'prior': totals(prior)},
    'cards': cards
  };
}

Json demoReport(Scope scope) {
  final available = [
    for (final s in demoShops.take(2))
      if (scope.ids.contains(s.id)) _shop(s, scope)
  ];
  final missing = [
    if (scope.ids.contains(demoShops.last.id))
      {
        'id': demoShops.last.id,
        'label': demoShops.last.label,
        'reason': '退款日报尚未发布，暂不汇总。'
      }
  ];
  final week = scope.first != scope.last;
  final change = week ? 83000 : 14000;
  final multi = _card(1, '${available.length}/${scope.ids.length} 家可读',
      status: missing.isNotEmpty
          ? '待核'
          : available.length < 2
              ? '样本不足'
              : '关注',
      fact: missing.isNotEmpty
          ? '部分店铺数据不齐，已暂停合计。'
          : available.length < 2
              ? '需选择至少两家店铺。'
              : '两店利润合计增加 ${money(change)}，青禾烘焙店利润下降。',
      evidence: available.length == 2
          ? '禾田食品旗舰店 ${money(week ? 125000 : 18000, delta: true)}，青禾烘焙店 ${money(week ? -42000 : -4000, delta: true)}。'
          : '',
      impact: available.length == 2 && missing.isEmpty ? change : null,
      action: missing.isNotEmpty
          ? '等待缺失报表更新。'
          : available.length < 2
              ? '选择更多可比店铺。'
              : '先核对青禾烘焙店的推广费用和退款变化。');
  return {
    'version': 1,
    'selected': scope.ids.length,
    'covered': available.length,
    'asOf': '2026-12-13T07:30:00+08:00',
    'shops': available,
    'missing': missing,
    'comparison': multi
  };
}

Future<Json> demoTransport(DeskRequest request) async {
  await Future<void>.delayed(const Duration(milliseconds: 180));
  final body = request.body, args = request.uri.queryParameters;
  if (request.uri.path == '/desk/v1/assistant' && body == null) {
    return {'version': 1, 'standard': false, 'deep': false};
  }
  final scope = Scope(
      body == null
          ? request.uri.queryParametersAll['shop']!
          : List<String>.from(body['shops']),
      body?['from'] ?? args['from']!,
      body?['to'] ?? args['to']!);
  if (request.uri.path == '/desk/v1/decisions' && body == null)
    return demoReport(scope);
  if (request.uri.path != '/desk/v1/assistant' || body == null)
    throw StateError('未知请求');
  final report = Report(scope, demoReport(scope));
  final q = body['question'] as String;
  final named = report.shops.where((s) => q.contains(s.label)).firstOrNull;
  final subject = report.all.where((c) => q.contains(c.name)).firstOrNull?.id ??
      (q.contains('库存') || q.contains('补货')
          ? 5
          : q.contains('推广')
              ? 9
              : q.contains('退款')
                  ? 11
                  : q.contains('利润')
                      ? 13
                      : q.contains('成交')
                          ? 2
                          : q.contains('对比')
                              ? 1
                              : 0);
  final hits = report.all
      .where((c) => c.id == subject && (named == null || c.shop == named.id));
  final lines = <String>[], sources = <Json>[];
  if (report.missing.isNotEmpty) lines.add('部分报表尚未就绪，仅展示已读取的店铺。');
  for (final c in hits) {
    sources.add({
      'shop': c.shop,
      'scene': c.id,
      'query': c.query,
      'title': '${c.label} · ${c.name}',
      'target': c.target
    });
    lines.add(
        '[${sources.length}] ${c.label}\n${c.fact} ${c.evidence}\n${c.action}');
  }
  if (sources.isEmpty) lines.add('演示仅支持基于当前报表的问题。可询问利润、推广、库存或退款。');
  return {
    'version': 1,
    'first': scope.first,
    'last': scope.last,
    'provider': 'local',
    'model': '本地示例',
    'reason': '演示数据，未调用在线模型',
    'mode': body['mode'] == 'auto' ? 'standard' : body['mode'],
    'answer': lines.join('\n\n'),
    'sources': sources
  };
}
