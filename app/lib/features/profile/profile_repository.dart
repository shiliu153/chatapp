import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/api_client.dart';
import '../../core/api_exception.dart';
import '../../core/providers.dart';
import '../../im/upload_idempotency.dart';
import '../../im/voice_transcode.dart';
import 'models.dart';
import 'nickname_availability.dart';

class ProfileRepository {
  /// 参数说明:
  /// - [_api] 业务请求通道。
  /// - [sleep] 转码轮询的等待实现;测试里注入 no-op,免得真等 5 秒。
  /// - [keys] 上传幂等键缓存(资料语音用),缺省本仓储一份;单测可注入固定种子。
  /// - [retry] 上传的退避重试策略,缺省 [UploadRetry];单测注入假 sleep 免得真等。
  ProfileRepository(this._api, {this.sleep, UploadKeyCache? keys, UploadRetry? retry})
      : _keys = keys ?? UploadKeyCache(),
        _retry = retry ?? UploadRetry();

  final ApiClient _api;

  /// 转码轮询的等待实现;测试里注入 no-op,免得真等 5 秒。
  final Future<void> Function(Duration delay)? sleep;

  final UploadKeyCache _keys;
  final UploadRetry _retry;

  /// 资料语音上传的幂等键作用域(服务端按「接口 + 账号 + key」区分)。
  static const String voiceIdempotencyScope = 'users/me/voice';

  /// 不带来源时的兜底序号:保证「每次调用一个新 key」而不是所有调用共用一个。
  int _voiceKeySequence = 0;

  Future<Profile> fetchMe() async =>
      Profile.fromJson(await _api.get('/users/me') as Map<String, dynamic>);

  Future<Profile> update(Map<String, dynamic> patch) async =>
      Profile.fromJson(await _api.patch('/users/me', data: patch) as Map<String, dynamic>);

  /// 问后端「这个昵称能不能用」(`GET /users/nickname/available`,docs/api/users.md §2.14)。
  ///
  /// 输入框预检用;提交时的硬拦截在 [update] 撞唯一索引(`409` + `40902`)那一步。
  /// **输入不合法也回 200**(用 `available=false` + `reason` 表达),所以这里不吞错、
  /// 也不把 `available=false` 当异常 —— 只有真失败(断网 / 401 / 429)才抛。
  ///
  /// 参数说明:
  /// - [value]:用户输入的昵称(服务端会 strip;本地也 trim 一次,免得把首尾空格
  ///   编码进查询串)。
  ///
  /// 返回参数:可用性对象;`degraded=true` 表示服务端走了数据库兜底。
  Future<NicknameAvailability> checkNickname(String value) async {
    final data = await _api.get('/users/nickname/available',
        query: {'nickname': value.trim()}) as Map<String, dynamic>;
    return NicknameAvailability.fromJson(data);
  }

  Future<List<Tag>> fetchTags() async {
    final data = await _api.get('/users/tags') as List<dynamic>;
    return data.map((item) => Tag.fromJson(item as Map<String, dynamic>)).toList();
  }

  Future<Photo> uploadPhoto(Uint8List bytes, String filename) async {
    final data = await _api.post('/users/me/photos',
        data: FormData.fromMap({'file': MultipartFile.fromBytes(bytes, filename: filename)}));
    return Photo.fromJson(data as Map<String, dynamic>);
  }

  Future<void> deletePhoto(int photoId) async {
    await _api.delete('/users/me/photos/$photoId');
  }

