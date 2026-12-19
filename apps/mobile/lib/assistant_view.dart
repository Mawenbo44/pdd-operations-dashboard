import 'package:material_ui/material_ui.dart';
import 'decision_api.dart';
import 'desk_connection.dart';
import 'style.dart';

class AssistantView extends StatefulWidget {
  final DecisionApi api;
  final Report report;
  final ModelRoutes? models;
  final bool demo;
  final String? draft;
  final VoidCallback clearDraft;
  final void Function(Finding) onEvidence;
  const AssistantView(
      {super.key,
      required this.api,
      required this.report,
      required this.models,
      required this.demo,
      required this.draft,
      required this.clearDraft,
      required this.onEvidence});
  @override
  State<AssistantView> createState() => _AssistantViewState();
}

class _AssistantViewState extends State<AssistantView> {
  final box = TextEditingController();
  final list = ScrollController();
  final turns = <({String question, Answer answer})>[];
  String mode = 'auto';
  String? pending, error;
  bool fetchingSource = false;
  static const modes = {'auto': '自动', 'standard': '常规', 'deep': '深度思考'};
  @override
  void initState() {
    super.initState();
    updateDraft();
  }

  @override
  void didUpdateWidget(AssistantView old) {
    super.didUpdateWidget(old);
    updateDraft();
  }

  void updateDraft() {
    if (widget.draft != null) {
      box.text = widget.draft!;
      widget.clearDraft();
    }
  }

  @override
  void dispose() {
    box.dispose();
    list.dispose();
    super.dispose();
  }

