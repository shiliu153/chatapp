import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/im/im_client.dart';

/// `kicked` 帧 reason → 文案映射的单测(#789)。
///
/// 为什么单独测这条纯函数:三个老值(`multi_device` / `banned` / `deleted`)的文案
/// 不能回归,而**未知值**必须回落通用文案 —— 这两件事都跟 UI 无关,挂在 widget 测试
/// 上会又慢又难定位。
void main() {
  test('四个合法 reason 各出各的文案(旧值不回归)', () {
    expect(kickedOfflineMessageFor(kickedReasonMultiDevice), kickedOfflineMessage);
    expect(kickedOfflineMessageFor(kickedReasonMultiDevice), contains('其他设备'));
    expect(kickedOfflineMessageFor(kickedReasonRevoked), contains('退出所有设备'));
    expect(kickedOfflineMessageFor(kickedReasonBanned), contains('封禁'));
    expect(kickedOfflineMessageFor(kickedReasonDeleted), contains('注销'));
    // 四条文案互不相同:合并成一句就是把封禁报成顶号
    final messages = {
      for (final reason in [
        kickedReasonMultiDevice,
        kickedReasonRevoked,
        kickedReasonBanned,
        kickedReasonDeleted,
      ])
        kickedOfflineMessageFor(reason),
    };
    expect(messages, hasLength(4));
  });

  test('未知 reason / 缺字段一律回落「其他设备登录」,不空白不抛', () {
    for (final unknown in ['whatever', '', 'kicked', 'MULTI_DEVICE', null]) {
      expect(kickedOfflineMessageFor(unknown), kickedOfflineMessage, reason: '$unknown');
      expect(kickedOfflineMessageFor(unknown), isNotEmpty);
    }
  });
}
