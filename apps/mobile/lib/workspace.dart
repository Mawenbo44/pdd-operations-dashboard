import 'package:material_ui/material_ui.dart';

import 'assistant_view.dart';
import 'decision_api.dart';
import 'desk_connection.dart';
import 'overview.dart';
import 'decision_journal.dart';
import 'style.dart';

class Workspace extends StatefulWidget {
  final List<Shop> shops;
  final DecisionApi api;
  final String role;
  const Workspace({
    super.key,
    required this.shops,
    required this.api,
    required this.role,
  });

  @override
  State<Workspace> createState() => _WorkspaceState();
}

class _WorkspaceState extends State<Workspace> {
  // Each login owns one route. Check revocations before any filter, editor
  // or request timeout can discard a late response from this session.
  late final DecisionApi api = widget.api.observingErrors((error) {
    if (error is DeskError && error.signedOut) leave(error.message);
  });

  bool get demo => widget.role == 'demo';
  DateTime get clock => demo ? DateTime.utc(2026, 12, 13, 4) : DateTime.now();
  int page = 0, days = 7, generation = 0;
  bool exiting = false;
  bool saving = false;
  late List<String> ids;
  Report? report;
  String? error;
  String? draft;
  ModelRoutes? models;
  String get shopLabel => ids.length == 1
      ? widget.shops.firstWhere((s) => s.id == ids.first).label
      : '${ids.length} 家店铺';

  @override
  void initState() {
    super.initState();
    ids = widget.shops
        .take(demo ? 2 : widget.shops.length)
        .map((s) => s.id)
        .toList();
    load();
  }

  void leave([String? message]) {
    if (!mounted || exiting) return;
    final route = ModalRoute.of(context);
    if (route == null || !route.isActive) return;
    exiting = true;
    Navigator.of(context).popUntil((r) => r == route || r.isFirst);
    if (mounted) Navigator.of(context).pop(message);
  }

  Future<void> getModels(int version) async {
    try {
      final result = await api.modelRoutes();
      if (mounted && version == generation) setState(() => models = result);
    } catch (_) {
      /* The report remains usable if model status is unavailable. */
    }
  }

  Future<void> load() async {
    final version = ++generation;
    setState(() {
      report = null;
      error = null;
      draft = null;
      models = null;
      page = 0;
    });
    if (ids.isEmpty) return;
    getModels(version);
    try {
      final data = await api.load(Scope.recent(ids, clock, days: days));
      if (!mounted || version != generation) return;
      setState(() => report = data);
    } catch (e) {
      if (!mounted || exiting || version != generation) return;
      setState(
        () => error = e is DeskError
            ? e.message
            : e is FormatException
            ? '经营数据或对照期与当前范围不符，已暂停比较。'
            : '暂时无法读取经营数据，请检查网络或稍后重试',
      );
    }
  }

