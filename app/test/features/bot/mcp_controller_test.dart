import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/features/bot/mcp_controller.dart';

class _ControlledRepository extends Fake implements McpRepository {
  final calls = <Completer<McpState>>[];
  int revokeCalls = 0;

  @override
  Future<McpState> fetch(String peerId) {
    final next = Completer<McpState>();
    calls.add(next);
    return next.future;
  }

  @override
  Future<void> revoke(int id) async {
    revokeCalls++;
  }
}

const _grant = (id: 12, provider: '日历服务', once: false);
const _active = McpState(enabled: true, grants: [_grant]);
const _revoked = McpState(enabled: true);

Future<void> _flush() => Future<void>.delayed(const Duration(milliseconds: 1));

void main() {
  test('撤权后迟到的旧读取不能覆盖新状态', () async {
    final repo = _ControlledRepository();
    final container = ProviderContainer(overrides: [
      mcpRepositoryProvider.overrideWithValue(repo),
    ]);
    addTearDown(container.dispose);
    final sub = container.listen(mcpProvider('u22'), (_, _) {});
    addTearDown(sub.close);
    await _flush();
    expect(repo.calls, hasLength(1));
    repo.calls[0].complete(_active);
    await _flush();
    expect(container.read(mcpProvider('u22')).value?.grants, hasLength(1));

    // 另一端尚未撤权时发出的轮询，返回的是旧授权快照。
    container.invalidate(mcpProvider('u22'));
    await _flush();
    expect(repo.calls, hasLength(2));
    final stale = repo.calls[1];

    // 本端撤权，完成后的重读拿到空列表。
    await container.read(mcpProvider('u22').notifier).change(12, 'revoke');
    await _flush();
    expect(repo.revokeCalls, 1);
    expect(repo.calls, hasLength(3));
    repo.calls[2].complete(_revoked);
    await _flush();
    expect(container.read(mcpProvider('u22')).value?.grants, isEmpty);

    // 迟到的旧读取再返回，也不能把撤销掉的授权复活。
    stale.complete(_active);
    await _flush();
    expect(container.read(mcpProvider('u22')).value?.grants, isEmpty);
  });
}
