import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'decision_api.dart';

class DeskError implements Exception {
  final String message;
  final bool signedOut;
  const DeskError(this.message, {this.signedOut = false});
}

class DeskConnection {
  static final _site = Uri.https('pdd.aitianhui.cn');
  final HttpClient _client = HttpClient()
    ..connectionTimeout = const Duration(seconds: 12);
  final Uri _base;
  Cookie? _login;
  bool _closed = false;

  DeskConnection() : _base = _site;
  // Local integration tests exercise the same form and JSON paths with synthetic accounts.
  DeskConnection.loopback(int port) : _base = Uri.http('127.0.0.1:$port');

  Future<HttpClientResponse> _request(String method, Uri uri,
      {String? content, Map<String, String> headers = const {}}) async {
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
    final body =
        Uri(queryParameters: {'username': name.trim(), 'password': password})
            .query;
    final res = await _request('POST', Uri(path: '/login'),
        content: body,
        headers: {
          'Content-Type': 'application/x-www-form-urlencoded; charset=utf-8'
        });
    final cookie = res.cookies
        .where((c) =>
            c.name == '__Host-pdd_session' &&
            c.secure &&
            c.httpOnly &&
            c.domain == null &&
            c.path == '/' &&
            c.value.isNotEmpty)
        .firstOrNull;
    await res.drain<void>();
    if (res.statusCode == 429) throw const DeskError('操作过于频繁，请稍后再试');
    if (res.statusCode == 401) throw const DeskError('账号或密码有误，或账号已停用');
    if (res.statusCode != 303 || cookie == null || _closed)
      throw const DeskError('登录没有完成，请稍后再试');
    _login = cookie;
  }

  Future<dynamic> _json(DeskRequest request) async {
    if (_login == null) throw const DeskError('请先登录', signedOut: true);
    final res = await _request(request.method, request.uri,
        headers: request.headers,
        content: request.body == null ? null : jsonEncode(request.body));
    if (res.statusCode != 200 ||
        res.headers.contentType?.mimeType != 'application/json') {
      await res.drain<void>();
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
    final me = await _json(DeskRequest(Uri(path: '/me')));
    final role = me['role'] as String;
    check(['owner', 'operator', 'viewer'].contains(role));
    final rows = await _json(DeskRequest(Uri(path: '/accounts/data'))) as List;
    final shops = <Shop>[
      for (final r in rows)
        if (r['status'] == 'ready' &&
            r['id'] is String &&
            RegExp(r'^[a-f0-9]{32}$').hasMatch(r['id']))
          (id: r['id'] as String, label: r['label'] as String)
    ];
    return (role: role, shops: shops);
  }

  Future<Json> send(DeskRequest request) async {
    if (!['/desk/v1/decisions', '/desk/v1/assistant']
        .contains(request.uri.path)) {
      throw const DeskError('不支持该操作');
    }
    return await _json(request) as Json;
  }

  Future<void> logout() async {
    try {
      if (_login != null && !_closed) {
        final response =
            await _request('POST', Uri(path: '/logout'), content: '')
                .timeout(const Duration(seconds: 4));
        await response.drain<void>().timeout(const Duration(seconds: 2));
      }
    } catch (_) {
      // Always discard the in-memory session when offline.
    } finally {
      close();
    }
  }

  void close() {
    _closed = true;
    _login = null;
    _client.close(force: true);
  }
}
