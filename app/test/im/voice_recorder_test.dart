import 'dart:async';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:path_provider_platform_interface/path_provider_platform_interface.dart';
import 'package:record_platform_interface/record_platform_interface.dart';

import 'package:chatapp_app/im/voice_recorder.dart';

/// `DeviceVoiceRecorder` / `voiceTempPath` / `voiceFileExistsProvider` 的真实实现。
///
/// 之前用例全部用 `FakeVoiceRecorder` 顶掉录音,这三个东西一行没跑过;
/// 这里把 `record` 与 `path_provider` 的平台实现换成假实现,只验「传下去的参数对不对」。
class _FakeRecordPlatform extends RecordPlatform {
  final calls = <String>[];
  final states = StreamController<RecordState>.broadcast();

  RecordConfig? config;
  String? path;
  bool permission = true;
  String? stopResult = '/tmp/out.m4a';

  @override
  Future<void> create(String recorderId) async {
    calls.add('create');
  }

  @override
  Future<void> start(String recorderId, RecordConfig config,
      {required String path}) async {
    calls.add('start');
    this.config = config;
    this.path = path;
  }

  @override
  Future<String?> stop(String recorderId) async {
    calls.add('stop');
    return stopResult;
  }

  @override
  Future<void> cancel(String recorderId) async {
    calls.add('cancel');
  }

  @override
  Future<bool> hasPermission(String recorderId, {bool request = true}) async {
    calls.add('hasPermission');
    return permission;
  }

  @override
  Stream<RecordState> onStateChanged(String recorderId) => states.stream;

  @override
  void setOnConfigChanged(
    String recorderId,
    void Function(RecordConfig config)? handler,
  ) {}

  @override
  Future<void> dispose(String recorderId) async {
    calls.add('dispose');
  }

  @override
  Future<void> pause(String recorderId) async {}

  @override
  Future<void> resume(String recorderId) async {}

  @override
  Future<bool> isRecording(String recorderId) async => false;

  @override
  Future<bool> isPaused(String recorderId) async => false;

  @override
  Future<Amplitude> getAmplitude(String recorderId) async =>
      Amplitude(current: 0, max: 0);

  @override
  Future<bool> isEncoderSupported(String recorderId, AudioEncoder encoder) async =>
      true;

  @override
  Future<List<InputDevice>> listInputDevices(String recorderId) async => const [];

  @override
  Future<Stream<Uint8List>> startStream(
      String recorderId, RecordConfig config) async =>
      const Stream<Uint8List>.empty();

  @override
  RecordIos? getIos(String recorderId) => null;
}

class _FakePathProviderPlatform extends PathProviderPlatform {
  _FakePathProviderPlatform(this.tempPath);

  final String tempPath;

  @override
  Future<String?> getTemporaryPath() async => tempPath;
}

void main() {
  late RecordPlatform originalRecord;
  late PathProviderPlatform originalPathProvider;
  late _FakeRecordPlatform record;

  setUp(() {
    originalRecord = RecordPlatform.instance;
    originalPathProvider = PathProviderPlatform.instance;
    record = _FakeRecordPlatform();
    RecordPlatform.instance = record;
  });

  tearDown(() async {
    RecordPlatform.instance = originalRecord;
    PathProviderPlatform.instance = originalPathProvider;
    await record.states.close();
  });

  test('hasPermission 直接透传平台结果', () async {
    final recorder = DeviceVoiceRecorder();

    record.permission = true;
    expect(await recorder.hasPermission(), isTrue);

    record.permission = false;
    expect(await recorder.hasPermission(), isFalse);
    expect(record.calls.where((c) => c == 'hasPermission'), hasLength(2));
  });

  test('start 传 AAC-LC / 64kbps / 16kHz / 单声道 与目标路径', () async {
    final recorder = DeviceVoiceRecorder();

    await recorder.start('/tmp/voice-1.m4a');

    expect(record.path, '/tmp/voice-1.m4a');
    final config = record.config!;
    expect(config.encoder, AudioEncoder.aacLc);
    expect(config.bitRate, 64000);
    expect(config.sampleRate, 16000);
    expect(config.numChannels, 1);
  });

  test('stop 返回平台给的路径;cancel 走平台 cancel', () async {
    final recorder = DeviceVoiceRecorder();

    record.stopResult = '/tmp/voice-1.m4a';
    expect(await recorder.stop(), '/tmp/voice-1.m4a');

    await recorder.cancel();
    expect(record.calls, containsAll(['stop', 'cancel']));
  });

  test('voiceTempPath:落在系统临时目录,文件名 voice-<微秒>.m4a', () async {
    final dir = Directory('build/voice_recorder_test_tmp')..createSync(recursive: true);
    addTearDown(() => dir.deleteSync(recursive: true));
    PathProviderPlatform.instance = _FakePathProviderPlatform(dir.path);

    final path = await voiceTempPath();

    expect(path, startsWith('${dir.path}${Platform.pathSeparator}voice-'));
    expect(path, endsWith('.m4a'));
    expect(RegExp(r'voice-\d+\.m4a$').hasMatch(path), isTrue);
  });

  test('voiceFileExistsProvider:空路径 / 存在 / 不存在', () async {
    final dir = Directory('build/voice_recorder_test_tmp')..createSync(recursive: true);
    addTearDown(() => dir.deleteSync(recursive: true));
    final existing = File('${dir.path}${Platform.pathSeparator}exists.m4a')
      ..writeAsStringSync('x');

    final container = ProviderContainer();
    addTearDown(container.dispose);
    final exists = container.read(voiceFileExistsProvider);

    expect(await exists(''), isFalse);
    expect(await exists(existing.path), isTrue);
    expect(await exists('${dir.path}${Platform.pathSeparator}missing.m4a'), isFalse);
  });

  test('voiceRecorderProvider 默认给设备实现', () {
    final container = ProviderContainer();
    addTearDown(container.dispose);

    expect(container.read(voiceRecorderProvider), isA<DeviceVoiceRecorder>());
  });
}
