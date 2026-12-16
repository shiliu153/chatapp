import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:image_picker/image_picker.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:chatapp_app/core/providers.dart';
import 'package:chatapp_app/features/profile/widgets/photo_grid.dart';

import '../../support/harness.dart';
import '../../support/sample_data.dart';
import '../../support/scripted_adapter.dart';
import '../../support/heart_theme.dart';

Future<void> pumpGrid(WidgetTester tester, ScriptedAdapter adapter,
    {required Future<XFile?> Function() pickImage}) async {
  SharedPreferences.setMockInitialValues({});
  final dio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))..httpClientAdapter = adapter;
  final refreshDio = Dio(BaseOptions(baseUrl: 'http://test/api/v1'))..httpClientAdapter = adapter;
  await tester.pumpWidget(ProviderScope(
    overrides: [
      baseDioProvider.overrideWithValue(dio),
      refreshDioProvider.overrideWithValue(refreshDio),
    ],
    child: MaterialApp(theme: heartTheme, 
      home: Scaffold(body: PhotoGrid(pickImage: pickImage)),
    ),
  ));
  await tester.pumpAndSettle();
}

void main() {
  testWidgets('选图 → 上传 → 刷新资料', (tester) async {
    var meCalls = 0;
    final adapter = ScriptedAdapter({
      'GET /users/me': (options) {
        meCalls++;
        return ok(profileJson());
      },
      'POST /users/me/photos': (options) => ok(photoJson(9), status: 201),
    });
    await pumpGrid(tester, adapter,
        pickImage: () async =>
            XFile.fromData(Uint8List.fromList(List.filled(10, 1)), name: 'a.png'));

    await tester.tap(find.byKey(const Key('photo.add')));
    await tester.pumpAndSettle();

    expect(adapter.log.where((r) => r.path == '/users/me/photos'), hasLength(1));
    expect(meCalls, 2); // 初次加载 + 上传后刷新
  });

  testWidgets('超过 5MB → 本地拦截,不发请求', (tester) async {
    final adapter = ScriptedAdapter({'GET /users/me': (options) => ok(profileJson())});
    await pumpGrid(tester, adapter,
        pickImage: () async =>
            XFile.fromData(Uint8List(5 * 1024 * 1024 + 1), name: 'big.png'));

    await tester.tap(find.byKey(const Key('photo.add')));
    await tester.pumpAndSettle();

    expect(find.text('图片不能超过 5MB'), findsOneWidget);
    expect(adapter.log.where((r) => r.path == '/users/me/photos'), isEmpty);
    await drainToast(tester); // 『图片不能超过 5MB』走 AppToast,2s Timer 收尾
  });

  testWidgets('删除最后一张过审照片前提醒,确认后才删(功能 07)', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /users/me': (options) => ok(profileJson(photos: [photoJson(1)])),
      'DELETE /users/me/photos/1': (options) => ok(<String, dynamic>{}, status: 204),
    });
    await pumpGrid(tester, adapter, pickImage: () async => null);

    await tester.tap(find.byKey(const Key('photo.delete.1')));
    await tester.pumpAndSettle();

    expect(find.text('删除最后一张通过审核的照片?'), findsOneWidget);
    expect(find.text('删除后你会暂时退出推荐，直到有新照片通过审核。'), findsOneWidget);
    expect(find.byKey(const Key('photo.delete.addFirst')), findsOneWidget);
    expect(adapter.log.where((r) => r.method == 'DELETE'), isEmpty);

    await tester.tap(find.byKey(const Key('photo.delete.confirm')));
    await tester.pumpAndSettle();
    expect(adapter.log.where((r) => r.method == 'DELETE'), hasLength(1));
  });

  testWidgets('另有待审照片时仍提醒;另一张通过审核后不再提醒(功能 07)', (tester) async {
    final adapter = ScriptedAdapter({
      'GET /users/me': (options) => ok(profileJson(
            photos: [photoJson(1), photoJson(2, approved: false)],
          )),
      'DELETE /users/me/photos/1': (options) => ok(<String, dynamic>{}, status: 204),
    });
    await pumpGrid(tester, adapter, pickImage: () async => null);

    await tester.tap(find.byKey(const Key('photo.delete.1')));
    await tester.pumpAndSettle();
    expect(find.text('删除最后一张通过审核的照片?'), findsOneWidget);
    await tester.tap(find.byKey(const Key('photo.delete.cancel')));
    await tester.pumpAndSettle();

    // 两张都过审:不再走「最后一张」提醒,回到原来的删除确认
    final twoApproved = ScriptedAdapter({
      'GET /users/me': (options) => ok(profileJson(photos: [photoJson(1), photoJson(2)])),
    });
    await pumpGrid(tester, twoApproved, pickImage: () async => null);
    await tester.tap(find.byKey(const Key('photo.delete.1')));
    await tester.pumpAndSettle();
    expect(find.text('删除最后一张通过审核的照片?'), findsNothing);
    expect(find.text('删除这张照片?'), findsOneWidget);
  });

  testWidgets('「先补一张」退出删除流程:不删照片,选图上传后重新拉资料(功能 07)', (tester) async {
    var picks = 0;
    var meCalls = 0;
    final adapter = ScriptedAdapter({
      'GET /users/me': (options) {
        meCalls++;
        return ok(profileJson(photos: [photoJson(1)]));
      },
      'POST /users/me/photos': (options) => ok(photoJson(9, approved: false), status: 201),
    });
    await pumpGrid(tester, adapter, pickImage: () async {
      picks++;
      return XFile.fromData(Uint8List.fromList([1]), name: 'a.png');
    });

    await tester.tap(find.byKey(const Key('photo.delete.1')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('photo.delete.addFirst')));
    await tester.pumpAndSettle();

    expect(adapter.log.where((r) => r.method == 'DELETE'), isEmpty);
    expect(picks, 1);
    expect(meCalls, 2); // 初次加载 + 上传后 reload 审核状态
  });
}