  /// 上传语音自我介绍(multipart 字段 `file`;覆盖式,一人一条),并等到转码完成。
  ///
  /// `contentType` **必须显式给**:`.m4a` 不在 `mime` 包里,Dio 会退化成
  /// `application/octet-stream`,而服务端白名单(`im/voice.py::ALLOWED_CONTENT_TYPES`)
  /// 只收 audio/mp4、audio/m4a、audio/x-m4a、audio/aac、audio/webm、audio/ogg ——
  /// 漏了它上传必然 400「只支持 M4A/AAC/WebM/OGG 音频」。
  /// 录音器输出固定是 AAC-LC 的 m4a(见 `im/voice_recorder.dart`),所以恒为 audio/mp4,
  /// 与聊天语音上传(`im/self_voice_uploader.dart`)同一条写法。
  ///
  /// 两条路径(`docs/api/users.md` §2.11):`201` 直接可播;`202`(转码槽被占)时文件已
  /// 落临时区、转码在 Celery 里排队,这里按 `retry_after` 轮询 §2.13 直到 `ready`。
  /// 转码失败抛 [VoiceTranscodeException],文案可直接展示。
  ///
  /// 上传请求本身带 `Idempotency-Key`(口径 `docs/api/conventions.md`「幂等键」):同一次
  /// 录音的所有重试复用同一个 key,服务端据此重放第一次的结果,不会为「响应没回来」的重试
  /// 多存一份语音。轮询走 `GET`,不带幂等键(它只读,重复问没有副作用)。
  ///
  /// Args:
  ///   bytes: 本地录音字节。
  ///   filename: multipart 里的文件名。
  ///   hook: 转码进度回调(受理时通知卡片显示「处理中」,离开页面时让轮询收工)。
  ///   keySource: 「这次上传的身份」,**同一次录音的多次重试要传同一个值**
  ///     (录音卡传本地临时录音路径:重录会换路径 → 自然换新 key)。
  ///     不传则退化为「每次调用一个新 key」——重试仍不会多存一份(轮内同 key),
  ///     只是「上传成功后丢响应、用户手动再点一次」时会多传一份。
  ///
  /// Returns:
  ///   可播放的资料语音;`url` 是限时签名地址,直接用,别再拼 `API_BASE`。
  Future<VoiceIntro> uploadVoice(Uint8List bytes, String filename,
      {VoiceTranscodeHook? hook, String? keySource}) async {
    final source = keySource ?? 'call-${_voiceKeySequence++}';
    final key = _keys.keyFor(voiceIdempotencyScope, source);
    final data = await _retry.run(
      key,
      // FormData 必须每次重建:multipart 流只能消费一次,复用会发出空文件
      (key) => _api.post('/users/me/voice',
          headers: {idempotencyKeyHeader: key},
          data: FormData.fromMap({
            'file': MultipartFile.fromBytes(bytes,
                filename: filename, contentType: DioMediaType('audio', 'mp4')),
          })),
    ) as Map<String, dynamic>;

    // 202 与 201 的判别用响应体里的 `status`:契约里 202 恒为 pending、201 恒为 ready
    // (docs/api/users.md §2.11)。body 已经足够区分,不必再看 HTTP 状态码。
    final queued = data['status'] == 'pending' ? VoiceQueued.parse(data) : null;
    if (queued == null) {
      final voice = VoiceIntro.parse(data);
      if (voice == null) throw ApiException('语音上传失败,请重试');
      return voice;
    }

    hook?.onQueued?.call(queued.id, queued.retryAfter);
    final result = await VoiceTranscodePoller(
      fetch: fetchVoiceStatus,
      cancelled: hook?.cancelled,
      sleep: sleep,
    ).run(retryAfter: queued.retryAfter);
    final status = result.status;
    if (result.outcome == VoicePollOutcome.settled && status != null && status.isReady) {
      return VoiceIntro(
        url: status.url ?? '',
        durationMs: status.durationMs ?? 0,
        status: 'ready',
        id: status.id,
      );
    }
    throw VoiceTranscodeException(voicePollFailureText(result), code: status?.code);
  }

  /// 查资料语音转码状态(`GET /users/me/voice`,`docs/api/users.md` §2.13)。
  ///
  /// **404 = 还没录过语音,不是错误**(契约如此),返回 null;其它错误照常抛。
  ///
  /// Returns:
  ///   转码状态;没有语音时为 null。
  Future<VoiceTranscode?> fetchVoiceStatus() async {
    try {
      return VoiceTranscode.parse(await _api.get('/users/me/voice'));
    } on ApiException catch (error) {
      if (error.statusCode == 404) return null;
      rethrow;
    }
  }

  /// 删除语音自我介绍(幂等 204)。
  Future<void> deleteVoice() async {
    await _api.delete('/users/me/voice');
  }

  Future<Preference> fetchPreference() async =>
      Preference.fromJson(await _api.get('/users/me/preference') as Map<String, dynamic>);

  Future<Preference> updatePreference(Map<String, dynamic> patch) async => Preference.fromJson(
      await _api.patch('/users/me/preference', data: patch) as Map<String, dynamic>);
}

final profileRepositoryProvider =
    Provider<ProfileRepository>((ref) => ProfileRepository(ref.watch(apiClientProvider)));
