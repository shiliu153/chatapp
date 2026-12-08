import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/core/app_config.dart';

void main() {
  test('版本比较按三段数字', () {
    expect(isOutdated(current: '1.0.0', min: '1.1.0'), isTrue);
    expect(isOutdated(current: '1.1.0', min: '1.1.0'), isFalse);
    expect(isOutdated(current: '1.10.0', min: '1.2.0'), isFalse);
    expect(isOutdated(current: '2.0', min: '1.9.9'), isFalse);
  });

  group('versionParts', () {
    test('拆出前三段数字,丢掉 +build', () {
      expect(versionParts('1.0.15+16'), [1, 0, 15]);
      expect(versionParts('1.0.15'), [1, 0, 15]);
    });

    test('缺段补 0,解析不出来的段按 0', () {
      expect(versionParts('2.0'), [2, 0, 0]);
      expect(versionParts('2'), [2, 0, 0]);
      expect(versionParts('1.x.3'), [1, 0, 3]);
      expect(versionParts(''), [0, 0, 0]);
    });
  });

  group('isNewerVersion(关于页「检查更新」的口径)', () {
    test('更新:1.0.15 比 1.0.9 新 —— 字符串比较会得出相反答案', () {
      // 按字符串比 '1.0.9' > '1.0.15',这条用例就是防这个的
      expect(isNewerVersion('1.0.15', '1.0.9'), isTrue);
      expect(isNewerVersion('1.0.16+17', '1.0.15+16'), isTrue);
      expect(isNewerVersion('1.1.0', '1.0.15'), isTrue);
    });

    test('相等:带上 +build 也还是相等', () {
      expect(isNewerVersion('1.0.15', '1.0.15'), isFalse);
      expect(isNewerVersion('1.0.15', '1.0.15+16'), isFalse);
    });

    test('更旧:服务端给的比本机旧,不算新版本', () {
      expect(isNewerVersion('1.0.9', '1.0.15'), isFalse);
      expect(isNewerVersion('0.9.99', '1.0.0'), isFalse);
    });
  });
}
