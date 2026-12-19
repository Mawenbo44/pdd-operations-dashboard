import 'package:material_ui/material_ui.dart';

import 'decision_api.dart';
import 'desk_connection.dart';

int? journalCents(String value, {bool price = false}) {
  if (value.isEmpty && !price) return null;
  if (!RegExp(r'^\d{1,8}(\.\d{1,2})?$').hasMatch(value)) {
    throw const FormatException();
  }
  final a = value.split('.');
  final cents = int.parse(a.first) * 100 +
      (a.length == 1 ? 0 : int.parse(a.last.padRight(2, '0')));
  if (price && (cents == 0 || cents > 100000000)) {
    throw const DeskError('原料到仓价须在 0.01 至 1,000,000 元之间。');
  }
  if (cents > 1000000000) throw const DeskError('金额不能超过 10,000,000 元。');
  return cents;
}

class DecisionJournal extends StatefulWidget {
  final Future<void> Function(ShopReport, Json) onSave;
  final Report report;
  final String role;
  const DecisionJournal({
    super.key,
    required this.onSave,
    required this.report,
    required this.role,
  });
  @override
  State<DecisionJournal> createState() => _JournalState();
}

class _JournalState extends State<DecisionJournal> {
  bool working = false;
  String? error;
  late final shops = widget.report.shops.where((s) => s.book != null).toList();
  late ShopReport shop = shops.first;
  Json get book => shop.book!;
  bool get owner => widget.role == 'owner';
  bool get writable => owner || widget.role == 'operator';