  void latest() => WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted && list.hasClients)
          list.jumpTo(list.position.maxScrollExtent);
      });
  bool isNotice(Answer answer) => !widget.demo && answer.provider == 'local';

  Future<void> submit([String? text]) async {
    final question = (text ?? box.text).trim();
    if (question.isEmpty || pending != null) return;
    if (question.runes.length > 500) {
      setState(() => error = '问题最多 500 字');
      return;
    }
    FocusManager.instance.primaryFocus?.unfocus();
    setState(() {
      pending = question;
      error = null;
      box.clear();
    });
    latest();
    try {
      final previous = turns.where((t) => !isNotice(t.answer)).lastOrNull;
      final answer = await widget.api.ask(widget.report.scope, question, mode,
          previous: previous?.question, context: previous?.answer.context);
      if (!mounted) return;
      setState(() {
        turns.add((question: question, answer: answer));
        pending = null;
      });
    } catch (e) {
      if (!mounted || (e is DeskError && e.signedOut)) return;
      setState(() {
        error = e is DeskError ? e.message : '暂时未取得回答，可重新发送';
        pending = null;
        box.text = question;
      });
    }
    latest();
  }

  Widget prompt(String q) => Align(
      alignment: Alignment.centerRight,
      child: Container(
          margin: const EdgeInsets.only(top: 12, bottom: 12, left: 32),
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
          decoration:
              const BoxDecoration(color: pine, borderRadius: cardRadius),
          child: Text(q, style: type(15, color: Colors.white))));
  Widget reply(Answer a) {
    final notice = isNotice(a);
    final label = switch ((widget.demo, notice, a.mode)) {
      (true, _, _) => '演示示例',
      (_, true, _) => '提示',
      (_, _, 'deep') => '深度思考',
      _ => '常规',
    };
    // A pre-upgrade server may have supplied an unsourced local summary.
    final text = notice && !a.notice ? '当前未取得在线回答，请稍后重试。' : a.text;
    return Container(
        decoration: panel,
        padding: const EdgeInsets.all(16),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Wrap(
              spacing: 8,
              runSpacing: 5,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                Tag(label),
                Text('${brief(a.first)} – ${brief(a.last)}',
                    style: type(12, color: muted)),
              ]),
          const SizedBox(height: 10),
          if (!notice && a.warning.isNotEmpty)
            Padding(
                padding: const EdgeInsets.only(bottom: 8),
                child: Text(a.warning, style: type(14, color: amber))),
          SelectableText(text, style: type(15).copyWith(height: 1.55)),
          if (!notice && a.legend.isNotEmpty)
            Padding(
                padding: const EdgeInsets.only(top: 8),
                child: Text(a.legend, style: type(12, color: muted))),
          if (!widget.demo && !notice)
            Padding(
                padding: const EdgeInsets.only(top: 12),
                child: Text('依据所选报表生成，请结合实际情况决策。',
                    style: type(12, color: muted))),
          if (a.sources.isNotEmpty) ...[
            const Divider(height: 24, color: line),
            Text(notice ? '相关报表' : '回答依据',
                style: type(13, color: teal, weight: FontWeight.bold)),
            for (final (i, s) in a.sources.indexed) sourceLink(a, i, s),
          ],
        ]));
  }

  Future<void> openSource(Answer answer, Source source) async {
    if (fetchingSource) return;
    if (source.supplemental) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('此项包含补充查询，当前决策卡没有完整依据，请重新核对。')),
      );
      return;
    }
    var report = widget.report;
    if (!answer.evidenceScope.matches(report.scope)) {
      setState(() => fetchingSource = true);
      try {
        report = await widget.api.load(answer.evidenceScope);
        if (!mounted) return;
      } catch (e) {
        if (!mounted || (e is DeskError && e.signedOut)) return;
        ScaffoldMessenger.of(context)
            .showSnackBar(const SnackBar(content: Text('该范围的依据暂不可用')));
        return;
      } finally {
        if (mounted) setState(() => fetchingSource = false);
      }
    }
    final card = answer.resolve(report, source);
    if (card == null) {
      ScaffoldMessenger.of(context)
          .showSnackBar(const SnackBar(content: Text('当前判断与引用的范围或数据不一致，请重新核对')));
      return;
    }
    widget.onEvidence(card);
  }

  Widget sourceLink(Answer a, int index, Source source) {
    return TextButton(
        onPressed: fetchingSource ? null : () => openSource(a, source),
        style: TextButton.styleFrom(
            padding: EdgeInsets.zero, alignment: Alignment.centerLeft),
        child: Row(children: [
          Expanded(child: Text('[${index + 1}] ${source.title}')),
          const Icon(Icons.chevron_right, size: 17)
        ]));
  }

  @override
  Widget build(BuildContext context) {
    final caps = widget.models;
    final status = switch (caps) {
      _ when widget.demo => '演示问答',
      null => '未获取问答状态',
      _ when (mode != 'deep' && caps.standard) ||
          (mode != 'standard' && caps.deep) =>
        '在线问答已开启',
      _ => '在线问答暂不可用',
    };
    return Padding(
        padding: const EdgeInsets.fromLTRB(18, 0, 18, 8),
        child: Column(children: [
          Expanded(
              child: ListView(controller: list, children: [
            if (turns.isEmpty && pending == null) ...[
              Container(
                  padding: const EdgeInsets.all(20),
                  decoration: const BoxDecoration(
                      color: pine, borderRadius: cardRadius),
                  child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        const Icon(Icons.auto_awesome_rounded,
                            color: lime, size: 28),
                        const SizedBox(height: 12),
                        Text('想先了解什么？',
                            style: type(22,
                                color: Colors.white, weight: FontWeight.bold)),
                        const SizedBox(height: 8),
                        Text(widget.demo
                            ? '演示问答免费，仅在本机使用示例数据。'
                            : '点示例或发送后，问题和店铺范围将发往服务器。在线问答会提交问题及相关经营摘要，可能产生费用，请勿输入个人隐私。',
                            style: type(14, color: Colors.white)),
                        const SizedBox(height: 12),
                        Text(
                            '${widget.report.scope.range}  ·  已读取 ${widget.report.shops.length}/${widget.report.scope.ids.length} 店',
                            style: type(13, color: lime)),
                      ])),
              const SizedBox(height: 18),
              for (final q in [
                '利润为什么变化？',
                '近30天推广还能加预算吗？',
                '上月双件每单省3元划算吗？',
                '上月哪个规格快速退款变化最大？'
              ])
                Padding(
                    padding: const EdgeInsets.only(bottom: 8),
                    child: Material(
                        color: Colors.white,
                        borderRadius: cardRadius,
                        child: ListTile(
                            shape: const RoundedRectangleBorder(
                                borderRadius: cardRadius),
                            title: Text(q, style: type(15)),
                            trailing: const Icon(Icons.north_east_rounded,
                                color: teal, size: 18),
                            onTap: () => submit(q)))),
            ],
            for (final t in turns) ...[prompt(t.question), reply(t.answer)],
            if (pending != null) ...[
              prompt(pending!),
              const LinearProgressIndicator()
            ],
            if (error != null) Text(error!, style: type(14, color: amber)),
          ])),
          Row(children: [
            Expanded(child: Text(status, style: type(12, color: muted))),
            DropdownButton<String>(
                value: mode,
                underline: const SizedBox(),
                style: type(13, color: teal),
                onChanged:
                    pending == null ? (v) => setState(() => mode = v!) : null,
                items: [
                  for (final e in modes.entries)
                    DropdownMenuItem(
                        value: e.key,
                        child: Text(e.value,
                            style: type(13, color: teal)
                                .copyWith(fontFamily: 'Roboto')))
                ])
          ]),
          Row(crossAxisAlignment: CrossAxisAlignment.end, children: [
            Expanded(
                child: TextField(
                    controller: box,
                    onTapOutside: (_) =>
                        FocusManager.instance.primaryFocus?.unfocus(),
                    enabled: pending == null,
                    minLines: 1,
                    maxLines: MediaQuery.sizeOf(context).height < 500 ? 1 : 4,
                    maxLength: 500,
                    textInputAction: TextInputAction.send,
                    onSubmitted: submit,
                    decoration: const InputDecoration(
                        counterText: '',
                        hintText: '输入经营问题',
                        contentPadding: EdgeInsets.all(14)))),
            const SizedBox(width: 8),
            IconButton.filled(
                tooltip: '发送',
                onPressed: pending == null ? () => submit() : null,
                icon: const Icon(Icons.arrow_upward_rounded),
                style:
                    IconButton.styleFrom(minimumSize: const Size.square(48))),
          ]),
        ]));
  }
}
