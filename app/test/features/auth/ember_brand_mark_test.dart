import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mingcute_icons/mingcute_icons.dart';

import 'package:chatapp_app/core/theme/app_theme.dart';
import 'package:chatapp_app/core/ui/ember_ui.dart';
import 'package:chatapp_app/features/auth/ember_brand_mark.dart';

/// 取 [EmberBrandMark] 里那张 `Image` 的资源名。
String _brandAssetName(WidgetTester tester) {
  final image = tester.widget<Image>(find.descendant(
    of: find.byType(EmberBrandMark),
    matching: find.byType(Image),
  ));
  final provider = image.image;
  expect(provider, isA<AssetImage>(), reason: '品牌图形必须是打包资源');
  return (provider as AssetImage).assetName;
}

void main() {
  testWidgets('渲染好巧图形资源:不再是朱砂底 + MingCute 爱心', (tester) async {
    await tester.pumpWidget(const MaterialApp(
      home: Scaffold(body: Center(child: EmberBrandMark())),
    ));
    await tester.pumpAndSettle();

    // 资源路径与 pubspec.yaml 的 assets/brand/ 登记一致
    // (逐字节复用 web/src/assets/brand-mark.png,见 #996)
    expect(_brandAssetName(tester), 'assets/brand/brand_mark.png');

    final image = tester.widget<Image>(find.byType(Image));
    expect(image.width, 72);
    expect(image.height, 72);
    expect(image.fit, BoxFit.contain);

    // 图标是装饰图形:品牌名由下方标题念出(§8.4)
    expect(
      find.descendant(
        of: find.byType(EmberBrandMark),
        matching: find.byType(ExcludeSemantics),
      ),
      findsOneWidget,
    );

    // 旧「朱砂圆角方 + 心形」整套退役:没有爱心图标,也没有垫底的 Container 色块
    expect(find.byIcon(MingCuteIcons.heartFill), findsNothing);
    expect(
      find.descendant(
        of: find.byType(EmberBrandMark),
        matching: find.byType(Container),
      ),
      findsNothing,
    );
  });

  testWidgets('size 语义不变:自定义边长按正方形渲染', (tester) async {
    await tester.pumpWidget(const MaterialApp(
      home: Scaffold(body: Center(child: EmberBrandMark(size: 96))),
    ));
    await tester.pump();

    final image = tester.widget<Image>(find.byType(Image));
    expect(image.width, 96);
    expect(image.height, 96);
    expect(tester.getSize(find.byType(Image)), const Size(96, 96));
  });

  testWidgets('EmberEmpty 插画槽(72–96)放得下:启动失败态不溢出、不裁切', (tester) async {
    // EmberEmpty 取色走 `context.ember`,必须挂真实主题(裸 MaterialApp 会断言炸)
    await tester.pumpWidget(MaterialApp(
      theme: buildAppTheme(brightness: Brightness.light),
      home: const Scaffold(
        body: Center(
          child: EmberEmpty(
            illustration: EmberBrandMark(),
            title: '没能加载出来',
            description: '网络请求失败',
          ),
        ),
      ),
    ));
    await tester.pump();

    // 默认 72 正好等于插画槽下沿:无 RenderFlex overflow,图片按原尺寸完整渲染
    expect(tester.takeException(), isNull);
    expect(tester.getSize(find.byType(Image)), const Size(72, 72));
    final image = tester.widget<Image>(find.byType(Image));
    expect(image.fit, BoxFit.contain);
  });
}
