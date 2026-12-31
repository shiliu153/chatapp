import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../core/api_exception.dart';
import '../core/providers.dart';
import 'im_client.dart';
import 'im_repository.dart';
import 'self_image_uploader.dart';
import 'self_im_client.dart';
import 'self_voice_uploader.dart';

/// 真实 IM 客户端(全局单例语义);测试里 override 成 FakeImClient。
/// 自建 IM 是唯一后端(腾讯分支已于 2026-11-08 删除,backlog D-4);
/// 发图/语音要先经 Django 上传,所以这里把上传器注入进去(IM 客户端不直接依赖 ApiClient)。
final imClientProvider = Provider<ImClient>((ref) => SelfImClient(
    imageUploader: ApiImageUploader(ref.watch(apiClientProvider)),
    voiceUploader: ApiVoiceUploader(ref.watch(apiClientProvider))));

sealed class ImStatus {
  const ImStatus();
}

class ImLoggedOut extends ImStatus {
  const ImLoggedOut();
}

class ImConnecting extends ImStatus {
  const ImConnecting();
}

class ImLoggedIn extends ImStatus {
  const ImLoggedIn(this.imUserId);
  final String imUserId;
}

class ImFailed extends ImStatus {
  const ImFailed(this.message);
  final String message;
}

/// IM 登录生命周期:谁触发、什么时候重登、失败怎么降级,全收在这。
class ImManager extends Notifier<ImStatus> {
  Future<void> _queue = Future.value();

  @override
  ImStatus build() {
    final client = ref.watch(imClientProvider);
    final sub = client.events.listen(_onEvent);
    ref.onDispose(sub.cancel);
    return const ImLoggedOut();
  }

  void _onEvent(ImEvent event) {
    switch (event) {
      case ImSigExpired():
        unawaited(_run(_doLogin)); // 在线期间签名过期:重新拉一张再登
      case ImKickedOffline():
        // 同号互踢 / 封禁 / 注销 / 退出所有设备:本地凭证一并丢弃,走「清凭证 →
        // SessionController 强退」通道(产品规则是单设备在线,被顶下线的这台不能继续用
        // 旧会话)。IM 登出由强退通道统一做。
        // 文案按服务端给的 reason 出(#789),未知值回落通用文案。
        state = const ImLoggedOut();
        unawaited(ref.read(tokenStoreProvider)
            .forceLogout(kickedOfflineMessageFor(event.reason)));
      case ImNewMessage() ||
            ImConversationsChanged() ||
            ImMessageRevoked() ||
            ImPeerRead() ||
            // 跨端同步帧(多端在线 K-3):由会话列表控制器消费,这里只声明不处理。
            ImSelfRead() ||
            ImConversationDeleted() ||
            // 输入中状态(批次 L-1):聊天页顶栏消费,IM 登录态不关心(可丢信号)。
            ImTyping() ||
            // 语音通话协议事件(2026-12-31):由全局通话控制器消费,IM 登录态不处理。
            ImCallIncoming() ||
            ImCallAnswered() ||
            ImCallSignal() ||
            ImCallEnded():
        break; // 会话/聊天控制器各自消费
    }
  }

  /// 登录成功 / 启动鉴权成功后由 SessionController 调;不阻塞进主界面。
  Future<void> login() => _run(_doLogin);

  Future<void> retry() => login();

  Future<void> logout() => _run(() async {
        try {
          await ref.read(imClientProvider).logout();
        } catch (_) {
          // 登出失败也要把本地状态清掉:JWT 都没了,不能停在上一个号的登录态
        }
        state = const ImLoggedOut();
      });

  /// 40101(令牌被拒)、40102(令牌过期):多为换设备/顶号时的瞬时冲突,重拉凭证重试一次。
  static const _retryableLoginCodes = {40101, 40102};
  static Duration loginRetryDelay = const Duration(milliseconds: 1500);

  Future<void> _doLogin() async {
    state = const ImConnecting();
    try {
      await _loginOnce();
    } on ApiException catch (error) {
      state = ImFailed(error.message);
    } on ImException catch (error) {
      if (_retryableLoginCodes.contains(error.code)) {
        try {
          await Future.delayed(loginRetryDelay);
          await _loginOnce();
          return;
        } on ApiException catch (retryError) {
          state = ImFailed(retryError.message);
          return;
        } on ImException catch (retryError) {
          state = ImFailed('IM 登录失败(${retryError.code})');
          return;
        }
      }
      state = ImFailed('IM 登录失败(${error.code})');
    } catch (_) {
      state = ImFailed('IM 登录失败,请重试');
    }
  }

  Future<void> _loginOnce() async {
    final sig = await ref.read(imRepositoryProvider).fetchUserSig();
    final client = ref.read(imClientProvider);
    await client.init(sig.bootstrap);
    await client.login(
      userId: sig.imUserId,
      token: sig.token,
    );
    state = ImLoggedIn(sig.imUserId);
  }

  /// 登录/登出排队执行:SDK 要求「登出没结束不能再次登录」,排队最省心。
  Future<void> _run(Future<void> Function() action) {
    final next = _queue.then((_) => action());
    _queue = next.then((_) {}, onError: (_, _) {});
    return next;
  }
}

final imStatusProvider = NotifierProvider<ImManager, ImStatus>(ImManager.new);
