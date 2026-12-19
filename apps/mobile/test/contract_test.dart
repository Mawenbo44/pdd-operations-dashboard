import 'dart:convert';
import 'dart:io';
import 'package:flutter_test/flutter_test.dart';
import 'package:dianzhang_mobile/decision_api.dart';
import 'package:dianzhang_mobile/demo.dart';
import 'package:dianzhang_mobile/desk_connection.dart';
import 'package:dianzhang_mobile/decision_journal.dart';

final ids = demoShops.map((s) => s.id).toList();
final scope =
    Scope.recent(ids.take(2).toList(), DateTime.utc(2026, 12, 12, 16));

void main() {
  test('真实回答与状态提示分开，拒绝错误来源和类型', () {
    Answer parse(String provider, String kind) => Answer(scope, {
      'version': 1,
      'first': scope.first,
      'last': scope.last,
      'kind': kind,
      'provider': provider,
      'mode': 'deep',
      'answer': '合成文本',
      'sources': [],
    });
    expect(parse('deepseek', 'answer').notice, isFalse);
    expect(parse('local', 'notice').notice, isTrue);
    expect(() => parse('openai', 'answer'), throwsFormatException);
    expect(() => parse('local', 'answer'), throwsFormatException);
    expect(() => parse('deepseek', 'notice'), throwsFormatException);
  });
  test('档案金额按分校验，原料单价单独限额', () {
    expect(journalCents(''), isNull);
    expect(journalCents('10000000.00'), 1000000000);
    expect(journalCents('0.01', price: true), 1);
    expect(journalCents('1000000.00', price: true), 100000000);
    expect(() => journalCents('10000000.01'), throwsA(isA<DeskError>()));
    expect(() => journalCents('1000000.01', price: true), throwsA(isA<DeskError>()));
    expect(() => journalCents('0', price: true), throwsA(isA<DeskError>()));
    expect(() => journalCents('1.003'), throwsFormatException);
  });
  test('仅在带有效时区时转换时间，不依赖设备所在地', () {
    expect(beijingTime('2026-03-15T20:30:01Z'), '2026-03-16 04:30');
    expect(beijingTime('2026-03-15T16:30:01-04:00'), '2026-03-16 04:30');
    expect(beijingTime('2026-03-15T16:30:01+08:00'), '2026-03-15 16:30');
    for (final value in [null,'2026-02-30T20:30Z','2026-03-15 20:30:01','2026-03-15T20:30:01+16:00']) {
      expect(beijingTime(value), isNull);
    }
  });
  test('扩展场景优先级与档案写入范围由服务端确定', () async {
    final data = demoReport(scope);
    final first = data['shops'][0];
    first['book'] = {'mall': '88', 'revision': 5};
    first['insights'] = [
      {...first['cards'][0] as Json, 'id': 18, 'priority': 0, 'status': '关注'},
      {...first['cards'][0] as Json, 'id': 21, 'priority': 100, 'status': '待核'}
    ];
    final report = Report(scope, data);
    expect(report.priorities.first.id, 18);
    expect(report.priorities.any((f) => f.id == 21), isFalse);
    final api = DecisionApi((r) async {
      expect(r.uri.path, '/desk/v1/action');
      expect(r.body!['shop'], ids.first);
      expect(r.body!['revision'], 5);
      expect(r.body!['mall'], '88');
      return {'revision': 6};
    }, [ids.first]);
    await api.record(report.shops.first, {'op': 'plan', 'shop': ids.last});
    await expectLater(api.record(report.shops.last, {}), throwsStateError);
  });
  test('北京时间跨日与分单位', () {
    expect(scope.first, '2026-12-06');
    expect(scope.last, '2026-12-12');
    expect(money(null), '待核');
    expect(money(0), '¥0.00');
    expect(money(-1234567), '−¥12,345.67');
    expect(() => Scope([ids.first, ids.first], scope.first, scope.last),
        throwsArgumentError);
  });
  test('每店上期须为紧邻本期的等长区间，跨年及闰日同样适用', () {
    final range = Scope(ids.take(2).toList(), '2026-01-01', '2026-01-07');
    expect(range.priorFirst, '2025-12-25');
    expect(range.priorLast, '2025-12-31');
    final leap = Scope([ids.first], '2024-03-01', '2024-03-01');
    expect(leap.priorFirst, '2024-02-29');
    expect(leap.priorLast, '2024-02-29');
    expect(Report(range, demoReport(range)).profitDelta, 83000);
    for (final (first, last) in [
      (range.first, range.last),
      ('2025-12-26', range.priorLast),
      ('2025-12-24', '2025-12-30'),
    ]) {
      final data = demoReport(range);
      data['shops'][1]['priorFirst'] = first;
      data['shops'][1]['priorLast'] = last;
      expect(() => Report(range, data), throwsFormatException);
    }
  });
  test('跨店引用须匹配完整店铺集合，旧版无摘要也不能扩大范围', () async {
    final all = Scope(ids, scope.first, scope.last);
    final data = await demoTransport(DeskRequest(Uri(path: '/desk/v1/assistant'), {
      'shops': scope.ids,
      'from': scope.first,
      'to': scope.last,
      'question': '对比',
      'mode': 'standard',
    }));
    data['context'] = {
      'shops': scope.ids.reversed.toList(),
      'from': scope.first,
      'to': scope.last,
      'selector': '',
    };
    final answer = Answer(all, data);
    final source = answer.sources.single;
    expect(answer.resolve(Report(all, demoReport(all)), source), isNull);
    expect(answer.resolve(Report(scope, demoReport(scope)), source)?.id, 1);
    data['sources'][0]['evidenceHash'] = 'a' * 64;
    final latest = Answer(all, data);
    final changed = demoReport(scope);
    changed['comparison']['evidenceHash'] = 'b' * 64;
    expect(latest.resolve(Report(scope, changed), latest.sources.single), isNull);
  });
  test('引用必须匹配店铺、场景、规格和数据版本，兼容旧响应', () {
    final data = demoReport(scope);
    final shop = data['shops'][0];
    final insight = {
      ...shop['cards'][0] as Json,
      'id': 25,
      'query': 'x1',
      'target': 'products.variants',
    };
    shop['insights'] = [insight];
    final source = {
      'shop': shop['id'],
      'scene': 4,
      'detailScene': 25,
      'title': '主力规格与采购敏感度',
      'target': 'products.variants',
      'query': 'x2',
    };
    Finding? resolve() {
      final answer = Answer(scope, {
        'version': 1,
        'first': scope.first,
        'last': scope.last,
        'provider': 'local',
        'model': '本地分析',
        'mode': 'standard',
        'answer': '示例',
        'sources': [source],
      });
      return answer.resolve(Report(scope, data), answer.sources.single);
    }

    expect(resolve(), isNull);
    source['query'] = 'x1';
    expect(resolve()?.query, 'x1');
    insight['evidenceHash'] = 'a' * 64;
    expect(resolve(), isNull);
    source['evidenceHash'] = 'b' * 64;
    expect(resolve(), isNull);
    source['evidenceHash'] = 'a' * 64;
    expect(resolve()?.id, 25);
    source['supplemental'] = true;
    expect(resolve(), isNull);
  });
  test('拒绝超出当前店铺或回答日期的追问范围', () async {
    final data = await demoTransport(DeskRequest(Uri(path: '/desk/v1/assistant'), {
      'shops': scope.ids,
      'from': scope.first,
      'to': scope.last,
      'question': '利润是多少？',
      'mode': 'standard',
    }));
    final context = {
      'shops': [ids.first],
      'from': scope.first,
      'to': scope.last,
      'selector': '',
    };
    for (final invalid in [
      {...context, 'shops': ids},
      {...context, 'shops': [ids.first, ids.first]},
      {...context, 'from': scope.last},
    ]) {
      expect(() => Answer(scope, {...data, 'context': invalid}), throwsFormatException);
    }
  });
  test('查询发送多个登记 ID，回答限定同一组店铺，金额保持整数分', () async {
    final requests = <DeskRequest>[];
    final api = DecisionApi((r) {
      requests.add(r);
      return demoTransport(r);
    }, ids);
    final report = await api.load(scope);
    expect(requests.first.uri.queryParametersAll['shop'], scope.ids);
    expect(requests.first.uri.path, '/desk/v1/decisions');
    expect(report.all.length, 33);
    expect(report.total('profit'), 842650);
    expect(report.profitDelta, 83000);
    expect(report.all.map((c) => c.id).toSet().length, 17);
    final result = await api.ask(scope, '利润有什么变化', 'deep', previous: '看利润');
    expect(requests.last.method, 'POST');
    expect(requests.last.headers['X-Dashboard'], 'sync');
    expect(requests.last.body!['previous'], '看利润');
    expect(requests.last.body!['shops'], scope.ids);
    expect(result.provider, 'local');
    expect(result.resolve(report, result.sources.first)?.id, 13);
    expect((await api.capabilities()).standard, isFalse);
  });
  test('缺失店铺、未知金额与零值分开，不能合并不完整样本', () {
    final partial = Scope(ids, scope.first, scope.last);
    final report = Report(partial, demoReport(partial));
    expect(report.missing.single.id, ids.last);
    expect(report.homeReady, isFalse);
    expect(report.total('income'), isNull);
    expect(report.profitDelta, isNull);
    final single = Scope([ids.first], scope.first, scope.last);
    final data = demoReport(single);
    data['shops'][0]['totals']['current']['profit'] = null;
    expect(Report(single, data).homeReady, isFalse);
    expect(Report(single, data).total('profit'), isNull);
    data['shops'][0]['totals']['current']['profit'] = 0;
    expect(Report(single, data).total('profit'), 0);
    expect(Report(single, data).homeReady, isTrue);
    data['shops'][0]['home']['prior'] = false;
    expect(Report(single, data).homeComparable, isFalse);
    data['shops'][0].remove('home');
    expect(Report(single, data).homeReady, isFalse);
  });
  test('首页不会用相抵后的超限金额，也不会让内部检查挤掉完整经营建议', () {
    final data = demoReport(scope);
    final shops = data['shops'];
    for (final shop in shops) {
      for (final c in shop['cards']) {
        c['status'] = c['id'] == 17 ? '关注' : [4, 9, 12].contains(c['id']) ? '待核' : '稳定';
      }
    }
    data['comparison']['status'] = '稳定';
    shops[0]['insights'] = [
      {...shops[0]['cards'][0] as Json, 'id': 18, 'status': '增长',
       'fact': '销售增长', 'action': '查看商品', 'sample': '', 'evidence': ''},
    ];
    expect(Report(scope, data).homePicks.map((f) => f.id), [18]);
    shops[1]['home']['prior'] = false;
    expect(Report(scope, data).homePicks, isEmpty);
    expect(Report(scope, data).homeReady, isTrue);
    shops[0]['totals']['current']['profit'] = 4503599627370496;
    shops[1]['totals']['current']['profit'] = -4503599627370496;
    expect(Report(scope, data).homeReady, isFalse);
  });
  test('拒绝未知店铺、错期、重复数据和跨店回答引用', () async {
    final api = DecisionApi((_) => fail('不应发送请求'), [ids.first]);
    await expectLater(api.load(scope), throwsStateError);
    await expectLater(api.ask(scope, '测试', 'standard'), throwsStateError);
    final data = demoReport(scope);
    data['shops'][1] = data['shops'][0];
    expect(() => Report(scope, data), throwsFormatException);
    final stale = demoReport(scope);
    stale['shops'][0]['first'] = '2025-01-01';
    expect(() => Report(scope, stale), throwsFormatException);
    final invalid = demoReport(scope);
    invalid['version'] = 2;
    expect(() => Report(scope, invalid), throwsFormatException);
    final q = DecisionApi(
        (_) async => {
              'version': 1,
              'answer': 'x',
              'provider': 'local',
              'mode': 'standard',
              'first': scope.first,
              'last': scope.last,
              'model': '本地分析',
              'sources': [
                {
                  'shop': ids.last,
                  'title': 'x',
                  'target': 'profit.profits',
                  'scene': 13
                }
              ]
            },
        ids);
    await expectLater(q.ask(scope, '利润', 'auto'), throwsFormatException);
    await expectLater(q.ask(scope, '', 'auto'), throwsArgumentError);
    await expectLater(q.ask(scope, 'a' * 501, 'standard'), throwsArgumentError);
  });
  test('本机 HTTP 合成登录、角色、店铺、决策、模型状态、问答和退出', () async {
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    addTearDown(() => server.close(force: true));
    final conn = DeskConnection.loopback(server.port);
    addTearDown(conn.close);
    bool exited = false;
    int capabilityStatus = 200, sessionStatus = 200;
    final detail = '/shop/${demoShops.first.id}/desk';
    final probes = <String>[];
    server.listen((req) async {
      final res = req.response;
      if (req.uri.path == '/login') {
        expect(req.headers.value('origin'), 'http://127.0.0.1:${server.port}');
        final params =
            Uri.splitQueryString(await utf8.decoder.bind(req).join());
        expect(params['username'], '测试员');
        expect(params['password'], '合成 + 输入');
        res.statusCode = 303;
        res.headers.add('set-cookie',
            '__Host-pdd_session=fixture; Path=/; Secure; HttpOnly; SameSite=Lax');
        res.headers.add('location', '/');
      } else {
        expect(req.cookies.single.value, 'fixture');
        res.headers.contentType = ContentType.json;
        switch (req.uri.path) {
          case '/me':
            res.statusCode = sessionStatus;
            res.write(jsonEncode({'role': 'operator', 'primary': false}));
          case '/accounts/data':
            res.write(jsonEncode([
              for (final s in demoShops)
                {
                  'id': s.id,
                  'label': s.label,
                  'status': s == demoShops.last ? 'binding' : 'ready'
                }
            ]));
          case '/desk/v1/decisions':
            res.write(jsonEncode(demoReport(scope)));
          case '/desk/v1/action':
            final body = jsonDecode(await utf8.decoder.bind(req).join());
            res.statusCode = 400;
            res.write(jsonEncode({
              'error': body['revision'] == 0 ? '店铺记录已更新，请刷新后再操作' : '请检查文字和长度',
            }));
          case final path
              when path == '$detail/refundstages' || path == '$detail/summary':
            probes.add(path);
            res.statusCode = 404;
          case '/desk/v1/assistant':
            if (req.method == 'GET') {
              res.statusCode = capabilityStatus;
              res.write(
                  jsonEncode({'version': 1, 'standard': true, 'deep': false}));
            } else {
              expect(req.headers.value('x-dashboard'), 'sync');
              final body = jsonDecode(await utf8.decoder.bind(req).join());
              expect(body['mode'], 'deep');
              res.write(
                  jsonEncode(await demoTransport(DeskRequest(req.uri, body))));
            }
          case '/logout':
            exited = true;
            res.statusCode = 303;
          default:
            fail('未预期端点');
        }
      }
      await res.close();
    });
    await conn.login('测试员', '合成 + 输入');
    final account = await conn.account();
    expect(account.role, 'operator');
    expect(account.shops.length, 2);
    final api = DecisionApi(conn.send, account.shops.map((s) => s.id));
    expect((await api.load(scope)).all.length, 33);
    expect(await api.capabilities(), (standard: true, deep: false));
    expect((await api.ask(scope, '利润', 'deep')).provider, 'local');
    final signedOut = <bool>[];
    final monitored = api.observingErrors((error) {
      if (error is DeskError) signedOut.add(error.signedOut);
    });
    for (final status in [404, 403]) {
      capabilityStatus = status;
      await expectLater(monitored.modelRoutes(), throwsA(isA<DeskError>()));
      expect(signedOut.last, isFalse);
      expect((await monitored.load(scope)).all.length, 33);
    }
    sessionStatus = 401;
    await expectLater(monitored.modelRoutes(), throwsA(isA<DeskError>()));
    expect(signedOut.last, isTrue);
    sessionStatus = 200;
    capabilityStatus = 401;
    await expectLater(monitored.modelRoutes(), throwsA(isA<DeskError>()));
    expect(signedOut.last, isTrue);
    capabilityStatus = 200;
    for (final revision in [0, 1]) {
      await expectLater(
        conn.send(DeskRequest(Uri(path: '/desk/v1/action'), {'revision': revision})),
        throwsA(isA<DeskError>()
            .having((e) => e.signedOut, '会话有效', isFalse)
            .having((e) => e.message, '可更正的字段', revision == 0 ? contains('档案版本') : '请检查文字和长度')
            .having((e) => e.refreshJournal, '版本冲突才刷新', revision == 0)),
      );
    }
    for (final request in [
      DeskRequest(Uri(path: '$detail/marketing'), const {}),
      DeskRequest(Uri.parse('$detail/refundstages?all=1')),
      DeskRequest(Uri.parse('$detail/orderchecks?sn=synthetic')),
      DeskRequest(Uri(path: '/shop/${demoShops.last.id}/desk/marketing')),
      DeskRequest(Uri(path: '/shop/${demoShops.last.id}/desk/orderchecks')),
    ]) {
      await expectLater(conn.send(request), throwsA(isA<DeskError>()));
    }
    expect(probes, isEmpty);
    await expectLater(
      conn.send(DeskRequest(Uri(path: '$detail/refundstages'))),
      throwsA(isA<DeskError>().having((e) => e.signedOut, '店铺权限失效', isTrue)),
    );
    expect(probes, ['$detail/refundstages', '$detail/summary']);
    await conn.logout();
    expect(exited, isTrue);
    await expectLater(api.load(scope), throwsA(isA<DeskError>()));
  });
}
