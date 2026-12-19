import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/core/theme/ember_colors.dart';
import 'package:chatapp_app/core/theme/app_gradients.dart';
import 'package:chatapp_app/core/widgets/app_option_group.dart';
import '../../support/heart_theme.dart';

void main() {
  testWidgets('选中项渐变胶囊白字;未选中透明底 text2;点未选中项回调', (tester) async {
    String? picked;
    await tester.pumpWidget(MaterialApp(theme: heartTheme, 
      home: Scaffold(
        body: AppOptionGroup<String>(
          options: const [
            AppOption(value: 'any', label: '不限'),
            AppOption(value: 'male', label: '男'),
            AppOption(value: 'female', label: '女'),
          ],
          value: 'any',
          onChanged: (value) => picked = value,
        ),
      ),
    ));

    BoxDecoration decorationOf(String label) => tester
        .widget<AnimatedContainer>(find.ancestor(
          of: find.text(label),
          matching: find.byType(AnimatedContainer),
        ))
        .decoration! as BoxDecoration;

    expect(decorationOf('不限').gradient, AppGradients.heartOf(EmberColors.light));
    expect(tester.widget<Text>(find.text('不限')).style!.color, Colors.white);
    expect(decorationOf('女').gradient, isNull);
    expect(tester.widget<Text>(find.text('女')).style!.color, EmberColors.light.textSecondary);

    await tester.tap(find.text('女'));
    expect(picked, 'female');
  });

  testWidgets('整体高 44(2026-12-18 胶囊收紧;原 52)', (tester) async {
    await tester.pumpWidget(MaterialApp(theme: heartTheme, 
      home: Scaffold(
        body: AppOptionGroup<String>(
          options: const [
            AppOption(value: 'male', label: '男'),
            AppOption(value: 'female', label: '女'),
          ],
          value: null,
          onChanged: (_) {},
        ),
      ),
    ));
    expect(tester.getSize(find.byType(AppOptionGroup<String>)).height, 44);
  });
}
