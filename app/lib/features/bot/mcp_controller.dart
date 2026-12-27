import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/api_client.dart';
import '../../core/api_exception.dart';
import '../../core/providers.dart';

typedef McpRequest = ({
  int id,
  String provider,
  String date,
  String region,
  DateTime expiresAt,
});
typedef McpGrant = ({int id, String provider, bool once});

class McpState {
  const McpState({
    this.enabled = false,
    this.requests = const [],
    this.grants = const [],
    this.lastCall = '',
  });

  final bool enabled;
  final List<McpRequest> requests;
  final List<McpGrant> grants;
  final String lastCall;

  factory McpState.fromJson(Map<String, dynamic> data, String peerId) {
    if ('u${data['bot_user_id']}' != peerId) return const McpState();
    return McpState(
      enabled: data['enabled'] == true,
      requests: [
        for (final item
            in (data['requests'] as List).cast<Map<String, dynamic>>())
          (
            id: item['id'] as int,
            provider: item['provider'] as String,
            date: item['date'] as String,
            region: item['region'] as String,
            expiresAt: DateTime.parse(item['expires_at'] as String),
          ),
      ],
      grants: [
        for (final item
            in (data['grants'] as List).cast<Map<String, dynamic>>())
          (
            id: item['id'] as int,
            provider: item['provider'] as String,
            once: item['once'] as bool,
          ),
      ],
      lastCall: data['last_call'] as String,
    );
  }
}

class McpRepository {
  McpRepository(this._api);
  final ApiClient _api;

  Future<McpState> fetch(String peerId) async => McpState.fromJson(
    await _api.get('/bots/mcp') as Map<String, dynamic>,
    peerId,
  );

  Future<void> register(int botId, String msgId) async {
    await _api.post(
      '/bots/mcp/requests',
      data: {'bot_user_id': botId, 'msg_id': msgId},
    );
  }

  Future<void> decide(int id, String choice) async {
    await _api.post(
      '/bots/mcp/requests/$id/decision',
      data: {'choice': choice},
    );
  }

  Future<void> revoke(int id) async {
    await _api.delete('/bots/mcp/grants/$id');
  }
}

final mcpRepositoryProvider = Provider(
  (ref) => McpRepository(ref.watch(apiClientProvider)),
);

/// 只在搭子会话打开时刷新。读取和写入按顺序生效，防止迟到的读取恢复旧授权。
class McpController extends AsyncNotifier<McpState> {
  McpController(this.peerId);
  final String peerId;

  @override
  Future<McpState> build() async {
    final repo = ref.watch(mcpRepositoryProvider);
    Timer? timer;
    ref.onDispose(() => timer?.cancel());
    try {
      final result = await repo.fetch(peerId);
      // 功能关闭但还有待处理申请或可撤销授权时仍须轮询，否则看不到另一端的撤权。
      if (ref.mounted &&
          (result.enabled ||
              result.requests.isNotEmpty ||
              result.grants.isNotEmpty)) {
        timer = Timer(const Duration(seconds: 5), ref.invalidateSelf);
      }
      return result;
    } on ApiException catch (error) {
      if (ref.mounted && error.statusCode != 404) {
        timer = Timer(const Duration(seconds: 10), ref.invalidateSelf);
      }
      return const McpState();
    }
  }

  Future<void> register(int botId, String msgId) async {
    if (state.value?.enabled == false) return;
    try {
      await ref.read(mcpRepositoryProvider).register(botId, msgId);
    } on ApiException {
      // 旧服务端或回执超时仍保留已经发送的 IM 消息。
    }
  }

  Future<void> change(int id, String choice) async {
    final repo = ref.read(mcpRepositoryProvider);
    try {
      if (choice == 'revoke') {
        await repo.revoke(id);
      } else {
        await repo.decide(id, choice);
      }
    } finally {
      if (ref.mounted) ref.invalidateSelf();
    }
  }
}

final mcpProvider = AsyncNotifierProvider.autoDispose
    .family<McpController, McpState, String>(McpController.new);
