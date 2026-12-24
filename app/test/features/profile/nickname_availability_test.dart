import 'dart:async';

import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/features/profile/nickname_availability.dart';

/// 昵称预检的**时间维度**用例(计划 Task 11 Step 1)。
///
/// 这一层不碰 UI:防抖与「丢弃过期响应」是纯逻辑,用真定时器跑最省事(400ms 级的
/// 等待在单测里可以接受,换成 fake_async 反而要手工推时钟)。
void main() {
  test('400ms 内的连续输入只发一次请求', () async {
    final sent = <String>[];
    final controller = NicknameCheckController(
      check: (value) async {
        sent.add(value);
        return const NicknameAvailability(available: true);
      },
      debounce: const Duration(milliseconds: 400),
    );
    addTearDown(controller.dispose);

    controller.onChanged('小');
    controller.onChanged('小明');
    controller.onChanged('小明啊');
    await Future<void>.delayed(const Duration(milliseconds: 600));

    expect(sent, ['小明啊']);
    expect(controller.state.kind, NicknameCheckKind.available);
  });

  test('先发的请求晚回来时不覆盖最新结果', () async {
    final pending = <Completer<NicknameAvailability>>[];
    final controller = NicknameCheckController(
      check: (value) {
        final completer = Completer<NicknameAvailability>();
        pending.add(completer);
        return completer.future;
      },
      // 防抖压到 1ms:这条用例关心的是「响应顺序」,不是防抖本身。
      debounce: const Duration(milliseconds: 1),
    );
    addTearDown(controller.dispose);

    // 第一次:慢请求(可用)
    controller.onChanged('小明');
    await Future<void>.delayed(const Duration(milliseconds: 20));
    expect(pending.length, 1);

    // 第二次:快请求(已被占用)
    controller.onChanged('小明啊');
    await Future<void>.delayed(const Duration(milliseconds: 20));
    expect(pending.length, 2);

    // 快请求先回:应显示「已被使用」
    pending[1].complete(const NicknameAvailability(available: false, reason: 'taken'));
    await Future<void>.delayed(const Duration(milliseconds: 10));
    expect(controller.state.kind, NicknameCheckKind.unavailable);
    expect(controller.state.reason, 'taken');

    // 慢请求后回:过期响应必须被丢弃,不能把提示刷回「可用」
    pending[0].complete(const NicknameAvailability(available: true));
    await Future<void>.delayed(const Duration(milliseconds: 10));
    expect(controller.state.kind, NicknameCheckKind.unavailable);
    expect(controller.state.reason, 'taken');
  });

  test('清空输入会回到 idle 并作废在途请求', () async {
    final pending = <Completer<NicknameAvailability>>[];
    final controller = NicknameCheckController(
      check: (value) {
        final completer = Completer<NicknameAvailability>();
        pending.add(completer);
        return completer.future;
      },
      debounce: const Duration(milliseconds: 1),
    );
    addTearDown(controller.dispose);

    controller.onChanged('小明');
    await Future<void>.delayed(const Duration(milliseconds: 20));
    controller.onChanged('   ');
    expect(controller.state.kind, NicknameCheckKind.idle);

    pending.single.complete(const NicknameAvailability(available: true));
    await Future<void>.delayed(const Duration(milliseconds: 10));
    expect(controller.state.kind, NicknameCheckKind.idle);
  });

  test('请求失败落到 offline,且不阻塞提交', () async {
    final controller = NicknameCheckController(
      check: (value) async => throw Exception('offline'),
      debounce: const Duration(milliseconds: 1),
    );
    addTearDown(controller.dispose);

    controller.onChanged('小明');
    await Future<void>.delayed(const Duration(milliseconds: 30));

    expect(controller.state.kind, NicknameCheckKind.offline);
    // 断网不该把用户锁死在表单里:提交由服务端硬拦截(409/40902)。
    expect(controller.state.canSubmit, isTrue);
  });

  test('降级时不展示「可用」绿勾', () {
    const degraded = NicknameCheckState.available(degraded: true);
    expect(degraded.kind, NicknameCheckKind.available);
    expect(degraded.showsAvailableHint, isFalse);
    expect(degraded.canSubmit, isTrue);

    const normal = NicknameCheckState.available();
    expect(normal.showsAvailableHint, isTrue);
  });

  test('不可用时禁用提交,并按 reason 给中文文案', () {
    const state = NicknameCheckState.unavailable(reason: 'taken');
    expect(state.canSubmit, isFalse);
    expect(nicknameReasonText(state.reason), '这个昵称已被使用');

    // 未知 reason 必须回落到通用文案(不崩、不空白)。
    expect(nicknameReasonText('brand_new_reason'), '这个昵称暂时不能用');
    expect(nicknameReasonText(null), '这个昵称暂时不能用');
  });

  test('retry:空值回 idle 且不发请求;非空立即查,不等防抖', () async {
    final sent = <String>[];
    final controller = NicknameCheckController(
      check: (value) async {
        sent.add(value);
        return const NicknameAvailability(available: false, reason: 'taken');
      },
      // 防抖设成 10s:如果 retry 走了防抖,这条用例会直接挂
      debounce: const Duration(seconds: 10),
    );
    addTearDown(controller.dispose);

    controller.retry('   ');
    expect(controller.state.kind, NicknameCheckKind.idle);
    expect(sent, isEmpty);

    controller.retry(' 小明 ');
    expect(controller.state.kind, NicknameCheckKind.checking);
    await Future<void>.delayed(const Duration(milliseconds: 10));

    expect(sent, ['小明']);
    expect(controller.state.kind, NicknameCheckKind.unavailable);
    expect(controller.state.reason, 'taken');
  });

  test('retry 会作废旧请求:旧响应晚回来不覆盖新结果', () async {
    final pending = <Completer<NicknameAvailability>>[];
    final controller = NicknameCheckController(
      check: (value) {
        final completer = Completer<NicknameAvailability>();
        pending.add(completer);
        return completer.future;
      },
    );
    addTearDown(controller.dispose);

    controller.retry('小明');
    expect(pending, hasLength(1));

    controller.retry('小明啊');
    expect(pending, hasLength(2));

    // 新请求先回:不可用
    pending[1].complete(const NicknameAvailability(available: false, reason: 'taken'));
    await Future<void>.delayed(const Duration(milliseconds: 10));
    expect(controller.state.kind, NicknameCheckKind.unavailable);

    // 旧请求后回:必须被丢弃
    pending[0].complete(const NicknameAvailability(available: true));
    await Future<void>.delayed(const Duration(milliseconds: 10));
    expect(controller.state.kind, NicknameCheckKind.unavailable);
  });
}
