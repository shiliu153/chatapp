import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/core/format.dart';
import 'package:chatapp_app/features/profile/widgets/profile_form_fields.dart';

import '../../support/heart_theme.dart';

Widget _host(Widget child) => MaterialApp(
      theme: heartTheme,
      home: Scaffold(body: SingleChildScrollView(child: Padding(padding: const EdgeInsets.all(16), child: child))),
    );

/// 资料表单字段的交互与错误态:之前只被页面测试顺手带过,
/// 性别 chip 的点击回调 / 生日选择器 / 字段下方的红色错误说明都没断言过。
void main() {
  testWidgets('GenderSelector:点「男」「女」分别回调 male / female;选中态跟着 value', (tester) async {
    final picked = <String>[];
    await tester.pumpWidget(_host(GenderSelector(
      value: 'male',
      onChanged: picked.add,
    )));

    await tester.tap(find.text('女'));
    await tester.tap(find.text('男'));
    await tester.pump();

    expect(picked, ['female', 'male']);
  });

  testWidgets('GenderSelector:错误文案显示在字段下方', (tester) async {
    await tester.pumpWidget(_host(GenderSelector(
      value: null,
      onChanged: (_) {},
      errorText: '请选择性别',
    )));

    expect(find.text('请选择性别'), findsOneWidget);
  });

  testWidgets('BirthdayField:未选显示占位,已选显示格式化日期', (tester) async {
    await tester.pumpWidget(_host(BirthdayField(value: null, onChanged: (_) {})));
    expect(find.text('选择生日'), findsOneWidget);

    final day = DateTime(2000, 1, 2);
    await tester.pumpWidget(_host(BirthdayField(value: day, onChanged: (_) {})));
    expect(find.text(formatDate(day)), findsOneWidget);
  });

  testWidgets('BirthdayField:错误态显示说明文字', (tester) async {
    await tester.pumpWidget(_host(BirthdayField(
      value: null,
      onChanged: (_) {},
      errorText: '请选择生日',
    )));

    expect(find.text('请选择生日'), findsOneWidget);
  });

  testWidgets('BirthdayField:点开日期选择器并确认 → 回传选中的日期', (tester) async {
    DateTime? picked;
    await tester.pumpWidget(_host(BirthdayField(value: null, onChanged: (d) => picked = d)));

    await tester.tap(find.byKey(const Key('edit.birthday')));
    await tester.pumpAndSettle();
    expect(find.byType(DatePickerDialog), findsOneWidget);

    await tester.tap(find.text('OK'));
    await tester.pumpAndSettle();

    expect(picked, isNotNull);
    // 默认初始值 = 今天往前 25 年(上限卡在 18 年前,不会选到未成年)
    final now = DateTime.now();
    expect(picked!.year, now.year - 25);
  });

  testWidgets('BirthdayField:取消选择器 → 不回调', (tester) async {
    var called = false;
    await tester.pumpWidget(_host(BirthdayField(
      value: null,
      onChanged: (_) => called = true,
    )));

    await tester.tap(find.byKey(const Key('edit.birthday')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Cancel'));
    await tester.pumpAndSettle();

    expect(called, isFalse);
  });
}
