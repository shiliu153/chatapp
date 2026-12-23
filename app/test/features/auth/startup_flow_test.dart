import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mingcute_icons/mingcute_icons.dart';

import '../../support/harness.dart';
import '../../support/scripted_adapter.dart';

void main() {
  testWidgets('没有本地凭证启动 → 落在登录页', (tester) async {
    await pumpApp(tester, ScriptedAdapter({}));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('login.phone')), findsOneWidget);
  });

  testWidgets('启动页品牌区是好巧图形,不是爱心(#996)', (tester) async {
    await pumpApp(tester, ScriptedAdapter({}));
    // pumpApp 只推了首帧,启动流程(读协议 / bootstrap)还没走完,页面停在 /splash
    final brand = find.byKey(const Key('splash.brand'));
    expect(brand, findsOneWidget);

    // 品牌区共用 EmberBrandMark:静态渲染好巧图形资源
    final image = tester.widget<Image>(
      find.descendant(of: brand, matching: find.byType(Image)),
    );
    expect((image.image as AssetImage).assetName, 'assets/brand/brand_mark.png');
    // 旧「朱砂底 + 白爱心」不再出现
    expect(
      find.descendant(of: brand, matching: find.byIcon(MingCuteIcons.heartFill)),
      findsNothing,
    );

    // 收尾:让启动流程走完,别留 pending 的异步任务
    await tester.pumpAndSettle();
  });
}
