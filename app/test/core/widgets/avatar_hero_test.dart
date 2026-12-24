import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:chatapp_app/core/widgets/avatar_hero.dart';
import '../../support/heart_theme.dart';

Widget wrap(Widget child, {bool disableAnimations = false}) => MaterialApp(theme: heartTheme, 
      home: MediaQuery(
        data: MediaQueryData(disableAnimations: disableAnimations),
        child: Scaffold(body: Center(child: child)),
      ),
    );

void main() {
  testWidgets('tag 非空 → 包一层 Hero', (tester) async {
    await tester.pumpWidget(wrap(const AvatarHero(
      tag: 'avatar-post-1',
      imageUrl: null,
      child: SizedBox(width: 40, height: 40),
    )));

    final hero = tester.widget<Hero>(find.byType(Hero));
    expect(hero.tag, 'avatar-post-1');
  });

  testWidgets('tag 为 null → 不包 Hero(无来源/深链)', (tester) async {
    await tester.pumpWidget(wrap(const AvatarHero(
      tag: null,
      imageUrl: null,
      child: SizedBox(width: 40, height: 40),
    )));

    expect(find.byType(Hero), findsNothing);
    expect(find.byType(SizedBox), findsWidgets); // child 仍在
  });

  testWidgets('减弱动态效果 → 不包 Hero', (tester) async {
    await tester.pumpWidget(wrap(
      const AvatarHero(
        tag: 'avatar-post-1',
        imageUrl: null,
        child: SizedBox(width: 40, height: 40),
      ),
      disableAnimations: true,
    ));

    expect(find.byType(Hero), findsNothing);
  });

  testWidgets('child 正常渲染', (tester) async {
    await tester.pumpWidget(wrap(const AvatarHero(
      tag: 'avatar-post-1',
      imageUrl: null,
      child: Text('头像占位'),
    )));

    expect(find.text('头像占位'), findsOneWidget);
  });

  testWidgets('飞行中 imageUrl 为空 → 回退到目标端 child,圆角随 t 线性插值', (tester) async {
    await tester.pumpWidget(wrap(const AvatarHero(
      tag: 'avatar-post-1',
      imageUrl: null,
      fromRadius: 20,
      child: Text('头像占位'),
    )));
    final hero = tester.widget<Hero>(find.byType(Hero));
    final context = tester.element(find.byType(Hero));

    final pushShuttle = hero.flightShuttleBuilder!(
      context,
      const AlwaysStoppedAnimation<double>(0.5),
      HeroFlightDirection.push,
      context,
      context,
    ) as ClipRRect;
    expect(pushShuttle.borderRadius, BorderRadius.circular(10)); // 20 * (1 - 0.5)
    expect((pushShuttle.child! as Text).data, '头像占位');

    // pop 方向 t = 1 - value:同样的动画值得到的是另一端圆角
    final popShuttle = hero.flightShuttleBuilder!(
      context,
      const AlwaysStoppedAnimation<double>(0.25),
      HeroFlightDirection.pop,
      context,
      context,
    ) as ClipRRect;
    expect(popShuttle.borderRadius, BorderRadius.circular(5)); // 20 * (1 - 0.75)
    expect((popShuttle.child! as Text).data, '头像占位');
  });

  testWidgets('飞行中有 imageUrl → 用网络图,并带加载失败回退', (tester) async {
    await tester.pumpWidget(wrap(const AvatarHero(
      tag: 'avatar-post-1',
      imageUrl: 'http://test/a.png',
      child: Text('头像占位'),
    )));
    final hero = tester.widget<Hero>(find.byType(Hero));
    final context = tester.element(find.byType(Hero));

    final shuttle = hero.flightShuttleBuilder!(
      context,
      const AlwaysStoppedAnimation<double>(0),
      HeroFlightDirection.push,
      context,
      context,
    ) as ClipRRect;

    final image = shuttle.child! as Image;
    expect(image.image, isA<NetworkImage>());
    expect((image.image as NetworkImage).url, 'http://test/a.png');
    expect(image.errorBuilder, isNotNull);
    // 回退的内容是 Hero 的 child 本身
    final fallback = image.errorBuilder!(context, Object(), StackTrace.empty);
    expect((fallback as Text).data, '头像占位');
  });
}