  Future<void> choose() async {
    var picked = ids.toSet();
    var period = days;
    final applied = await showModalBottomSheet<bool>(
      context: context,
      showDragHandle: true,
      isScrollControlled: true,
      useSafeArea: true,
      backgroundColor: Colors.white,
      builder: (context) => StatefulBuilder(
        builder: (context, update) => SafeArea(
          child: Padding(
            padding: const EdgeInsets.fromLTRB(22, 0, 22, 16),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text('筛选范围', style: type(22, weight: FontWeight.bold)),
                const SizedBox(height: 16),
                Wrap(
                  spacing: 8,
                  children: [
                    for (final n in [1, 7, if (!demo) 30])
                      ChoiceChip(
                        label: Text(n == 1 ? '昨日' : '近 $n 天'),
                        selected: n == period,
                        showCheckmark: false,
                        selectedColor: lime,
                        onSelected: (_) => update(() => period = n),
                      ),
                  ],
                ),
                const SizedBox(height: 6),
                Text('北京时间 · 截止昨日', style: type(12, color: muted)),
                const SizedBox(height: 14),
                Row(
                  children: [
                    Text('选择店铺', style: type(16, weight: FontWeight.bold)),
                    const Spacer(),
                    TextButton(
                      onPressed: () => update(
                        () => picked = picked.length == widget.shops.length
                            ? <String>{}
                            : widget.shops.map((e) => e.id).toSet(),
                      ),
                      child: Text(
                        picked.length == widget.shops.length ? '清空' : '全选',
                      ),
                    ),
                  ],
                ),
                Flexible(
                  child: SingleChildScrollView(
                    child: Column(
                      children: [
                        for (final s in widget.shops)
                          CheckboxListTile(
                            contentPadding: EdgeInsets.zero,
                            title: Text(s.label),
                            value: picked.contains(s.id),
                            onChanged: (v) => update(() {
                              if (v == true) {
                                picked.add(s.id);
                              } else {
                                picked.remove(s.id);
                              }
                            }),
                          ),
                      ],
                    ),
                  ),
                ),
                const SizedBox(height: 14),
                FullButton(
                  '查看 ${picked.length} 家店铺',
                  picked.isEmpty ? null : () => Navigator.pop(context, true),
                ),
              ],
            ),
          ),
        ),
      ),
    );
    if (!mounted || applied != true) return;
    ids = picked.toList();
    days = period;
    await load();
  }

  void discuss(Finding finding) {
    setState(() {
      page = 1;
      draft =
          '${finding.shop == null ? '' : finding.label}的${finding.name}有什么变化，接下来该怎么做？'
          '${[20, 21, 23, 25].contains(finding.id) && finding.query.isNotEmpty ? " SKU:${finding.query}" : ""}';
    });
  }

  Future<void> details(Finding finding) async {
    final ask = await showFinding(
      context, finding, api: demo ? null : api, onExpired: leave,
    );
    if (mounted && ask == true) discuss(finding);
  }

  Future<void> catalog() async {
    final current = report;
    if (current == null) return;
    final item = await Navigator.push<Finding>(
      context,
      MaterialPageRoute(
        builder: (_) => Catalog(
          report: current, api: demo ? null : api, onExpired: leave,
        ),
      ),
    );
    if (item != null && mounted) discuss(item);
  }

  // The editor can be dismissed before the server responds. Keep the write
  // and the subsequent read tied to this login, independent of that route.
  Future<void> saveRecord(ShopReport shop, Json fields) async {
    if (!mounted || exiting || saving) return;
    setState(() => saving = true);
    String? warning;
    try {
      await api.record(shop, fields);
    } on DeskError catch (e) {
      if (e.signedOut) return;
      if (!e.refreshJournal) rethrow;
      warning = e.message;
    } catch (_) {
      warning = '保存结果待确认，请核对刷新后的记录。';
    } finally {
      if (mounted) setState(() => saving = false);
    }
    if (!mounted || exiting || ModalRoute.of(context)?.isActive != true) return;
    if (warning != null) {
      ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(warning)));
    }
    if (ids.contains(shop.id)) load();
  }

  Future<void> journal() async {
    final current = report;
    if (current == null || saving) return;
    await Navigator.push<void>(
      context,
      MaterialPageRoute(
        builder: (_) => DecisionJournal(
          report: current,
          role: widget.role,
          onSave: saveRecord,
        ),
      ),
    );
  }

  Widget content() {
    if (ids.isEmpty || error != null) {
      return Center(
        child: SingleChildScrollView(
          padding: const EdgeInsets.all(32),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              const Icon(Icons.storefront_outlined, size: 54, color: teal),
              const SizedBox(height: 16),
              Text(
                error ?? '当前工作空间暂无已就绪店铺',
                style: type(18, weight: FontWeight.bold),
                textAlign: TextAlign.center,
              ),
              const SizedBox(height: 8),
              Text(
                error != null ? '重新读取不会触发采集。' : '请先在网页端绑定店铺，并在就绪后重新登录。',
                style: type(14, color: muted),
                textAlign: TextAlign.center,
              ),
              const SizedBox(height: 24),
              FullButton(
                error == null ? '返回登录' : '重新读取',
                error == null ? () => leave() : load,
              ),
            ],
          ),
        ),
      );
    }
    if (report == null) return const Center(child: CircularProgressIndicator());
    return IndexedStack(
      index: page,
      children: [
        Overview(
          report: report!,
          onOpen: details,
          onAll: catalog,
          onRefresh: load,
        ),
        AssistantView(
          key: ValueKey(generation),
          api: api,
          report: report!,
          models: models,
          demo: demo,
          draft: draft,
          clearDraft: () => draft = null,
          onEvidence: details,
        ),
      ],
    );
  }

  @override
  Widget build(BuildContext context) {
    final role = const {
      'demo': '演示数据',
      'owner': '店主',
      'operator': '操作员',
      'viewer': '只读成员',
    }[widget.role]!;
    final keyboard = MediaQuery.viewInsetsOf(context).bottom;
    final typing = keyboard > 0 && page == 1;
    final compact =
        typing && MediaQuery.sizeOf(context).height - keyboard < 260;
    return Scaffold(
      appBar: compact
          ? null
          : AppBar(
              titleSpacing: 18,
              automaticallyImplyLeading: false,
              title: Row(
                children: [
                  const Brand(),
                  const SizedBox(width: 9),
                  Text('店账', style: type(20, weight: FontWeight.w800)),
                  const SizedBox(width: 10),
                  Tag(role),
                ],
              ),
              actions: [
                if (report?.shops.any((s) => s.book != null) == true)
                  IconButton(
                    tooltip: saving ? '档案保存中' : '经营档案与行动复盘',
                    onPressed: saving ? null : journal,
                    icon: const Icon(Icons.assignment_outlined),
                  ),
                if (ids.isNotEmpty)
                  IconButton(
                    tooltip: '选择店铺和日期',
                    onPressed: choose,
                    icon: const Icon(Icons.tune_rounded),
                  ),
                IconButton(
                  tooltip: demo ? '退出演示' : '退出登录',
                  onPressed: () => leave(),
                  icon: const Icon(Icons.logout_rounded, size: 21),
                ),
                const SizedBox(width: 8),
              ],
            ),
      body: SafeArea(
        top: compact,
        child: Center(
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 720),
            child: Column(
              children: [
                if (ids.isNotEmpty && !typing)
                  Padding(
                    padding: const EdgeInsets.fromLTRB(20, 10, 18, 14),
                    child: Row(
                      children: [
                        Expanded(
                          child: Text(
                            page == 0 ? '经营决策' : '问答助手',
                            style: type(25, weight: FontWeight.bold),
                          ),
                        ),
                        Flexible(
                          child: InkWell(
                            onTap: choose,
                            borderRadius: BorderRadius.circular(16),
                            child: Padding(
                              padding: const EdgeInsets.symmetric(vertical: 10),
                              child: Row(
                                mainAxisSize: MainAxisSize.min,
                                children: [
                                  Flexible(
                                    child: Text(
                                      shopLabel,
                                      maxLines: 1,
                                      overflow: TextOverflow.ellipsis,
                                      style: type(13),
                                    ),
                                  ),
                                  Text(
                                    days == 1 ? ' · 昨日' : ' · 近 $days 天',
                                    style: type(13),
                                  ),
                                  const Icon(Icons.expand_more, size: 16),
                                ],
                              ),
                            ),
                          ),
                        ),
                      ],
                    ),
                  ),
                Expanded(child: content()),
              ],
            ),
          ),
        ),
      ),
      bottomNavigationBar: report == null || typing
          ? null
          : NavigationBar(
              elevation: 0,
              height: 68,
              backgroundColor: Colors.white,
              indicatorColor: pale,
              selectedIndex: page,
              onDestinationSelected: (v) => setState(() => page = v),
              destinations: const [
                NavigationDestination(
                  icon: Icon(Icons.space_dashboard_outlined),
                  selectedIcon: Icon(
                    Icons.space_dashboard_rounded,
                    color: pine,
                  ),
                  label: '决策',
                ),
                NavigationDestination(
                  icon: Icon(Icons.forum_outlined),
                  selectedIcon: Icon(Icons.forum_rounded, color: pine),
                  label: '问答',
                ),
              ],
            ),
    );
  }
}
