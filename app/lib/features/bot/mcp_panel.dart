import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:mingcute_icons/mingcute_icons.dart';

import '../../core/api_exception.dart';
import '../../core/theme/app_typography.dart';
import '../../core/theme/ember_theme_context.dart';
import '../../core/theme/tokens.g.dart' as tokens;
import '../../core/ui/ember_ui.dart';
import 'mcp_controller.dart';

/// 真人会话不构造此组件。关闭弹层后仍能从会话顶部回到未处理的申请。
class McpPanel extends ConsumerStatefulWidget {
  const McpPanel({super.key, required this.peerId});
  final String peerId;

  @override
  ConsumerState<McpPanel> createState() => _McpPanelState();
}

class _McpPanelState extends ConsumerState<McpPanel>
    with WidgetsBindingObserver {
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    // 另一端撤权后，回到前台立即重读，不等下一次轮询。
    if (state == AppLifecycleState.resumed) {
      ref.invalidate(mcpProvider(widget.peerId));
    }
  }

  @override
  Widget build(BuildContext context) {
    final state = ref.watch(mcpProvider(widget.peerId)).value;
    if (state == null ||
        (state.requests.isEmpty &&
            state.grants.isEmpty &&
            state.lastCall.isEmpty)) {
      return const SizedBox.shrink();
    }
    final label = state.requests.isNotEmpty
        ? '节假日查询待确认'
        : state.lastCall.isEmpty
        ? '管理日历授权'
        : '日历 · ${state.lastCall}';
    return EmberButton(
      label: label,
      variant: EmberButtonVariant.text,
      onPressed: () {
        // 打开面板时立即重读，不能只拿上一次轮询留下的状态去操作。
        ref.invalidate(mcpProvider(widget.peerId));
        EmberSheet.show<void>(
          context,
          draggable: false,
          child: _Details(peerId: widget.peerId),
        );
      },
    );
  }
}

class _Details extends ConsumerStatefulWidget {
  const _Details({required this.peerId});
  final String peerId;

  @override
  ConsumerState<_Details> createState() => _DetailsState();
}

class _DetailsState extends ConsumerState<_Details> {
  bool busy = false;
  String feedback = '';

  Future<void> _submit(int id, String choice) async {
    if (busy) return;
    if (choice == 'revoke') {
      final ok = await showEmberDialog(
        context,
        icon: MingCuteIcons.delete2Line,
        title: '撤销日历授权？',
        message: '将停止使用这项授权。已发给服务商的数据无法收回。',
        confirmLabel: '确认撤销',
        danger: true,
      );
      if (!mounted || !ok) return;
    }
    setState(() => busy = true);
    try {
      await ref.read(mcpProvider(widget.peerId).notifier).change(id, choice);
      feedback = switch (choice) {
        'deny' => '已拒绝本次查询',
        'revoke' => '已撤销授权',
        _ => '已授权，查询结果会发到会话中',
      };
    } on ApiException catch (error) {
      feedback = error.message;
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final value = ref.watch(mcpProvider(widget.peerId));
    final state = value.value ?? const McpState();
    final disabled = busy || value.isLoading;
    final colors = context.ember;
    final body = AppText.body.copyWith(color: colors.textPrimary);
    return SafeArea(
      child: ListView(
        shrinkWrap: true,
        padding: EdgeInsets.all(tokens.space20),
        children: [
          Text(
            '节假日查询',
            style: AppText.title.copyWith(color: colors.textPrimary),
          ),
          SizedBox(height: tokens.space12),
          if (feedback.isNotEmpty) Text(feedback, style: body),
          if (state.lastCall.isNotEmpty)
            Text('最近一次 · ${state.lastCall}', style: body),
          if (state.requests.isEmpty &&
              state.grants.isEmpty &&
              feedback.isEmpty)
            Text('申请已处理或过期，当前没有可用授权。', style: body),
          for (final card in state.requests)
            EmberCard(
              key: ValueKey(card.id),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Text(
                    card.provider,
                    style: AppText.subtitle.copyWith(color: colors.textPrimary),
                  ),
                  SizedBox(height: tokens.space8),
                  Text(
                    '仅发送地区代码 ${card.region} 和日期 ${card.date}，不发送聊天内容。',
                    style: body,
                  ),
                  SizedBox(height: tokens.space8),
                  Text(
                    '持续授权后，这位搭子可在你询问其他日期时使用同一服务，可随时撤销。',
                    style: AppText.caption.copyWith(
                      color: colors.textSecondary,
                    ),
                  ),
                  SizedBox(height: tokens.space12),
                  if (!card.expiresAt.isAfter(DateTime.now()))
                    Text('申请已过期', style: body)
                  else ...[
                    EmberButton(
                      label: '仅本次允许',
                      onPressed: disabled
                          ? null
                          : () => _submit(card.id, 'once'),
                    ),
                    EmberButton(
                      label: '持续允许',
                      variant: EmberButtonVariant.secondary,
                      onPressed: disabled
                          ? null
                          : () => _submit(card.id, 'always'),
                    ),
                    EmberButton(
                      label: '拒绝',
                      variant: EmberButtonVariant.text,
                      onPressed: disabled
                          ? null
                          : () => _submit(card.id, 'deny'),
                    ),
                  ],
                ],
              ),
            ),
          for (final grant in state.grants) ...[
            SizedBox(height: tokens.space16),
            Text(
              '${grant.provider} · ${grant.once ? "仅本次" : "持续授权"}',
              style: body,
            ),
            EmberButton(
              label: '撤销授权',
              variant: EmberButtonVariant.danger,
              onPressed: disabled ? null : () => _submit(grant.id, 'revoke'),
            ),
          ],
        ],
      ),
    );
  }
}
