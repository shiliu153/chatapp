import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/features/legal/legal_texts.dart';

void main() {
  test('隐私政策包含访问记录条款', () {
    expect(privacyPolicyText, contains('访问记录'));
    expect(privacyPolicyText, contains('隐身浏览'));
  });

  // 报告 S9 §3:隐私正文必须写清「模型供应商会处理哪些内容」,且三层口径与
  // docs/api/bot.md §4.0 一致。这三条是用户以为自己「关干净了」的那个洞,缺一条就等于
  // 正文又退回一刀切的说法。
  test('隐私政策写清模型供应商处理的三层内容', () {
    expect(privacyPolicyText, contains('模型供应商'));
    expect(privacyPolicyText, contains('当前会话上下文'));
    expect(privacyPolicyText, contains('跨会话摘要'));
    expect(privacyPolicyText, contains('长期记忆'));
  });

  test('隐私政策写清关掉记忆后第 1 层照常、第 2/3 层不再使用', () {
    expect(privacyPolicyText, contains('这一层不受「记忆」开关控制'));
    expect(privacyPolicyText, contains('不再生成、也不再使用'));
  });

  test('隐私政策写清关掉开关不等于删除', () {
    expect(privacyPolicyText, contains('不等于删除'));
    expect(privacyPolicyText, contains('清空全部记忆'));
  });

  test('协议版本已升到 4', () {
    expect(legalVersion, 4);
  });
}
