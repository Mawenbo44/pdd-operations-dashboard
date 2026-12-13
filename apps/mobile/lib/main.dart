import 'dart:async';
import 'package:material_ui/material_ui.dart';
import 'decision_api.dart';
import 'demo.dart';
import 'desk_connection.dart';
import 'style.dart';
import 'workspace.dart';

void main() => runApp(const ShopApp());

class ShopApp extends StatelessWidget {
  const ShopApp({super.key});
  @override
  Widget build(BuildContext context) => MaterialApp(
      debugShowCheckedModeBanner: false,
      title: '店账',
      theme: ThemeData(
          useMaterial3: true,
          scaffoldBackgroundColor: canvas,
          colorScheme: ColorScheme.fromSeed(
              seedColor: pine, primary: pine, surface: Colors.white),
          appBarTheme: const AppBarTheme(
              backgroundColor: canvas,
              foregroundColor: ink,
              surfaceTintColor: Colors.transparent),
          inputDecorationTheme: InputDecorationTheme(
              filled: true,
              fillColor: Colors.white,
              border: OutlineInputBorder(
                  borderRadius: BorderRadius.circular(15),
                  borderSide: BorderSide.none))),
      home: const Entry());
}

class Entry extends StatefulWidget {
  const Entry({super.key});
  @override
  State<Entry> createState() => _EntryState();
}

class _EntryState extends State<Entry> {
  final name = TextEditingController(), password = TextEditingController();
  bool busy = false, hide = true;
  String? error;
  DeskConnection? connection;
  @override
  void dispose() {
    connection?.close();
    name.dispose();
    password.dispose();
    super.dispose();
  }

  Future<void> enter(bool demo) async {
    if (busy) return;
    FocusManager.instance.primaryFocus?.unfocus();
    if (!demo && (name.text.trim().isEmpty || password.text.isEmpty)) {
      setState(() => error = '请输入账号和密码');
      return;
    }
    setState(() {
      busy = true;
      error = null;
    });
    final conn = demo ? null : DeskConnection();
    connection = conn;
    try {
      var shops = demoShops, role = 'demo';
      if (conn != null) {
        await conn
            .login(name.text, password.text)
            .timeout(const Duration(seconds: 20));
        final me = await conn.account().timeout(const Duration(seconds: 20));
        shops = me.shops;
        role = me.role;
      }
      if (!mounted) return;
      password.clear();
      name.clear();
      final api = DecisionApi(
          conn == null ? demoTransport : conn.send, shops.map((s) => s.id));
      final result = await Navigator.of(context).push<String>(MaterialPageRoute(
          builder: (_) => Workspace(shops: shops, api: api, role: role)));
      if (mounted) setState(() => error = result);
    } on DeskError catch (e) {
      if (mounted) setState(() => error = e.message);
    } catch (_) {
      if (mounted) setState(() => error = '暂时无法连接店账，请检查网络后重试');
    } finally {
      connection = null;
      if (conn != null) unawaited(conn.logout());
      if (mounted)
        setState(() {
          busy = false;
          password.clear();
        });
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
      body: Container(
          decoration: const BoxDecoration(
              gradient: LinearGradient(
                  begin: Alignment.topLeft,
                  end: Alignment.bottomRight,
                  colors: [Color(0xffdef0e7), canvas, Color(0xffedf3e2)])),
          child: SafeArea(
              child: Center(
                  child: SingleChildScrollView(
                      keyboardDismissBehavior:
                          ScrollViewKeyboardDismissBehavior.onDrag,
                      padding: const EdgeInsets.all(26),
                      child: ConstrainedBox(
                          constraints: const BoxConstraints(maxWidth: 420),
                          child: AutofillGroup(
                              onDisposeAction: AutofillContextAction.cancel,
                              child: Column(
                                  crossAxisAlignment: CrossAxisAlignment.start,
                                  children: [
                                    Row(children: [
                                      const Brand(size: 54),
                                      const SizedBox(width: 12),
                                      Text('店账',
                                          style: type(30,
                                              weight: FontWeight.w800)),
                                      const Spacer(),
                                      const Tag('内测版', fill: Colors.white)
                                    ]),
                                    const SizedBox(height: 48),
                                    Text('登录经营工作台',
                                        style:
                                            type(26, weight: FontWeight.bold)),
                                    const SizedBox(height: 8),
                                    Text('使用网页版的成员账号查看店铺与经营建议',
                                        style: type(14, color: muted)),
                                    const SizedBox(height: 26),
                                    TextField(
                                        controller: name,
                                        autofillHints: const [
                                          AutofillHints.username
                                        ],
                                        smartDashesType: SmartDashesType.disabled,
                                        smartQuotesType: SmartQuotesType.disabled,
                                        onTapOutside: (_) => FocusManager
                                            .instance.primaryFocus?.unfocus(),
                                        enabled: !busy,
                                        decoration: const InputDecoration(
                                            hintText: '成员账号',
                                            prefixIcon:
                                                Icon(Icons.person_outline)),
                                        autocorrect: false,
                                        textInputAction: TextInputAction.next),
                                    const SizedBox(height: 12),
                                    TextField(
                                        controller: password,
                                        autofillHints: const [
                                          AutofillHints.password
                                        ],
                                        smartDashesType: SmartDashesType.disabled,
                                        smartQuotesType: SmartQuotesType.disabled,
                                        onTapOutside: (_) => FocusManager
                                            .instance.primaryFocus?.unfocus(),
                                        enabled: !busy,
                                        obscureText: hide,
                                        autocorrect: false,
                                        enableSuggestions: false,
                                        onSubmitted: (_) => enter(false),
                                        decoration: InputDecoration(
                                            hintText: '密码',
                                            prefixIcon:
                                                const Icon(Icons.lock_outline),
                                            suffixIcon: IconButton(
                                                tooltip: hide ? '显示密码' : '隐藏密码',
                                                onPressed: () => setState(
                                                    () => hide = !hide),
                                                icon: Icon(hide
                                                    ? Icons
                                                        .visibility_off_outlined
                                                    : Icons
                                                        .visibility_outlined)))),
                                    if (error != null)
                                      Padding(
                                          padding:
                                              const EdgeInsets.only(top: 12),
                                          child: Text(error!,
                                              style: type(14, color: amber))),
                                    const SizedBox(height: 22),
                                    FullButton(busy ? '正在登录…' : '登录',
                                        busy ? null : () => enter(false)),
                                    const SizedBox(height: 12),
                                    Center(
                                        child: TextButton.icon(
                                            onPressed:
                                                busy ? null : () => enter(true),
                                            icon: const Icon(Icons
                                                .play_circle_outline_rounded),
                                            label: const Text('体验演示数据'))),
                                    const SizedBox(height: 36),
                                    Center(
                                        child: Text('测试站  ·  pdd.aitianhui.cn',
                                            style: type(12, color: muted))),
                                  ]))))))));
}
