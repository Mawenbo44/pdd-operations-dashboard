// Interactive, read-only verification. Never run this client in CI.
import 'dart:io';

import 'package:dianzhang_mobile/desk_connection.dart';
import 'package:dianzhang_mobile/decision_api.dart';

import 'reconcile.dart';

const roles = {'1': 'owner', '2': 'operator', '3': 'viewer'};

String input(String label, {bool hidden = false}) {
  stdout.write(label);
  final echo = stdin.echoMode;
  try {
    if (hidden) stdin.echoMode = false;
    return stdin.readLineSync(encoding: systemEncoding) ?? '';
  } finally {
    stdin.echoMode = echo;
    if (hidden) stdout.writeln();
  }
}

Future<void> main() async {
  if (!stdin.hasTerminal || !stdout.hasTerminal) {
    stderr.writeln('仅支持本机交互终端，请勿通过管道传入账号。');
    exitCode = 2;
    return;
  }
  final seen = Scopes();
  final log = File.fromUri(
    File(Platform.resolvedExecutable).parent.uri.resolve('review-result.txt'),
  );
  final lines = <String>[];
  void note(String line) {
    stdout.writeln(line);
    lines.add(line);
  }

  stdout.writeln('店账  |  App 与 Web 只读核对  |  https://pdd.aitianhui.cn');
  stdout.writeln('账号密码只用于本站正常登录。每个账号独立退出。不会触发采集、改权或提问。');
  stdout.writeln('窗口只记录分组、角色、数量和差异类型，不记录账号、密码、店名、金额或会话。');
  stdout.writeln('同一商家的店主、操作员、只读成员选相同字母。另一商家用不同字母。');
  final time = DateTime.now();
  final dates = Scope.recent(['a' * 32], time);
  note('核对期间 ${dates.first} 至 ${dates.last} 及相邻上期，按北京时间。');
  while (true) {
    final group = input('\n商家分组 A / B / C，直接回车结束：').trim().toUpperCase();
    if (group.isEmpty) break;
    if (!['A', 'B', 'C'].contains(group)) continue;
    final expected = roles[input('预期角色 1 店主 / 2 操作员 / 3 只读成员：').trim()];
    if (expected == null) continue;
    final site = DeskConnection();
    var loggedIn = false;
    try {
      final account = input('本站成员账号（不回显）：', hidden: true).trim();
      if (account.isEmpty) continue;
      await site
          .login(account, input('本站密码（不回显）：', hidden: true))
          .timeout(const Duration(seconds: 25));
      loggedIn = true;
      final profile = await site.account().timeout(const Duration(seconds: 30));
      note(
        '$group · 实际角色 ${profile.role} · 登记 ${site.registered.length} 家 · 就绪 ${profile.shops.length} 家',
      );
      if (expected != profile.role) throw const DeskError('与预期角色不同，停止本次核对。');
      note(seen.observe(group, site.registered, profile.role));
      if (expected == 'owner') {
        final ok = await site.ownerRosterAvailable().timeout(
          const Duration(seconds: 15),
        );
        if (!ok) throw const DeskError('店主成员目录未返回正常结果');
        note('店主可读取成员目录。');
      } else {
        note('成员仅核实实际角色和可见范围，未尝试管理操作。');
      }
      final result = await review(site, profile.shops, time);
      note(result.summary);
      for (final item in result.details) {
        note(item);
      }
    } on DeskError catch (e) {
      note('$group · 本轮未完成 · ${e.message}');
    } catch (_) {
      note('$group · 连接或数据校验未完成，未重试。');
    } finally {
      await site.logout();
      if (loggedIn)
        note(site.logoutConfirmed ? '已确认本站退出。' : '已清理本地会话，服务器退出未确认。');
      if (lines.length > 1 &&
          Platform.script.scheme == 'file' &&
          Platform.resolvedExecutable.toLowerCase().endsWith(
            'dianzhang-review.exe',
          )) {
        try {
          await log.writeAsString('${lines.join("\n")}\n', flush: true);
        } on FileSystemException {
          stdout.writeln('本地摘要未能保存，请查看窗口结果。');
        }
      }
    }
  }
}
