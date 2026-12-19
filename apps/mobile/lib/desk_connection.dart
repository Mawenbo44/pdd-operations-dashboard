import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'decision_api.dart';

class DeskError implements Exception {
  final String message;
  final bool signedOut;
  final bool refreshJournal;
  const DeskError(
    this.message, {
    this.signedOut = false,
    this.refreshJournal = false,
  });
}

class DeskConnection {
  static final _site = Uri.https('pdd.aitianhui.cn');
  final HttpClient _client = HttpClient()
    ..connectionTimeout = const Duration(seconds: 12);
  final Uri _base;
  Cookie? _login;
  bool _closed = false;
  Set<String> _ready = const {};
  Set<String> _busy = const {};
  Set<String> _registered = const {};
  String? _role;
  bool _logoutConfirmed = false;

  Set<String> get registered => _registered;
  bool get logoutConfirmed => _logoutConfirmed;
  bool isSyncing(String id) => _busy.contains(id);

  DeskConnection() : _base = _site;
  // Local integration tests exercise the same form and JSON paths with synthetic accounts.
  DeskConnection.loopback(int port) : _base = Uri.http('127.0.0.1:$port');

  Future<HttpClientResponse> _request(
    String method,
    Uri uri, {
    String? content,
    Map<String, String> headers = const {},
  }) async {
    if (_closed) throw const DeskError('登录已结束', signedOut: true);
    if (uri.hasScheme || uri.hasAuthority || !uri.path.startsWith('/'))
      throw ArgumentError('请求路径无效');
    final target = _base.resolveUri(uri);
    if (target.origin != _base.origin) throw ArgumentError('请求地址无效');
    final req = await _client.openUrl(method, target);
    req.followRedirects = false;
    if (_login != null) req.cookies.add(_login!);
    if (method == 'POST') req.headers.set('Origin', _base.origin);
    headers.forEach(req.headers.set);
    if (content != null) {
      final bytes = utf8.encode(content);
      req.contentLength = bytes.length;
      req.add(bytes);
    }
    return req.close();
  }

  Future<void> login(String name, String password) async {
    if (_login != null) throw const DeskError('请先退出当前账号');
    final body = Uri(
      queryParameters: {'username': name.trim(), 'password': password},
    ).query;
    final res = await _request(
      'POST',
      Uri(path: '/login'),
      content: body,
      headers: {
        'Content-Type': 'application/x-www-form-urlencoded; charset=utf-8',
      },
    );
    final cookie = res.cookies
        .where(
          (c) =>
              c.name == '__Host-pdd_session' &&
              c.secure &&
              c.httpOnly &&
              c.domain == null &&
              c.path == '/' &&
              c.value.isNotEmpty,
        )
        .firstOrNull;
    await res.drain<void>();
    if (res.statusCode == 429) throw const DeskError('操作过于频繁，请稍后再试');
    if (res.statusCode == 401) throw const DeskError('账号或密码有误，或账号已停用');
    if (res.statusCode != 303 || cookie == null || _closed)
      throw const DeskError('登录没有完成，请稍后再试');
    _login = cookie;
  }

  Future<dynamic> _json(DeskRequest request, {String? optionalShop}) async {
    if (_login == null) throw const DeskError('请先登录', signedOut: true);
    final res = await _request(
      request.method,
      request.uri,
      headers: request.headers,
      content: request.body == null ? null : jsonEncode(request.body),
    );
    if (res.statusCode != 200 ||
        res.headers.contentType?.mimeType != 'application/json') {
      final journal = request.uri.path == '/desk/v1/action';
      if (journal &&
          res.statusCode == 400 &&
          res.headers.contentType?.mimeType == 'application/json') {
        final body = jsonDecode(await utf8.decoder.bind(res).join());
        // Older gateways report stale revisions as form errors.
        if (body is Json &&
            const {'店铺记录已更新，请刷新后再操作', '请刷新后重试'}.contains(body['error'])) {
          throw const DeskError('档案版本已变化，请核对刷新后的记录再操作。', refreshJournal: true);
        }
        final message = body is Json ? body['error'] : null;
        if (message is String && message.length <= 100 &&
            RegExp(r'^(请|前|店铺|尚|输入|数值|当前)[一-龥0-9，。、（） ]+$').hasMatch(message)) {
          throw DeskError(message);
        }
        throw const DeskError('请检查档案内容和数值范围后再保存。');
      }
      await res.drain<void>();
      if (request.method == 'GET' && request.uri.path == '/desk/v1/assistant' &&
          (res.statusCode == 403 || res.statusCode == 404)) {
        // Model discovery is optional. Confirm the role on the established
        // session endpoint before keeping a report on screen.
        final me = await _json(DeskRequest(Uri(path: '/me')));
        if (me is! Json || _role == null || me['role'] != _role) {
          throw const DeskError('登录或权限已变化，请重新登录', signedOut: true);
        }
        throw const DeskError('暂时无法查询问答能力，仍可查看经营报表。');
      }
      if (journal && res.statusCode == 409) {
        throw const DeskError('店铺绑定已变化，请重新登录', signedOut: true);
      }
      if (journal && res.statusCode >= 500) {
        throw const DeskError('保存结果待确认，请核对刷新后的记录。', refreshJournal: true);
      }
      if (res.statusCode == 404 && optionalShop != null) {
        // Older gateways can lack the optional report. A missing shop or
        // expired session on the established summary route still signs out.
        await _json(DeskRequest(Uri(path: '/shop/$optionalShop/desk/summary')));
        throw const DeskError('当前服务尚未提供这张表，仍可查看原有报表。');
      }
      switch (res.statusCode) {
        case 401:
        case 403:
        case 302:
        case 303:
        case 404:
          throw const DeskError('登录或店铺权限已变化，请重新登录', signedOut: true);
        case 400:
          throw const DeskError('请核对日期、店铺和问题内容');
        case 429:
          throw const DeskError('请求频繁，请稍后重试');
        default:
          throw const DeskError('暂时无法读取报表，请稍后重试');
      }
    }
    return jsonDecode(await utf8.decoder.bind(res).join());
  }

