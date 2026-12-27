import 'package:chatapp_app/core/api_exception.dart';
import 'package:chatapp_app/core/theme/app_theme.dart';
import 'package:chatapp_app/features/bot/mcp_controller.dart';
import 'package:chatapp_app/features/bot/mcp_panel.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';

class _Repository extends Fake implements McpRepository {
  String? choice;
  bool expired = false;
  bool legacy = false;

  @override
  Future<McpState> fetch(String peerId) async {
    if (legacy) throw ApiException('旧服务', statusCode: 404);
    return McpState(
      enabled: true,
      requests: [
        if (choice == null)
          (id: 11, provider: '日历服务', region: 'CN', date: '2027-01-01',
            expiresAt: expired ? DateTime(2000) : DateTime(2099)),
      ],
      grants: [
        if (choice == 'always' || choice == 'once')
          (id: 12, provider: '日历服务', once: choice == 'once'),
      ],
    );
  }

  @override
  Future<void> decide(int id, String value) async {
    expect(id, 11);
    choice = value;
  }

  @override
  Future<void> revoke(int id) async {
    expect(id, 12);
    choice = 'revoked';
  }
}

class _RemoteRepository extends Fake implements McpRepository {
  _RemoteRepository({this.enabled = true, this.revoked = false});

  bool enabled;
  bool revoked;
  int fetchCount = 0;

  @override
  Future<McpState> fetch(String peerId) async {
    fetchCount++;
    return McpState(
      enabled: enabled,
      grants: [
        if (!revoked) (id: 12, provider: '日历服务', once: false),
      ],
    );
  }

  @override
  Future<void> decide(int id, String value) async {}

  @override
  Future<void> revoke(int id) async {
    expect(id, 12);
    revoked = true;
  }
}

void main() {
  Future<void> pumpPanel(WidgetTester tester, _RemoteRepository repo) async {
    await tester.pumpWidget(ProviderScope(
      overrides: [mcpRepositoryProvider.overrideWithValue(repo)],
      child: MaterialApp(
        theme: buildAppTheme(brightness: Brightness.light),
        home: const Scaffold(body: McpPanel(peerId: 'u22')),
      ),
    ));
    await tester.pumpAndSettle();
  }

  Future<void> open(WidgetTester tester, _Repository repo) async {
    await tester.pumpWidget(ProviderScope(
      overrides: [mcpRepositoryProvider.overrideWithValue(repo)],
      child: MaterialApp(
        theme: buildAppTheme(brightness: Brightness.light),
        home: const Scaffold(body: McpPanel(peerId: 'u22')),
      ),
    ));
    await tester.pumpAndSettle();
    if (!repo.legacy) {
      await tester.tap(find.text('节假日查询待确认'));
      await tester.pumpAndSettle();
    }
  }

  for (final entry in {'仅本次允许': 'once', '持续允许': 'always', '拒绝': 'deny'}.entries) {
    testWidgets('日历授权 · ${entry.key}', (tester) async {
      final repo = _Repository();
      await open(tester, repo);
      expect(find.text('日历服务'), findsOneWidget);
      expect(find.textContaining('CN 和日期 2027-01-01'), findsOneWidget);
      await tester.ensureVisible(find.text(entry.key));
      await tester.tap(find.text(entry.key));
      await tester.pumpAndSettle();
      expect(repo.choice, entry.value);
      if (entry.value == 'always') {
        await tester.tap(find.text('撤销授权'));
        await tester.pumpAndSettle();
        await tester.tap(find.text('确认撤销'));
        await tester.pumpAndSettle();
        expect(repo.choice, 'revoked');
      }
    });
  }

  testWidgets('过期卡片不允许继续授权', (tester) async {
    await open(tester, _Repository()..expired = true);
    expect(find.text('申请已过期'), findsOneWidget);
    expect(find.text('持续允许'), findsNothing);
  });

  testWidgets('旧服务端不显示入口', (tester) async {
    await open(tester, _Repository()..legacy = true);
    expect(find.text('节假日查询待确认'), findsNothing);
  });

  testWidgets('另一端撤权后，轮询会及时隐藏入口', (tester) async {
    final repo = _RemoteRepository();
    await pumpPanel(tester, repo);
    expect(find.text('管理日历授权'), findsOneWidget);
    repo.revoked = true;
    await tester.pump(const Duration(seconds: 5));
    await tester.pumpAndSettle();
    expect(find.text('管理日历授权'), findsNothing);
    expect(repo.fetchCount, 2);
  });

  testWidgets('另一端撤权后，已打开的授权面板及时更新', (tester) async {
    final repo = _RemoteRepository();
    await pumpPanel(tester, repo);
    await tester.tap(find.text('管理日历授权'));
    await tester.pumpAndSettle();
    expect(find.text('撤销授权'), findsOneWidget);
    final before = repo.fetchCount;
    repo.revoked = true;
    await tester.pump(const Duration(seconds: 5));
    await tester.pumpAndSettle();
    expect(repo.fetchCount, before + 1);
    expect(find.text('撤销授权'), findsNothing);
    expect(find.textContaining('当前没有可用授权'), findsOneWidget);
  });

  testWidgets('功能关闭但仍有授权时继续轮询，另一端撤权后入口消失', (tester) async {
    final repo = _RemoteRepository(enabled: false);
    await pumpPanel(tester, repo);
    expect(find.text('管理日历授权'), findsOneWidget);
    repo.revoked = true;
    await tester.pump(const Duration(seconds: 5));
    await tester.pumpAndSettle();
    expect(find.text('管理日历授权'), findsNothing);
    expect(repo.fetchCount, 2);
  });

  testWidgets('功能关闭且没有可显示内容时不再轮询', (tester) async {
    final repo = _RemoteRepository(enabled: false, revoked: true);
    await pumpPanel(tester, repo);
    expect(find.text('管理日历授权'), findsNothing);
    await tester.pump(const Duration(seconds: 15));
    await tester.pumpAndSettle();
    expect(repo.fetchCount, 1);
  });

  testWidgets('打开面板时立即重读，另一端已撤权的授权不再展示', (tester) async {
    final repo = _RemoteRepository();
    await pumpPanel(tester, repo);
    repo.revoked = true;
    await tester.tap(find.text('管理日历授权'));
    await tester.pumpAndSettle();
    expect(repo.fetchCount, 2);
    expect(find.text('撤销授权'), findsNothing);
    expect(find.textContaining('当前没有可用授权'), findsOneWidget);
  });

  testWidgets('回到前台立即重读另一端撤权', (tester) async {
    final repo = _RemoteRepository();
    await pumpPanel(tester, repo);
    expect(find.text('管理日历授权'), findsOneWidget);
    repo.revoked = true;
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
    await tester.pump();
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await tester.pumpAndSettle();
    expect(find.text('管理日历授权'), findsNothing);
    expect(repo.fetchCount, 2);
  });
}