  Future<void> edit(
    String op,
    String title,
    Map<String, String> fields, {
    Json values = const {},
    Map<String, Map<String, String>> choices = const {},
    Json fixed = const {},
  }) async {
    final input = <String, String>{
      for (final k in fields.keys)
        k: values[k]?.toString() ?? choices[k]?.keys.first ?? '',
    };
    final ok = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(title),
        content: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              if (op == 'plan') const Text('全店前后各7天，不含今天。金额目标填元，笔数和人次填整数。'),
              if (op == 'observe')
                const Text('以本店一件商品的原料用量为单位，按相同来源、规格和日期更正。'),
              for (final e in fields.entries)
                Padding(
                  padding: const EdgeInsets.only(top: 12),
                  child: choices.containsKey(e.key)
                      ? DropdownButtonFormField<String>(
                          isExpanded: true,
                          initialValue: input[e.key],
                          decoration: InputDecoration(labelText: e.value),
                          items: [
                            for (final c in choices[e.key]!.entries)
                              DropdownMenuItem(
                                value: c.key,
                                child: Text(
                                  c.value,
                                  overflow: TextOverflow.ellipsis,
                                ),
                              ),
                          ],
                          onChanged: (v) {
                            if (v != null) input[e.key] = v;
                          },
                        )
                      : TextFormField(
                          initialValue: input[e.key],
                          minLines: 1,
                          maxLines: 3,
                          decoration: InputDecoration(labelText: e.value),
                          onChanged: (v) => input[e.key] = v.trim(),
                        ),
                ),
            ],
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('取消'),
          ),
          TextButton(
            onPressed: () => Navigator.pop(context, true),
            child: const Text('保存'),
          ),
        ],
      ),
    );
    if (ok != true || !mounted) return;
    setState(() {
      working = true;
      error = null;
    });
    try {
      final Json data = {...input, ...fixed, 'op': op};
      for (final key in ['budget', 'loss', 'value']) {
        if (input.containsKey(key)) {
          data[key] = journalCents(input[key]!, price: key == 'value');
        }
      }
      if (op == 'profile' && data['state'] != '计划暂停') data['resume'] = '';
      if (op == 'plan') {
        data['scene'] = int.parse(input['scene']!);
        data['target'] = ['orders', 'uv'].contains(input['metric'])
            ? int.parse(input['target']!)
            : journalCents(input['target']!);
        final target = data['target'];
        if (target is! int || target < 0 || target > 1000000000) {
          throw const DeskError('请填写有效的目标值，单数或人次最多为 1,000,000,000。');
        }
      }
      await widget.onSave(shop, data);
      if (mounted && ModalRoute.of(context)?.isCurrent == true) {
        Navigator.pop(context);
      }
    } on DeskError catch (e) {
      error = e.message;
    } on FormatException {
      error = '请检查数字格式与金额精度。';
    } catch (_) {
      error = '保存状态待确认，请返回刷新后再试。';
    } finally {
      if (mounted)
        setState(() {
          working = false;
        });
    }
  }

  Map<String, String> menu(List<String> items) => {for (final s in items) s: s};
  @override
  Widget build(BuildContext context) {
    final p = book['profile'] as Json;
    String amount(int? n) => n == null ? '' : (n / 100).toStringAsFixed(2);
    final scenes = {
      for (final c in shop.cards)
        if (c.priority < 100 && c.status != '样本不足') c.id.toString(): c.name,
    };
    return Scaffold(
      appBar: AppBar(title: const Text('经营档案与复盘')),
      body: SafeArea(
        child: AbsorbPointer(
          absorbing: working,
          child: ListView(
            padding: const EdgeInsets.all(20),
            children: [
              DropdownButton<ShopReport>(
                isExpanded: true,
                value: shop,
                items: [
                  for (final s in shops)
                    DropdownMenuItem(value: s, child: Text(s.label)),
                ],
                onChanged: (v) {
                  if (v != null)
                    setState(() {
                      shop = v;
                      error = null;
                    });
                },
              ),
              if (working) const LinearProgressIndicator(),
              if (error != null)
                Text(error!, style: const TextStyle(color: Colors.red)),
              ListTile(
                contentPadding: EdgeInsets.zero,
                title: Text('${p["state"]} · ${p["goal"]}'),
                subtitle: Text(
                  '恢复日 ${p["resume"] == "" ? "未设" : p["resume"]} · 日预算 ${p["budget"] == null ? "未设" : amount(p["budget"])}',
                ),
                trailing: owner
                    ? TextButton(
                        onPressed: () => edit(
                          'profile',
                          '经营档案',
                          const {
                            'state': '经营状态',
                            'goal': '目标',
                            'resume': '恢复日 YYYY-MM-DD',
                            'budget': '日推广预算（元）',
                            'loss': '周利润最大降幅（元）',
                          },
                          values: {
                            ...p,
                            'budget': amount(p['budget']),
                            'loss': amount(p['loss']),
                          },
                          choices: {
                            'state': menu([
                              '待确认',
                              '正常经营',
                              '计划暂停',
                              '准备复售',
                              '已确认可购买',
                            ]),
                            'goal': menu(['保利润', '稳销量', '控退款', '促回款']),
                          },
                        ),
                        child: const Text('编辑'),
                      )
                    : null,
              ),
              const Divider(),
              if (writable && scenes.isNotEmpty)
                OutlinedButton(
                  onPressed: () => edit(
                    'plan',
                    '记录行动',
                    const {
                      'scene': '分析场景',
                      'title': '要验证的改变',
                      'owner': '负责人',
                      'metric': '观察指标',
                      'direction': '目标方向',
                      'target': '目标值',
                      'stopRule': '停止条件',
                    },
                    choices: {
                      'scene': scenes,
                      'metric': {
                        'orders': '支付单数',
                        'uv': '访客人次',
                        'profit': '利润',
                        'income': '实收',
                        'spend': '推广消耗',
                        'debited': '退款扣账',
                      },
                      'direction': menu(['至少', '至多']),
                    },
                  ),
                  child: const Text('新建行动计划'),
                ),
              if (book['actions'].isEmpty) const Text('暂无行动记录'),
              for (final a in book['actions'])
                ListTile(
                  contentPadding: EdgeInsets.zero,
                  title: Text('${a["status"]} · ${a["title"]}'),
                  subtitle: Text(
                    '${a["owner"]} · 观察至 ${a["due"]}\n停止条件　${a["stopRule"]}\n${a["result"]["text"]}\n${a["note"] ?? ""}',
                  ),
                  trailing: writable && a['status'] == '进行中'
                      ? TextButton(
                          onPressed: () => edit(
                            'review',
                            '记录结果',
                            const {'status': '结果', 'note': '实际改动与结论'},
                            choices: {
                              'status': menu([
                                if (a['result']['actual'] != null) '已复盘',
                                '已停止',
                              ]),
                            },
                            fixed: {'id': a['id']},
                          ),
                          child: const Text('复盘'),
                        )
                      : null,
                ),
              const Divider(),
              const Text('同行与机会商品由拼多多自动同步，详情见全部决策。历史对标记录保留在下方。'),
              if (owner)
                OutlinedButton(
                  onPressed: () => edit(
                    'observe',
                    '添加原料到仓价',
                    const {
                      'source': '来源',
                      'day': '观察日期 YYYY-MM-DD',
                      'sku': '本店 SKU',
                      'match': '每件用量、运费与含税条件',
                      'value': '每件原料到仓价（元）',
                    },
                    values: {'day': widget.report.scope.last},
                    fixed: const {'kind': '原料到仓价'},
                  ),
                  child: const Text('添加原料到仓价'),
                ),
              for (final r in book['observations'])
                ListTile(
                  contentPadding: EdgeInsets.zero,
                  title: Text(
                    '${r["kind"]} · ${amount(r["value"])}${r["kind"] == "同行支付转化率" ? "%" : " 元"}',
                  ),
                  subtitle: Text(
                    '${r["day"]} · ${r["source"]} · ${r["sku"]} · ${r["match"]}',
                  ),
                  trailing: owner
                      ? TextButton(
                          onPressed: () => edit(
                            'withdraw',
                            '确认撤回这条记录？',
                            const {},
                            fixed: {'id': r['id']},
                          ),
                          child: const Text('撤回'),
                        )
                      : null,
                ),
            ],
          ),
        ),
      ),
    );
  }
}