  Future<({String role, List<Shop> shops})> account() async {
    _clearScope();
    final me = await _json(DeskRequest(Uri(path: '/me')));
    final role = me['role'] as String;
    check(['owner', 'operator', 'viewer'].contains(role));
    final rows = await _json(DeskRequest(Uri(path: '/accounts/data'))) as List;
    final shops = <Shop>[
      for (final r in rows)
        if (r['status'] == 'ready' &&
            r['id'] is String &&
            RegExp(r'^[a-f0-9]{32}$').hasMatch(r['id']))
          (id: r['id'] as String, label: r['label'] as String),
    ];
    final ids = <String>[
      for (final r in rows)
        if (r['id'] is String && RegExp(r'^[a-f0-9]{32}$').hasMatch(r['id']))
          r['id'] as String,
    ];
    check(ids.length == rows.length && ids.toSet().length == ids.length);
    _registered = Set.unmodifiable(ids);
    _ready = Set.unmodifiable(shops.map((s) => s.id));
    _busy = Set.unmodifiable([
      for (final r in rows)
        if (r['syncBusy'] == true) r['id'] as String,
    ]);
    _role = role;
    return (role: role, shops: shops);
  }

  void _clearScope() {
    _ready = const {};
    _registered = const {};
    _busy = const {};
    _role = null;
  }

  // Use the same daily report as the Web dashboard, strictly within this login.
  Future<Json> webSummary(String id) async {
    if (!_ready.contains(id) || isSyncing(id)) {
      throw const DeskError('店铺尚未就绪或正在采集');
    }
    return await _json(DeskRequest(Uri(path: '/shop/$id/desk/summary')))
        .timeout(const Duration(seconds: 30)) as Json;
  }

  Future<bool> ownerRosterAvailable() async {
    if (_role != 'owner') return false;
    final result = await _json(DeskRequest(Uri(path: '/team/api')));
    return result is Json &&
        result['members'] is List &&
        result['pending'] is List;
  }

  Future<Json> send(DeskRequest request) async {
    final detail = RegExp(
      r'^/shop/([a-f0-9]{32})/desk/(summary|exceptions|refundstages|marketing|orderchecks)$',
    ).firstMatch(request.uri.path);
    if (detail != null) {
      if (request.method != 'GET' ||
          request.uri.hasQuery ||
          !_ready.contains(detail.group(1))) {
        throw const DeskError('当前账号无权查看此店铺的对账详情');
      }
      final optional =
          detail.group(2) == 'orderchecks' ||
          AfterSaleTable.values.any((t) => t.path == detail.group(2));
      return await _json(
        request,
        optionalShop: optional ? detail.group(1) : null,
      ) as Json;
    }
    if (![
      '/desk/v1/decisions',
      '/desk/v1/assistant',
      '/desk/v1/action',
    ].contains(request.uri.path)) {
      throw const DeskError('不支持该操作');
    }
    return await _json(request) as Json;
  }

  Future<void> logout() async {
    try {
      if (_login != null && !_closed) {
        final response = await _request(
          'POST',
          Uri(path: '/logout'),
          content: '',
        ).timeout(const Duration(seconds: 4));
        await response.drain<void>().timeout(const Duration(seconds: 2));
        _logoutConfirmed =
            response.statusCode == 303 &&
            response.headers.value('location') == '/login';
      }
    } catch (_) {
      // Always discard the in-memory session when offline.
    } finally {
      close();
    }
  }

  void close() {
    _closed = true;
    _clearScope();
    _login = null;
    _client.close(force: true);
  }
}
